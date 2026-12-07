"""Replay recorded AIS observations through the live prediction pipeline, then score it.

The replay drives the production ``Service.refresh`` with a simulated clock, so the
code under test is exactly what runs in the container. Recorded observations (SQLite
``observations`` table or the daily ``ais-archive`` files) are fed in arrival order,
HOPA board snapshots are restored as they were fetched, and the forecasts produced
are written to a fresh database in the output directory for scoring.

Examples (run from canalwatch-backend, against a COPY of the appdata database):

  python -m canalwatch.replay run --source copy/canalwatch.sqlite3 --output runs/baseline
  python -m canalwatch.replay run --source copy/canalwatch.sqlite3 --output runs/fresh420 \
      --set position_fresh_seconds=420
  python -m canalwatch.replay score --source copy/canalwatch.sqlite3 \
      --predictions copy/canalwatch.sqlite3 --report runs/live.json   # what live actually did
  python -m canalwatch.replay compare runs/baseline/report.json runs/fresh420/report.json

Never point --output at the live /data directory. The source database is opened read-only.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import math
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import __version__
from .config import Settings, UTC, atomic_json, iso
from .scoring import compare_reports, format_report, score_database

# Static fields carried in each observation's vessel snapshot. Static AIS messages are
# not stored as observations, so the snapshot is how vessel identity/type/size replay.
STATIC_KEYS = (
    "name",
    "ship_type",
    "length_m",
    "beam_m",
    "imo",
    "callsign",
    "destination",
    "declared_eta",
    "eta_raw",
    "draught_reported",
    "voyage_updated_at",
)
LIVE = ("forecast", "possible_in_progress", "uncertain")


def parse_time(text: str | None) -> datetime | None:
    if not text:
        return None
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def open_readonly(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def sqlite_records(path: Path, start: datetime | None = None, end: datetime | None = None):
    """Yield observation records from a CanalWatch database in arrival order."""
    db = open_readonly(path)
    try:
        rows = db.execute(
            "SELECT data FROM observations WHERE received_at>=? AND received_at<? ORDER BY received_at, id",
            (iso(start) if start else "", iso(end) if end else "9999"),
        )
        for row in rows:
            yield json.loads(row["data"])
    finally:
        db.close()


def archive_records(directory: Path, start: datetime | None = None, end: datetime | None = None):
    """Yield observation records from daily ``YYYY-MM-DD.jsonl.gz`` archives in arrival order."""
    lo, hi = iso(start) if start else "", iso(end) if end else "9999"
    for path in sorted(directory.glob("*.jsonl.gz")):
        day = path.name[:10]
        if (start and day < lo[:10]) or (end and day > hi[:10]):
            continue
        with gzip.open(path, "rt", encoding="utf-8") as lines:
            for line in lines:
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue  # a truncated final line from an unclean shutdown
                received = record.get("event", {}).get("received_at", "")
                if lo <= received < hi:
                    yield record


def replay_event(record: dict) -> dict:
    """Rebuild the decoded AIS event, restoring static fields from the vessel snapshot."""
    event = dict(record["event"])
    vessel = record.get("vessel") or {}
    static = {k: vessel[k] for k in STATIC_KEYS if vessel.get(k) not in (None, "")}
    static.update(event.get("static") or {})
    event["static"] = static
    return event


class PortFeed:
    """Restore HOPA board snapshots at the times they were originally fetched."""

    def __init__(self, path: Path | None):
        self.db = open_readonly(path) if path else None
        self.index = (
            [(r["at"], r["id"]) for r in self.db.execute("SELECT id, at FROM port_snapshots ORDER BY at, id")]
            if self.db
            else []
        )
        self.position = -1

    def advance(self, now: datetime) -> dict | None:
        stamp, moved = iso(now), False
        while self.position + 1 < len(self.index) and self.index[self.position + 1][0] <= stamp:
            self.position += 1
            moved = True
        if not moved:
            return None
        row = self.db.execute("SELECT data FROM port_snapshots WHERE id=?", (self.index[self.position][1],))
        return json.loads(row.fetchone()["data"])

    def close(self):
        if self.db:
            self.db.close()


def source_profiles(path: Path) -> dict:
    db = open_readonly(path)
    try:
        return {r["mmsi"]: json.loads(r["data"]) for r in db.execute("SELECT mmsi, data FROM profiles")}
    finally:
        db.close()


def source_learned_routes(path: Path) -> list:
    db = open_readonly(path)
    try:
        row = db.execute("SELECT value FROM meta WHERE key='learned_routes'").fetchone()
        return json.loads(row["value"]) if row else []
    finally:
        db.close()


async def simulate(
    records,
    output: Path,
    settings: Settings,
    *,
    port_feed: PortFeed | None = None,
    profiles: dict | None = None,
    routes: str = "learn",
    frozen_routes: list | None = None,
    tick_seconds: int = 30,
    drain_hours: float = 6,
    progress=None,
) -> dict:
    """Feed records through Service.refresh on a simulated clock. Returns run statistics."""
    from .service import Service  # imported late: pulls in the websocket client

    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise RuntimeError(f"Output directory {output} is not empty; use a new directory per run")
    # Archives are never written by a replay; the run database is the only output.
    atomic_json(
        output / "settings.json",
        settings.model_copy(update={"archive_enabled": False}).model_dump(mode="json"),
    )
    service = Service(output)
    store = service.store
    store.db.execute("PRAGMA synchronous=OFF")
    # The commuter risk curve only feeds the dashboard snapshot and is never scored.
    service.predictor.risk_curve = False
    # Observations are recorded exactly as live does: passage collection reads the
    # HOPA/berth context back from them, and skipping it changes route learning.
    for mmsi, value in (profiles or {}).items():
        store.profile(mmsi, value)
    if routes != "learn":
        store.route_model.learned = list(frozen_routes or []) if routes == "frozen" else []
        store.route_model.train = lambda *args, **kwargs: None

    stats = {"records": 0, "accepted": 0, "refreshes": 0, "first": None, "last": None}
    step = timedelta(seconds=tick_seconds)
    next_tick = None
    dirty = False
    started = time.monotonic()
    day = None

    def live() -> bool:
        return any(p.get("status") in LIVE for p in service.predictor.episodes.values())

    async def refresh(now: datetime):
        if port_feed:
            board = port_feed.advance(now)
            if board is not None:
                store.set_meta("hopa", board)
        await service.refresh(now)
        stats["refreshes"] += 1

    def align(moment: datetime) -> datetime:
        seconds = math.ceil(moment.timestamp() / tick_seconds) * tick_seconds
        return datetime.fromtimestamp(seconds, UTC)

    for record in records:
        event = replay_event(record)
        received = parse_time(event["received_at"])
        if next_tick is None:
            next_tick = align(received)
            stats["first"] = iso(received)
        while next_tick <= received:
            if dirty or live():
                await refresh(next_tick)
                dirty = False
                next_tick += step
            else:
                next_tick = align(received)  # nothing to age: skip quiet stretches
                break
        stats["records"] += 1
        stats["accepted"] += int(bool(store.ingest(event, service.config.settings)))
        stats["last"] = iso(received)
        dirty = True
        if progress and received.date() != day:
            day = received.date()
            progress(
                f"{day}  records {stats['records']:,}  refreshes {stats['refreshes']:,}  "
                f"{time.monotonic() - started:,.0f}s"
            )

    if next_tick is not None:
        # Let open forecasts expire or resolve after the last recorded observation.
        stop = parse_time(stats["last"]) + timedelta(hours=drain_hours)
        while next_tick <= stop and (dirty or live()):
            await refresh(next_tick)
            dirty = False
            next_tick += step
    await service.stop()
    stats["elapsed_seconds"] = round(time.monotonic() - started, 1)
    return stats


def parse_overrides(pairs: list[str]) -> dict:
    out = {}
    for pair in pairs or []:
        key, _, value = pair.partition("=")
        if not key or not _:
            raise SystemExit(f"--set expects key=value, got {pair!r}")
        try:
            out[key.strip()] = json.loads(value)
        except ValueError:
            out[key.strip()] = value
    return out


def load_settings(path: Path | None, overrides: dict) -> Settings:
    base = json.loads(path.read_text()) if path else {}
    return Settings.model_validate({**base, **overrides})


def records_for(args, start, end):
    if args.archive_dir:
        return archive_records(Path(args.archive_dir), start, end)
    return sqlite_records(Path(args.source), start, end)


def time_argument(text: str | None) -> datetime | None:
    if not text:
        return None
    value = datetime.fromisoformat(text)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def command_run(args):
    start, end = time_argument(args.start), time_argument(args.end)
    output = Path(args.output)
    overrides = parse_overrides(args.set)
    if args.no_hopa:
        overrides["hopa_enabled"] = False
    settings = load_settings(Path(args.settings) if args.settings else None, overrides)
    source = Path(args.source)
    port_feed = None if args.no_hopa else PortFeed(source)
    stats = asyncio.run(
        simulate(
            records_for(args, start, end),
            output,
            settings,
            port_feed=port_feed,
            profiles={} if args.no_profiles else source_profiles(source),
            routes=args.routes,
            frozen_routes=source_learned_routes(source) if args.routes == "frozen" else None,
            tick_seconds=args.tick,
            progress=lambda line: print(line, file=sys.stderr, flush=True),
        )
    )
    if port_feed:
        port_feed.close()
    manifest = {
        "canalwatch_version": __version__,
        "source": str(source),
        "archive_dir": args.archive_dir,
        "start": iso(start) if start else stats["first"],
        "end": iso(end) if end else stats["last"],
        "routes": args.routes,
        "tick_seconds": args.tick,
        "hopa": not args.no_hopa,
        "profiles": not args.no_profiles,
        "overrides": overrides,
        "stats": stats,
    }
    atomic_json(output / "replay-manifest.json", manifest)
    report = score_database(
        records_for(args, start, end),
        output / "canalwatch.sqlite3",
        parse_time(manifest["start"]),
        parse_time(manifest["end"]),
        warmup_minutes=args.warmup,
    )
    report["run"] = manifest
    atomic_json(output / "report.json", report)
    print(format_report(report))


def command_score(args):
    start, end = time_argument(args.start), time_argument(args.end)
    report = score_database(
        records_for(args, start, end), Path(args.predictions), start, end, warmup_minutes=args.warmup
    )
    report["run"] = {"predictions": args.predictions, "source": args.source}
    if args.report:
        atomic_json(Path(args.report), report)
    print(format_report(report))


def command_compare(args):
    reports = [json.loads(Path(p).read_text()) for p in args.reports]
    print(compare_reports(reports, [Path(p).parent.name or p for p in args.reports]))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def source_options(p):
        p.add_argument(
            "--source", required=True, help="CanalWatch SQLite database (a copy) with observations"
        )
        p.add_argument("--archive-dir", help="read observations from daily ais-archive files instead")
        p.add_argument("--start", help="UTC start, e.g. 2026-10-01 or 2026-10-01T12:00")
        p.add_argument("--end", help="UTC end (exclusive)")
        p.add_argument("--warmup", type=int, default=120, help="minutes excluded from scoring at the start")

    run = sub.add_parser("run", help="replay observations through the predictor and score the result")
    source_options(run)
    run.add_argument("--output", required=True, help="new, empty directory for the run database and report")
    run.add_argument("--settings", help="settings.json to start from (default: built-in defaults)")
    run.add_argument("--set", action="append", metavar="KEY=VALUE", help="override a setting (JSON value)")
    run.add_argument(
        "--routes",
        choices=["learn", "frozen", "seed"],
        default="learn",
        help="learn as data arrives (default), use the source's current learned routes, or seed only",
    )
    run.add_argument("--tick", type=int, default=30, help="simulated refresh interval in seconds")
    run.add_argument("--no-hopa", action="store_true", help="do not restore HOPA board snapshots")
    run.add_argument("--no-profiles", action="store_true", help="do not copy verified vessel profiles")
    run.set_defaults(handler=command_run)

    score = sub.add_parser("score", help="score the forecasts already stored in a database")
    source_options(score)
    score.add_argument("--predictions", required=True, help="database holding prediction_revisions to score")
    score.add_argument("--report", help="write the JSON report here")
    score.set_defaults(handler=command_score)

    compare = sub.add_parser("compare", help="compare JSON reports side by side")
    compare.add_argument("reports", nargs="+")
    compare.set_defaults(handler=command_compare)

    args = parser.parse_args(argv)
    args.handler(args)


if __name__ == "__main__":
    main()
