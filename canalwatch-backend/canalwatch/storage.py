from __future__ import annotations

import json
import math
import sqlite3
import gzip
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from .config import Settings, iso
from .geometry import project
from .routes import RouteModel


class Store:
    """One connection on the asyncio thread; WAL for external read-only tooling."""

    def __init__(self, path: Path):
        self.path = path
        self.archive = None
        self.archive_day = None
        self.route_model = RouteModel()
        self.port_contexts = {}
        # mmsi -> its last 30 decoded positions. Only ingest() adds positions (dropping that
        # vessel's entry) and only prune() removes them (clearing all), so a track is read once
        # per new position rather than every refresh.
        self._tracks: dict[str, list[dict]] = {}
        # prediction id -> (time, status) of its last saved revision, read once from the table.
        self._last_revisions: dict[str, tuple[str, str | None] | None] = {}
        self._decoded_events: dict[int, dict] = {}
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=NORMAL;
        PRAGMA busy_timeout=5000;
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS vessels (mmsi TEXT PRIMARY KEY, metadata TEXT NOT NULL,
            static_at TEXT NOT NULL, last_seen TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS positions (mmsi TEXT NOT NULL, at TEXT NOT NULL,
            received_at TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(mmsi,at));
        CREATE INDEX IF NOT EXISTS positions_at ON positions(at);
        CREATE TABLE IF NOT EXISTS profiles (mmsi TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS gate_state (mmsi TEXT PRIMARY KEY, side INTEGER NOT NULL,
            at TEXT NOT NULL, along REAL NOT NULL, cross REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS port_events (id INTEGER PRIMARY KEY AUTOINCREMENT,
            mmsi TEXT NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL,
            UNIQUE(mmsi,at,kind));
        CREATE INDEX IF NOT EXISTS events_at ON port_events(at);
        CREATE TABLE IF NOT EXISTS predictions (id TEXT PRIMARY KEY, updated_at TEXT NOT NULL,
            data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS observations (id INTEGER PRIMARY KEY AUTOINCREMENT,
            mmsi TEXT NOT NULL, at TEXT NOT NULL, received_at TEXT NOT NULL,
            accepted INTEGER NOT NULL, disposition TEXT NOT NULL, data TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS observations_time ON observations(received_at);
        CREATE INDEX IF NOT EXISTS observations_vessel_time ON observations(mmsi,at);
        CREATE TABLE IF NOT EXISTS mooring_state (mmsi TEXT PRIMARY KEY, at TEXT NOT NULL, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS completed_passages (event_id INTEGER PRIMARY KEY, at TEXT NOT NULL, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS prediction_revisions (id INTEGER PRIMARY KEY AUTOINCREMENT,
            prediction_id TEXT NOT NULL, at TEXT NOT NULL, data TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS revisions_time ON prediction_revisions(at);
        CREATE INDEX IF NOT EXISTS revisions_prediction ON prediction_revisions(prediction_id,at);
        CREATE TABLE IF NOT EXISTS port_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, data TEXT NOT NULL);
        PRAGMA user_version=2;
        """)
        self.source_id = self.get_meta("history_source_id") or str(uuid.uuid4())
        self.set_meta("history_source_id", self.source_id)

    def close(self):
        if self.archive:
            self.archive.close()
        self.db.commit()
        self.db.close()

    def get_meta(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self, key: str, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, json.dumps(value)))
        self.db.commit()

    def ingest(self, event: dict, settings: Settings) -> bool:
        mmsi, at = event["mmsi"], event["at"]
        previous = self.db.execute("SELECT * FROM vessels WHERE mmsi=?", (mmsi,)).fetchone()
        metadata = json.loads(previous["metadata"]) if previous else {}
        static_at = previous["static_at"] if previous else at
        field_times = metadata.setdefault("field_updated_at", {})
        for key, value in event["static"].items():
            if key == "name" and "position" in event and metadata.get("name"):
                continue  # Metadata names can lag the vessel's own static report.
            if at >= field_times.get(key, ""):
                metadata[key] = value
                field_times[key] = at
                static_at = max(static_at, at)
        seen = max(at, previous["last_seen"]) if previous else at
        pos = event.get("position")
        if pos:
            last = self.db.execute(
                "SELECT at,data FROM positions WHERE mmsi=? ORDER BY at DESC LIMIT 1", (mmsi,)
            ).fetchone()
            if last and at <= last["at"]:
                self.record_observation(event, metadata, settings, False, "duplicate_or_out_of_order")
                return False
            if last:
                old = json.loads(last["data"])
                dt = (datetime.fromisoformat(at) - datetime.fromisoformat(last["at"])).total_seconds()
                a, c = project(pos["lat"], pos["lon"], settings)
                pa, pc = project(old["lat"], old["lon"], settings)
                # Suppress jumps/identity collisions, but let tracks recover after a gap.
                if dt < 600 and math.hypot(a - pa, c - pc) > 150 + dt * 25:
                    self.record_observation(event, metadata, settings, False, "implausible_jump")
                    return False
            bounds = settings.bounding_box
            if not (
                bounds[0][0] <= pos["lat"] <= bounds[1][0] and bounds[0][1] <= pos["lon"] <= bounds[1][1]
            ):
                self.record_observation(event, metadata, settings, False, "outside_subscription_bounds")
                return False
            data = {**pos, "source_clock": event["source_clock"]}
            self.db.execute(
                "INSERT OR IGNORE INTO positions VALUES(?,?,?,?)",
                (mmsi, at, event["received_at"], json.dumps(data)),
            )
            self._tracks.pop(mmsi, None)
            self._gate(mmsi, at, data, settings)
            self.record_observation(event, metadata, settings, True, "accepted")
            if data.get("nav_status") == 5:
                self.db.execute(
                    "INSERT OR REPLACE INTO mooring_state VALUES(?,?,?)", (mmsi, at, json.dumps(data))
                )
        self.db.execute(
            "INSERT OR REPLACE INTO vessels VALUES(?,?,?,?)", (mmsi, json.dumps(metadata), static_at, seen)
        )
        self.db.commit()
        return True

    def _gate(self, mmsi: str, at: str, pos: dict, settings: Settings):
        along, cross = project(pos["lat"], pos["lon"], settings)
        if abs(cross) > 180 or abs(along) > 1800 or abs(along) < 120:
            return
        side = 1 if along > 0 else -1
        old = self.db.execute("SELECT * FROM gate_state WHERE mmsi=?", (mmsi,)).fetchone()
        if old and old["side"] != side:
            start, end = datetime.fromisoformat(old["at"]), datetime.fromisoformat(at)
            gap = (end - start).total_seconds()
            # Crossing both sides with a bounded gap is evidence; initial sightings aren't arrivals.
            if 0 < gap <= 900:
                fraction = abs(old["along"]) / (abs(old["along"]) + abs(along))
                crossing = start + (end - start) * fraction
                kind = "arrival" if side == -1 else "departure"
                data = {
                    "source": "ais_gate_crossing",
                    "confidence": "medium" if gap <= 180 else "low",
                    "earliest_at": iso(start),
                    "latest_at": iso(end),
                    "meaning": "Canal transit into Hamilton Harbour"
                    if side == -1
                    else "Canal transit out of Hamilton Harbour",
                    "berth_arrival": False,
                }
                self.db.execute(
                    "INSERT OR IGNORE INTO port_events(mmsi,at,kind,data) VALUES(?,?,?,?)",
                    (mmsi, iso(crossing), kind, json.dumps(data)),
                )
        self.db.execute("INSERT OR REPLACE INTO gate_state VALUES(?,?,?,?,?)", (mmsi, side, at, along, cross))

    def vessels(self, now: datetime, max_age_hours=24) -> list[dict]:
        since = iso(now - timedelta(hours=max_age_hours))
        rows = self.db.execute(
            "SELECT * FROM vessels WHERE last_seen>=? ORDER BY last_seen DESC", (since,)
        ).fetchall()
        profiles = {r["mmsi"]: json.loads(r["data"]) for r in self.db.execute("SELECT * FROM profiles")}
        result = []
        gates = {r["mmsi"]: r for r in self.db.execute("SELECT mmsi,side,at FROM gate_state")}
        moorings = {r["mmsi"]: r for r in self.db.execute("SELECT mmsi,at,data FROM mooring_state")}
        for row in rows:
            cached = self._tracks.get(row["mmsi"])
            if cached is None:
                points = self.db.execute(
                    "SELECT at,received_at,data FROM positions WHERE mmsi=? ORDER BY at DESC LIMIT 30",
                    (row["mmsi"],),
                ).fetchall()
                cached = self._tracks[row["mmsi"]] = [
                    {**json.loads(p["data"]), "at": p["at"], "received_at": p["received_at"]}
                    for p in reversed(points)
                ]
            track = [dict(p) for p in cached]  # callers get their own copies
            gate = gates.get(row["mmsi"])
            result.append(
                {
                    "mmsi": row["mmsi"],
                    **json.loads(row["metadata"]),
                    "static_updated_at": row["static_at"],
                    "last_seen_at": row["last_seen"],
                    "position": track[-1] if track else None,
                    "track": track,
                    "profile": profiles.get(row["mmsi"]),
                    "last_observed_gate_side": ("harbour" if gate["side"] == -1 else "lake")
                    if gate
                    else None,
                }
            )
            mooring = moorings.get(row["mmsi"])
            if mooring and track and (now - datetime.fromisoformat(mooring["at"])).total_seconds() < 259200:
                old = json.loads(mooring["data"])
                a, c = old["lat"] * 111195, old["lon"] * 111195 * math.cos(math.radians(old["lat"]))
                b, d = (
                    track[-1]["lat"] * 111195,
                    track[-1]["lon"] * 111195 * math.cos(math.radians(old["lat"])),
                )
                result[-1]["last_moored_at"] = mooring["at"]
                result[-1]["distance_from_last_mooring_m"] = round(math.hypot(a - b, c - d))
                result[-1]["departing_berth"] = (
                    math.hypot(a - b, c - d) > 150 and (track[-1].get("sog_kn") or 0) >= 1
                )
        return result

    def events(self, limit=100, mmsi=None) -> list[dict]:
        sql = "SELECT * FROM port_events"
        params = []
        if mmsi:
            sql += " WHERE mmsi=?"
            params.append(mmsi)
        rows = self.db.execute(sql + " ORDER BY at DESC LIMIT ?", (*params, limit))
        decoded = self._decoded_events  # crossing records never change once stored
        result = []
        for r in rows:
            data = decoded.get(r["id"])
            if data is None:
                data = decoded[r["id"]] = json.loads(r["data"])
            result.append({"id": r["id"], "mmsi": r["mmsi"], "at": r["at"], "kind": r["kind"], **data})
        return result

    def track(self, mmsi, since, limit=2000):
        # Return the most recent bounded set, chronologically ordered.
        rows = self.db.execute(
            "SELECT at,data FROM positions WHERE mmsi=? AND at>=? ORDER BY at DESC LIMIT ?",
            (mmsi, since, limit),
        ).fetchall()
        return [{"at": r["at"], **json.loads(r["data"])} for r in reversed(rows)]

    def profile(self, mmsi: str, value: dict | None):
        if value is None:
            self.db.execute("DELETE FROM profiles WHERE mmsi=?", (mmsi,))
        else:
            self.db.execute("INSERT OR REPLACE INTO profiles VALUES(?,?)", (mmsi, json.dumps(value)))
        self.db.commit()

    def save_predictions(self, predictions: list[dict], now: datetime, settings=None):
        interval = settings.prediction_revision_seconds if settings else 60
        known, last = self._last_revisions, {}
        for p in predictions:
            if p["id"] in known:
                prior = known[p["id"]]
            else:
                row = self.db.execute(
                    "SELECT at,data FROM prediction_revisions WHERE prediction_id=? ORDER BY id DESC LIMIT 1",
                    (p["id"],),
                ).fetchone()
                prior = (row["at"], json.loads(row["data"]).get("status")) if row else None
            if (
                not prior
                or (
                    p.get("status") in ("forecast", "possible_in_progress", "uncertain")
                    and (now - datetime.fromisoformat(prior[0])).total_seconds() >= interval
                )
                or prior[1] != p.get("status")
            ):
                self.db.execute(
                    "INSERT INTO prediction_revisions(prediction_id,at,data) VALUES(?,?,?)",
                    (p["id"], iso(now), json.dumps(p)),
                )
                prior = (iso(now), p.get("status"))
            last[p["id"]] = prior
        # The predictor passes every episode it still holds, so this keeps exactly those.
        self._last_revisions = last
        self.db.executemany(
            "INSERT OR REPLACE INTO predictions VALUES(?,?,?)",
            [(p["id"], iso(now), json.dumps(p)) for p in predictions],
        )
        self.db.commit()

    def prediction_history(self, limit=100):
        return [
            json.loads(r[0])
            for r in self.db.execute(
                "SELECT data FROM predictions ORDER BY updated_at DESC LIMIT ?", (limit,)
            )
        ]

    def prune(self, now: datetime, settings: Settings):
        position_cut = iso(now - timedelta(days=settings.track_retention_days))
        event_cut = iso(now - timedelta(days=settings.event_retention_days))
        self.db.execute("DELETE FROM positions WHERE at<?", (position_cut,))
        self._tracks.clear()
        self.db.execute("DELETE FROM gate_state WHERE at<?", (position_cut,))
        self.db.execute("DELETE FROM port_events WHERE at<?", (event_cut,))
        self._decoded_events.clear()
        self.db.execute("DELETE FROM predictions WHERE updated_at<?", (event_cut,))
        self.db.execute(
            "DELETE FROM observations WHERE received_at<?",
            (iso(now - timedelta(days=settings.history_retention_days)),),
        )
        self.db.execute("DELETE FROM prediction_revisions WHERE at<?", (event_cut,))
        self.db.execute("DELETE FROM port_snapshots WHERE at<?", (event_cut,))
        self.db.execute("DELETE FROM completed_passages WHERE at<?", (event_cut,))
        self.db.execute("DELETE FROM mooring_state WHERE at<?", (event_cut,))
        self.db.execute(
            "DELETE FROM vessels WHERE last_seen<? AND mmsi NOT IN (SELECT mmsi FROM profiles)", (event_cut,)
        )
        self.db.commit()
        self.db.execute("PRAGMA wal_checkpoint(PASSIVE)")
        if settings.archive_retention_days:
            cutoff = (now - timedelta(days=settings.archive_retention_days)).strftime("%Y-%m-%d")
            for path in (self.path.parent / "ais-archive").glob("*.jsonl.gz"):
                if path.name[:10] < cutoff and path.name[:10] != self.archive_day:
                    path.unlink()

    def record_observation(self, event, metadata, settings, accepted, disposition):
        vessel = {
            **metadata,
            "mmsi": event["mmsi"],
            "position": {**event["position"], "at": event["at"]},
            "port_context": self.port_contexts.get(event["mmsi"]),
        }
        features = self.route_model.annotate(vessel, settings)
        record = {
            "source_id": self.source_id,
            "event": event,
            "vessel": metadata,
            "features": features,
            "accepted": accepted,
            "disposition": disposition,
            "model_version": "1.3.0",
        }
        blob = json.dumps(record, ensure_ascii=True, separators=(",", ":"))
        cursor = self.db.execute(
            "INSERT INTO observations(mmsi,at,received_at,accepted,disposition,data) VALUES(?,?,?,?,?,?)",
            (event["mmsi"], event["at"], event["received_at"], int(accepted), disposition, blob),
        )
        self.db.commit()
        record["observation_id"] = cursor.lastrowid
        blob = json.dumps(record, ensure_ascii=True, separators=(",", ":"))
        if settings.archive_enabled:
            day = event["received_at"][:10]
            if day != self.archive_day:
                if self.archive:
                    self.archive.close()
                directory = self.path.parent / "ais-archive"
                directory.mkdir(exist_ok=True)
                self.archive = gzip.open(directory / f"{day}.jsonl.gz", "ab", compresslevel=5)
                self.archive_day = day
            self.archive.write((blob + "\n").encode())
            self.archive.flush()

    def record_port_snapshot(self, snapshot):
        self.db.execute(
            "INSERT INTO port_snapshots(at,data) VALUES(?,?)", (snapshot["fetched_at"], json.dumps(snapshot))
        )
        self.db.commit()

    def collect_passages(self, settings):
        events = self.db.execute(
            "SELECT * FROM port_events WHERE id NOT IN (SELECT event_id FROM completed_passages) ORDER BY id LIMIT 200"
        ).fetchall()
        for event in events:
            end = datetime.fromisoformat(event["at"])
            points = self.track(event["mmsi"], iso(end - timedelta(hours=4)), 15000)
            points = [p for p in points if p["at"] <= event["at"]]
            # Keep the final uninterrupted section only; a missing hour is not a learned straight route.
            start = 0
            for i in range(1, len(points)):
                if (
                    datetime.fromisoformat(points[i]["at"]) - datetime.fromisoformat(points[i - 1]["at"])
                ).total_seconds() > 600:
                    start = i
            points = points[start:]
            direction = "inbound" if event["kind"] == "arrival" else "outbound"
            sign = 1 if direction == "inbound" else -1
            points = [p for p in points if project(p["lat"], p["lon"], settings)[0] * sign >= 0]
            if len(points) > 500:
                indices = sorted({round(i * (len(points) - 1) / 499) for i in range(500)})
                points = [points[i] for i in indices]
            row = self.db.execute("SELECT metadata FROM vessels WHERE mmsi=?", (event["mmsi"],)).fetchone()
            metadata = json.loads(row["metadata"]) if row else {}
            kind = metadata.get("ship_type") or 0
            context = self.port_contexts.get(event["mmsi"]) or {}
            if not context:
                for observation in self.db.execute(
                    "SELECT data FROM observations WHERE mmsi=? AND at<=? ORDER BY at DESC LIMIT 100",
                    (event["mmsi"], event["at"]),
                ):
                    context = json.loads(observation[0]).get("features", {}).get("hopa_link") or {}
                    if context:
                        break
            data = {
                "mmsi": event["mmsi"],
                "at": event["at"],
                "direction": direction,
                "points": points,
                "length_m": metadata.get("length_m"),
                "ship_type": kind,
                "berth": context.get("berth"),
                "commercial": 40 <= kind <= 89 or kind in (30, 31, 32, 33, 34),
                "source": "observed_ais_canal_crossing",
                "bridge_state_observed": False,
            }
            self.db.execute(
                "INSERT OR IGNORE INTO completed_passages VALUES(?,?,?)",
                (event["id"], event["at"], json.dumps(data)),
            )
        self.db.commit()
        return len(events)

    def passages(self, limit=200):
        return [
            json.loads(r[0])
            for r in self.db.execute("SELECT data FROM completed_passages ORDER BY at DESC LIMIT ?", (limit,))
        ]

    def history_stats(self):
        return {
            "source_id": self.source_id,
            "positions_retained": self.db.execute("SELECT COUNT(*) FROM positions").fetchone()[0],
            "observations_retained": self.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0],
            "completed_ais_passages": self.db.execute("SELECT COUNT(*) FROM completed_passages").fetchone()[
                0
            ],
            "prediction_revisions": self.db.execute("SELECT COUNT(*) FROM prediction_revisions").fetchone()[
                0
            ],
            "archive_bytes": sum(
                p.stat().st_size for p in (self.path.parent / "ais-archive").glob("*.jsonl.gz")
            ),
            "bridge_ground_truth_available": False,
        }
