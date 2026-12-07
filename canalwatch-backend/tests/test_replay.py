import asyncio
from datetime import timedelta

import pytest

from canalwatch.ais import decode
from canalwatch.config import Settings, iso
from canalwatch.geometry import unproject
from canalwatch.replay import replay_event, simulate, sqlite_records
from canalwatch.scoring import compare_reports, format_report, reference_crossings, score_database
from canalwatch.storage import Store
from conftest import NOW, message


def record(at, along, cross=0, mmsi="316001234", accepted=True, vessel=None):
    lat, lon = unproject(along, cross, Settings())
    return {
        "event": {"mmsi": mmsi, "at": iso(at), "received_at": iso(at), "position": {"lat": lat, "lon": lon}},
        "vessel": vessel or {"ship_type": 70, "length_m": 180},
        "accepted": accepted,
    }


def test_reference_detector_needs_near_canal_fixes_on_both_sides():
    crossings, meta = reference_crossings(
        [record(NOW, 600), record(NOW + timedelta(minutes=2), -200)]
        # Far off-axis or long-gap side changes are not canal passages.
        + [
            record(NOW, 900, cross=4000, mmsi="316000002"),
            record(NOW + timedelta(minutes=2), -900, cross=4000, mmsi="316000002"),
        ]
        + [record(NOW, 900, mmsi="316000003"), record(NOW + timedelta(hours=2), -900, mmsi="316000003")]
        + [
            record(NOW, 900, mmsi="316000004"),
            record(NOW + timedelta(minutes=1), -900, mmsi="316000004", accepted=False),
        ]
    )
    assert [c["mmsi"] for c in crossings] == ["316001234"]
    c = crossings[0]
    assert c["kind"] == "arrival"
    # Interpolated by distance: 600 m before and 200 m after the line.
    assert c["at"] == pytest.approx(NOW.timestamp() + 90)
    assert meta["316001234"]["ship_type"] == 70


def test_replay_event_restores_static_fields_from_vessel_snapshot():
    event = replay_event(
        {
            "event": {
                "mmsi": "316001234",
                "at": iso(NOW),
                "received_at": iso(NOW),
                "static": {"name": "LIVE"},
            },
            "vessel": {
                "name": "OLD",
                "ship_type": 70,
                "length_m": 180,
                "destination": None,
                "field_updated_at": {},
            },
        }
    )
    assert event["static"] == {"name": "LIVE", "ship_type": 70, "length_m": 180}


def build_source(path):
    """Record a synthetic inbound cargo transit the way the live collector would."""
    settings = Settings(hopa_enabled=False, archive_enabled=False)
    store = Store(path)
    start = NOW - timedelta(minutes=60)
    store.ingest(
        {
            "mmsi": "316001234",
            "at": iso(start - timedelta(minutes=1)),
            "received_at": iso(start - timedelta(minutes=1)),
            "type": "ShipStaticData",
            "source_clock": True,
            "static": {"name": "TEST LAKER", "ship_type": 70, "length_m": 180},
        },
        settings,
    )
    # ~8 kn toward the canal from 14 km out, reported every minute, through to the harbour.
    for minute in range(62):
        at = start + timedelta(minutes=minute)
        along = 14000 - minute * 247
        event = decode(message(at=at, along=along), at)
        store.ingest(event, settings)
    store.close()
    return start, start + timedelta(minutes=62)


def test_replay_reproduces_forecasts_and_scores_them(tmp_path):
    source = tmp_path / "source.sqlite3"
    start, end = build_source(source)
    out = tmp_path / "run"
    stats = asyncio.run(simulate(sqlite_records(source), out, Settings(hopa_enabled=False), tick_seconds=30))
    assert stats["records"] == 62 and stats["accepted"] == 62
    assert stats["refreshes"] > 60
    # Observations must be recorded like live: passage learning reads berth context from them.
    import sqlite3

    run_db = sqlite3.connect(out / "canalwatch.sqlite3")
    assert run_db.execute("SELECT count(*) FROM observations").fetchone()[0] == 62
    assert not (out / "ais-archive").exists()
    run_db.close()

    report = score_database(sqlite_records(source), out / "canalwatch.sqlite3", start, end, warmup_minutes=0)
    assert report["truth"]["crossings_scored"] == 1
    assert report["detection"]["recall"] == 1.0
    cargo = report["classes"]["cargo_inbound"]
    assert cargo["forecast_rate"] == 1.0
    assert cargo["warned_12min_rate"] == 1.0
    assert cargo["first_shown_lead_min"]["p50"] > 30
    assert 0 < cargo["continuity_mean"] <= 1
    assert "cargo_inbound" in format_report(report)
    assert "detection recall" in compare_reports([report, report], ["a", "b"])


def test_replay_refuses_a_non_empty_output_directory(tmp_path):
    (tmp_path / "settings.json").write_text("{}")
    with pytest.raises(RuntimeError, match="not empty"):
        asyncio.run(simulate([], tmp_path, Settings()))


def test_replay_never_writes_the_source(tmp_path):
    source = tmp_path / "source.sqlite3"
    build_source(source)
    before = source.stat().st_mtime_ns
    asyncio.run(simulate(sqlite_records(source), tmp_path / "run", Settings(hopa_enabled=False)))
    assert source.stat().st_mtime_ns == before


def test_scoring_handles_episodes_revised_at_the_same_instant():
    from canalwatch.scoring import score

    t = NOW.timestamp()

    def revision(pid):
        return {
            "id": pid,
            "mmsi": "316001234",
            "direction": "inbound",
            "status": "forecast",
            "headline_eligible": True,
            "event_probability": 0.9,
            "crossing_p10": iso(NOW + timedelta(minutes=8)),
            "crossing_p50": iso(NOW + timedelta(minutes=10)),
            "crossing_p90": iso(NOW + timedelta(minutes=12)),
        }

    episodes = {"a": [(t, revision("a"))], "b": [(t, revision("b"))]}
    crossing = {"mmsi": "316001234", "kind": "arrival", "at": t + 600, "earliest": t + 540, "latest": t + 660}
    report = score([crossing], {"316001234": {"ship_type": 70}}, episodes, t - 3600, t + 7200, 0)
    assert report["classes"]["cargo_inbound"]["episodes_per_crossing"] == 2
