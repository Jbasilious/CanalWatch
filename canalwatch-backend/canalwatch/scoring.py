"""Score stored forecasts against AIS-observed canal crossings.

Ground truth here is a *reference* crossing detector over accepted AIS positions, kept
independent of the live gate logic so that changing the gate cannot move the target.
It finds a vessel's side change across the bridge line using fixes within 6 km along
and 1.5 km across the canal axis, at most 30 minutes apart, and interpolates the time.
It measures when ships pass the bridge line, NOT bridge lifts or road closures: those
remain unobserved, so closure lead and reopening cannot be scored here.
"""

from __future__ import annotations

import bisect
import sqlite3
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from .config import UTC, Settings, iso
from .geometry import project
from .routes import quantile

LIVE = ("forecast", "possible_in_progress", "uncertain")
SHOWN = ("forecast", "possible_in_progress")
LEADS = (2, 5, 10, 15, 20, 30, 45, 60, 90)
DIRECTION = {"arrival": "inbound", "departure": "outbound"}
CLASSES = ("cargo", "workboat", "pleasure", "unknown")
WORKBOAT_TYPES = (30, 31, 32, 33, 34, 50, 51, 52, 53, 54, 55, 58, 59)
TRUTH_RULES = {"min_along_m": 120, "max_along_m": 6000, "max_cross_m": 1500, "max_gap_s": 1800}


def ts(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def vessel_class(meta: dict) -> str:
    kind = int(meta.get("ship_type") or 0)
    if 70 <= kind <= 89:
        return "cargo"
    if kind in (36, 37):
        return "pleasure"
    if kind in WORKBOAT_TYPES or 40 <= kind <= 69:
        return "workboat"
    return "unknown"


def reference_crossings(records, settings: Settings | None = None, rules: dict | None = None):
    """Return (crossings, vessel metadata) from accepted positions in observation records."""
    s, r = settings or Settings(), {**TRUTH_RULES, **(rules or {})}
    last: dict[str, tuple[float, float]] = {}
    meta: dict[str, dict] = {}
    crossings = []
    for record in records:
        event = record.get("event") or {}
        mmsi = event.get("mmsi")
        if record.get("vessel"):
            meta[mmsi] = record["vessel"]
        position = event.get("position")
        if not record.get("accepted") or not position:
            continue
        along, cross = project(position["lat"], position["lon"], s)
        if not (r["min_along_m"] <= abs(along) <= r["max_along_m"] and abs(cross) <= r["max_cross_m"]):
            continue
        at = ts(event["at"])
        previous = last.get(mmsi)
        last[mmsi] = (at, along)
        if not previous or (previous[1] > 0) == (along > 0) or not 0 < at - previous[0] <= r["max_gap_s"]:
            continue
        fraction = abs(previous[1]) / (abs(previous[1]) + abs(along))
        crossings.append(
            {
                "mmsi": mmsi,
                "kind": "arrival" if along < 0 else "departure",
                "at": previous[0] + (at - previous[0]) * fraction,
                "earliest": previous[0],
                "latest": at,
            }
        )
    return crossings, meta


def load_revisions(db: sqlite3.Connection, start: float, end: float) -> dict:
    """prediction_id -> chronologically ordered [(time, data)], with a margin around the period."""
    episodes = defaultdict(list)
    rows = db.execute(
        "SELECT prediction_id, at, data FROM prediction_revisions WHERE at>=? AND at<? ORDER BY at, id",
        (
            iso(datetime.fromtimestamp(start - 6 * 3600, UTC)),
            iso(datetime.fromtimestamp(end + 6 * 3600, UTC)),
        ),
    )
    for row in rows:
        data = json.loads(row[2])
        if "crossing_p50" in data and data.get("direction"):
            episodes[row[0]].append((ts(row[1]), data))
    return episodes


def shown(data: dict) -> bool:
    return data.get("status") in SHOWN and bool(data.get("headline_eligible"))


def summary(values, digits=1):
    if not values:
        return None
    return {
        "n": len(values),
        "p10": round(quantile(values, 0.1), digits),
        "p50": round(quantile(values, 0.5), digits),
        "p90": round(quantile(values, 0.9), digits),
    }


def score(
    crossings,
    meta,
    episodes,
    start: float,
    end: float,
    warmup_minutes: int = 120,
    recorded_events: list | None = None,
) -> dict:
    classes = {m: vessel_class(v) for m, v in meta.items()}
    by_vessel = defaultdict(list)
    for revisions in episodes.values():
        first = revisions[0][1]
        by_vessel[(first["mmsi"], first["direction"])].append(revisions)
    scored_from = start + warmup_minutes * 60
    window = [c for c in crossings if scored_from <= c["at"] <= end]

    rows = []
    for c in window:
        direction = DIRECTION[c["kind"]]
        t = c["at"]
        related = [
            ep
            for ep in by_vessel.get((c["mmsi"], direction), [])
            if ep[0][0] < t and any(abs(ts(d["crossing_p50"]) - t) < 3 * 3600 for _, d in ep)
        ]
        live = [
            (rt, d)
            for ep in related
            for rt, d in ep
            if rt < t
            and d.get("status") in LIVE
            and not d.get("passage_observed_at")
            and abs(ts(d["crossing_p50"]) - t) < 3 * 3600
        ]
        live.sort(key=lambda item: item[0])  # episodes can share a refresh time; never compare dicts
        first_shown = min((rt for ep in related for rt, d in ep if rt < t and shown(d)), default=None)
        row = {
            "class": classes.get(c["mmsi"], "unknown"),
            "direction": direction,
            "first_lead": (t - live[0][0]) / 60 if live else None,
            "first_shown_lead": (t - first_shown) / 60 if first_shown else None,
            "episodes": len(related),
            "leads": {},
        }
        times = [rt for rt, _ in live]
        for lead in LEADS:
            cut = t - lead * 60
            i = bisect.bisect_right(times, cut) - 1
            if i < 0 or cut - times[i] > 180:
                continue
            d = live[i][1]
            p10, p50, p90 = (ts(d[k]) for k in ("crossing_p10", "crossing_p50", "crossing_p90"))
            row["leads"][lead] = {"err": (p50 - t) / 60, "cover": p10 <= t <= p90, "width": (p90 - p10) / 60}
        if first_shown is not None:
            # Was a headline forecast continuously visible from first appearance (max 30 min) to passage?
            timelines = [([rt for rt, _ in ep], [shown(d) for _, d in ep]) for ep in related]
            begin, samples = max(first_shown, t - 1800), []
            moment = begin
            while moment < t:
                visible = False
                for stamps, flags in timelines:
                    j = bisect.bisect_right(stamps, moment) - 1
                    if j >= 0 and flags[j]:
                        visible = True
                        break
                samples.append(visible)
                moment += 30
            row["continuity"] = sum(samples) / len(samples) if samples else 1.0
            row["dropouts"] = sum(1 for a, b in zip(samples, samples[1:]) if a and not b)
        rows.append(row)

    def aggregate(subset):
        if not subset:
            return None
        out = {
            "crossings": len(subset),
            "forecast_rate": round(sum(r["first_lead"] is not None for r in subset) / len(subset), 3),
            "warned_12min_rate": round(
                sum((r["first_shown_lead"] or 0) >= 12 for r in subset) / len(subset), 3
            ),
            "first_shown_lead_min": summary([r["first_shown_lead"] for r in subset if r["first_shown_lead"]]),
            "continuity_mean": round(
                sum(r["continuity"] for r in subset if "continuity" in r)
                / max(1, sum("continuity" in r for r in subset)),
                3,
            ),
            "dropouts_per_crossing": round(sum(r.get("dropouts", 0) for r in subset) / len(subset), 2),
            "episodes_per_crossing": round(sum(r["episodes"] for r in subset) / len(subset), 2),
            "accuracy": {},
        }
        for lead in LEADS:
            xs = [r["leads"][lead] for r in subset if lead in r["leads"]]
            if len(xs) < 5:
                continue
            errors = [x["err"] for x in xs]
            out["accuracy"][str(lead)] = {
                "n": len(xs),
                "bias_min": round(quantile(errors, 0.5), 2),
                "mae_min": round(quantile([abs(e) for e in errors], 0.5), 2),
                "abs_p90_min": round(quantile([abs(e) for e in errors], 0.9), 2),
                "coverage_p10_p90": round(sum(x["cover"] for x in xs) / len(xs), 3),
                "width_min": round(quantile([x["width"] for x in xs], 0.5), 1),
            }
        return out

    by_class = {k: aggregate([r for r in rows if r["class"] == k]) for k in CLASSES}
    by_class["cargo_inbound"] = aggregate(
        [r for r in rows if r["class"] == "cargo" and r["direction"] == "inbound"]
    )
    by_class["cargo_outbound"] = aggregate(
        [r for r in rows if r["class"] == "cargo" and r["direction"] == "outbound"]
    )

    # Forecasts shown to commuters with no observed passage of that vessel/direction nearby.
    truth = defaultdict(list)
    for c in crossings:
        truth[(c["mmsi"], DIRECTION[c["kind"]])].append(c["at"])
    alarms = Counter()
    unmatched = Counter()
    imminent = Counter()
    for revisions in episodes.values():
        visible = [(rt, d) for rt, d in revisions if shown(d)]
        if not visible or not scored_from <= visible[0][0] <= end - 2 * 3600:
            continue
        first = visible[0][1]
        cls = classes.get(first["mmsi"], "unknown")
        alarms[cls] += 1
        p50s = [ts(d["crossing_p50"]) for _, d in visible]
        lo, hi = min(p50s) - 3600, max(p50s) + 3600
        if any(lo <= at <= hi for at in truth.get((first["mmsi"], first["direction"]), [])):
            continue
        unmatched[cls] += 1
        near = min((ts(d["crossing_p50"]) - rt) / 60 for rt, d in visible)
        if max(d.get("event_probability") or 0 for _, d in visible) >= 0.6 and near <= 15:
            imminent[cls] += 1
    false_alarms = {
        cls: {
            "shown_episodes": alarms[cls],
            "no_passage": unmatched[cls],
            "no_passage_imminent": imminent[cls],
            "no_passage_rate": round(unmatched[cls] / alarms[cls], 3) if alarms[cls] else None,
        }
        for cls in CLASSES
        if alarms[cls]
    }

    detection = None
    if recorded_events is not None:
        recorded = [e for e in recorded_events if scored_from <= e["at"] <= end]

        def hit(a, b):
            return a["mmsi"] == b["mmsi"] and a["kind"] == b["kind"] and abs(a["at"] - b["at"]) <= 900

        found = sum(any(hit(c, e) for e in recorded) for c in window)
        valid = sum(any(hit(e, c) for c in crossings) for e in recorded)
        detection = {
            "reference_crossings": len(window),
            "recorded_crossings": len(recorded),
            "recall": round(found / len(window), 3) if window else None,
            "precision": round(valid / len(recorded), 3) if recorded else None,
            "by_class_missed": dict(
                Counter(
                    classes.get(c["mmsi"], "unknown") for c in window if not any(hit(c, e) for e in recorded)
                )
            ),
        }

    return {
        "period": {
            "start": iso(datetime.fromtimestamp(start, UTC)),
            "end": iso(datetime.fromtimestamp(end, UTC)),
            "warmup_minutes": warmup_minutes,
        },
        "truth": {
            "detector": TRUTH_RULES,
            "crossings_scored": len(window),
            "by_class": dict(Counter(r["class"] for r in rows)),
            "note": "AIS bridge-line passages, not observed lifts or road closures",
        },
        "classes": by_class,
        "false_alarms": false_alarms,
        "detection": detection,
    }


def score_database(
    records, predictions: Path, start: datetime | None, end: datetime | None, warmup_minutes: int = 120
) -> dict:
    crossings, meta = reference_crossings(records)
    db = sqlite3.connect(predictions.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        if start is None or end is None:
            lo, hi = db.execute("SELECT min(at), max(at) FROM prediction_revisions").fetchone()
            start = start or (datetime.fromisoformat(lo) if lo else datetime.now(UTC))
            end = end or (datetime.fromisoformat(hi) if hi else datetime.now(UTC))
        s, e = start.timestamp(), end.timestamp()
        episodes = load_revisions(db, s, e)
        recorded = [
            {"mmsi": m, "kind": k, "at": ts(a)}
            for m, k, a in db.execute("SELECT mmsi, kind, at FROM port_events")
        ]
    finally:
        db.close()
    return score(crossings, meta, episodes, s, e, warmup_minutes, recorded)


HEADLINE = [
    ("crossings", "crossings scored"),
    ("forecast_rate", "had a forecast first"),
    ("warned_12min_rate", "warned >= 12 min ahead"),
    ("continuity_mean", "headline continuity"),
    ("dropouts_per_crossing", "dropouts / crossing"),
    ("episodes_per_crossing", "forecasts / crossing"),
]


def format_report(report: dict) -> str:
    lines = [
        f"Period {report['period']['start']} -> {report['period']['end']} "
        f"(first {report['period']['warmup_minutes']} min not scored)",
        f"Reference crossings scored: {report['truth']['crossings_scored']} {report['truth']['by_class']}",
    ]
    if report.get("detection"):
        d = report["detection"]
        lines.append(
            f"Crossing detection: recall {d['recall']}  precision {d['precision']}  "
            f"recorded {d['recorded_crossings']}  missed by class {d['by_class_missed']}"
        )
    for name in ("cargo_inbound", "cargo_outbound", "workboat", "pleasure"):
        block = report["classes"].get(name)
        if not block:
            continue
        lead = block["first_shown_lead_min"] or {}
        lines.append(
            f"\n[{name}] "
            + "  ".join(f"{label}: {block[key]}" for key, label in HEADLINE)
            + f"  first warning p50 {lead.get('p50')} min"
        )
        lines.append("   lead   n  bias  MAE  |err|p90  in-range  width")
        for minutes, a in block["accuracy"].items():
            lines.append(
                f"   {minutes:>4} {a['n']:>4} {a['bias_min']:+5.1f} {a['mae_min']:4.1f} "
                f"{a['abs_p90_min']:7.1f}   {a['coverage_p10_p90']:6.0%}  {a['width_min']:5.1f}"
            )
    lines.append("\nShown forecasts with no passage nearby:")
    for cls, f in report["false_alarms"].items():
        lines.append(
            f"   {cls:9} shown {f['shown_episodes']:4}  no passage {f['no_passage']:4} "
            f"({f['no_passage_rate']:.0%})  of which imminent {f['no_passage_imminent']}"
        )
    return "\n".join(lines)


def _metrics(report: dict) -> dict:
    out = {}
    if report.get("detection"):
        out["detection recall"] = report["detection"]["recall"]
    for name in ("cargo_inbound", "cargo_outbound", "workboat"):
        block = report["classes"].get(name) or {}
        for key, label in HEADLINE[1:]:
            if key in block:
                out[f"{name} {label}"] = block[key]
        for lead in ("10", "30", "60"):
            a = (block.get("accuracy") or {}).get(lead)
            if a:
                out[f"{name} bias @{lead}m"] = a["bias_min"]
                out[f"{name} MAE @{lead}m"] = a["mae_min"]
                out[f"{name} in-range @{lead}m"] = a["coverage_p10_p90"]
    for cls, f in report.get("false_alarms", {}).items():
        out[f"{cls} no-passage forecasts"] = f["no_passage"]
        out[f"{cls} no-passage imminent"] = f["no_passage_imminent"]
    return out


def compare_reports(reports: list[dict], names: list[str]) -> str:
    metrics = [_metrics(r) for r in reports]
    keys = list(dict.fromkeys(k for m in metrics for k in m))
    width = max(len(k) for k in keys) if keys else 10
    lines = [" " * width + "".join(f"{n[:14]:>16}" for n in names)]
    for key in keys:
        cells = []
        for i, m in enumerate(metrics):
            value = m.get(key)
            cell = "—" if value is None else f"{value:g}"
            if i and value is not None and metrics[0].get(key) is not None:
                cell += f" ({value - metrics[0][key]:+.3g})"
            cells.append(f"{cell:>16}")
        lines.append(f"{key:<{width}}" + "".join(cells))
    return "\n".join(lines)
