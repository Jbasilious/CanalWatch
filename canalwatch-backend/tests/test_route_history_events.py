import gzip
import json
import math
import sqlite3
import subprocess
from datetime import timedelta

import pytest

from canalwatch.ais import decode
from canalwatch.analysis import export, tsv
from canalwatch.config import Settings, iso
from canalwatch.events import arrival_risk
from canalwatch.geometry import KNOT, unproject
from canalwatch.ports import correlate_port_calls, match_port_rows
from canalwatch.predictor import Predictor, lift_eligibility
from canalwatch.routes import RouteModel, route_projection, lengths
from canalwatch.storage import Store
from conftest import NOW, message, vessel
from test_port_forecasts import board


def test_projection_uses_intercept_plus_curve_length():
    points = [[5000, 2000], [3000, 2000], [1000, 0], [0, 0]]
    m = route_projection((5000, 2500), points)
    assert m["cross_track_m"] == 500
    assert m["remaining_route_m"] == pytest.approx(2000 + math.hypot(2000, 2000) + 1000)
    assert m["remaining_route_m"] + m["cross_track_m"] > math.hypot(5000, 2500)


def trips(settings, direction="inbound"):
    result = []
    for j in range(5):
        points = []
        sign = 1 if direction == "inbound" else -1
        for i in range(31):
            along = 6000 - i * 200
            cross = max(0, (along - 1200) * 0.35) + (j - 2) * 6 * (along / 6000)
            lat, lon = unproject(sign * along, cross, settings)
            points.append(dict(lat=lat, lon=lon, at=iso(NOW - timedelta(hours=j + 1, seconds=(30 - i) * 60))))
        result.append(
            dict(
                at=points[-1]["at"],
                direction=direction,
                points=points,
                commercial=True,
                length_m=150,
                ship_type=70,
                berth="14",
            )
        )
    return result


def test_only_completed_transits_train_directional_routes_and_speeds(settings):
    m = RouteModel()
    p = trips(settings)
    m.train(p[:4], settings)
    assert m.learned == []
    m.train(p + trips(settings, "outbound"), settings)
    assert {r["direction"] for r in m.learned} == {"inbound", "outbound"}
    route = next(r for r in m.learned if r["direction"] == "inbound")
    assert route["passages"] == 5 and route["berth"] == "14"
    assert route["points"][-1] == [0, 0]
    assert lengths(route["points"])[0] > 6000
    matched = route_projection(route["points"][0], route["points"])
    seconds, basis = m.eta(route, matched, 6, vessel(), settings)
    assert seconds > 600 and basis["learned_speed_segments"] > 0
    assert all(f["properties"]["approximate"] for f in m.features(settings))


def test_route_speed_profile_slows_fast_ship_and_is_configurable(settings):
    m = RouteModel()
    v = vessel(along=12000, delta=-600)
    p, matched = m.match(v["position"], "inbound", settings)
    eta, basis = m.eta(p, matched, 20, v, settings)
    assert eta > 12000 / (20 * KNOT) * 1.4
    slow = settings.model_copy(deep=True)
    for band in slow.speed_profile:
        band.large_kn = 2
    assert m.eta(p, matched, 20, v, slow)[0] > eta
    assert basis["segment_m"] == 200


def test_waiting_sailboat_creates_demand_dependent_slot_and_moored_boat_does_not(settings):
    at = NOW + timedelta(minutes=24)
    v = vessel(now=at, along=450, delta=0, kind=36, length=8)
    result = Predictor().update([v], settings, at)
    p = result["next_lift"]
    assert p["kind"] == "recreational" and p["timing_stage"] == "waiting_for_slot"
    assert p["pleasure_slots"] == [iso(NOW + timedelta(minutes=30))]
    assert p["requires_lift_probability"] == 0.9
    assert Predictor().update([], settings, at)["bridge_events"] == []
    v["position"]["nav_status"] = 5
    assert Predictor().update([v], settings, at)["bridge_events"] == []


def test_waiting_sailboat_can_belong_to_slot_just_started(settings):
    at = NOW + timedelta(seconds=30)
    p = Predictor().update([vessel(now=at, along=400, delta=0, kind=36, length=9)], settings, at)[
        "current_lift"
    ]
    assert p["pleasure_slots"] == [iso(NOW)]
    assert p["crossing_p50"] > iso(at)


def test_commercial_and_recreational_passages_remain_separate_when_spaced(settings):
    at = NOW + timedelta(minutes=21)
    ships = [
        vessel(now=at, along=2400),
        vessel(now=at, along=-2600, delta=240, mmsi="316001235"),
        vessel(now=at, along=400, delta=0, kind=36, length=8, mmsi="316001236"),
    ]
    b = Predictor().update(ships, settings, at)
    assert len(b["bridge_events"]) == 3
    assert sum(e["member_count"] for e in b["bridge_events"]) == 3
    assert all(e["confirmed"] is False for e in b["bridge_events"])
    assert max(e["probability_lower_bound"] for e in b["bridge_events"]) == max(
        p["event_probability"] for p in b["candidates"]
    )
    for p in b["candidates"]:
        for name in ("closure_start", "crossing", "reopen"):
            assert p[name + "_p10"] <= p[name + "_p50"] <= p[name + "_p90"]
        assert all(start < crossing < reopen for start, crossing, reopen in p["scenarios"])
        if p["kind"] == "commercial":
            assert p["pleasure_slots"] == []


def test_tug_harbour_motion_does_not_create_a_commuter_alert(settings):
    v = vessel(kind=52, length=20, along=-6000, delta=240)
    assert Predictor().update([v], settings, NOW)["bridge_events"] == []
    cargo = vessel(kind=70, length=20, along=-6000, delta=240)
    assert Predictor().update([cargo], settings, NOW)["bridge_events"]


def test_non_cargo_length_does_not_override_verified_clearance(settings):
    p = dict(
        air_draft_m=2,
        requires_lift=False,
        source="Measured vessel",
        verified_on="2026-01-01",
        valid_until="2026-12-31",
    )
    assert (
        lift_eligibility(vessel(kind=60, length=130, profile=p), settings, NOW)["category"] == "not_expected"
    )
    v = vessel(kind=0, length=0, port_context={"vessel_type": "Bulk carrier"})
    assert lift_eligibility(v, settings, NOW)["requires_lift_probability"] == 0.995


def test_ais_passage_keeps_predicted_reopening_without_claiming_bridge_state(settings):
    engine = Predictor()
    engine.update([vessel(along=600)], settings, NOW)
    at = NOW + timedelta(minutes=4)
    v = vessel(
        now=at,
        along=-300,
        delta=-240,
        latest_ais_crossing=dict(kind="arrival", at=iso(at - timedelta(seconds=30))),
    )
    b = engine.update([v], settings, at)
    assert b["current_event"]["state"] == "EXPECTED_ACTIVE"
    assert b["current_event"]["confirmed"] is False
    assert b["candidates"][0]["passage_observed_at"] == v["latest_ais_crossing"]["at"]


def test_arrival_risk_has_no_zero_baseline_and_uses_arrival_distribution(settings):
    assert arrival_risk({}, 15, NOW)["probability"] is None
    assert arrival_risk({}, 120, NOW)["state"] == "unknown"
    p = dict(
        status="forecast",
        evidence_at=iso(NOW),
        event_probability=0.8,
        scenarios=[[NOW.timestamp() + 600, NOW.timestamp() + 1000, NOW.timestamp() + 1200]],
    )
    b = dict(candidates=[p], commuter_settings={"road_queue_clearance_minutes": 4})
    assert arrival_risk(b, 22, NOW, uncertainty=0)["probability"] == 0.8
    assert arrival_risk(b, 25, NOW, uncertainty=0)["probability"] == 0
    assert 0 < arrival_risk(b, 25, NOW, uncertainty=5)["probability"] < 0.8
    assert arrival_risk(b, 15, NOW, quality="stale")["probability"] is None


def test_frontend_and_backend_commuter_calculation_agree(settings):
    b = Predictor().update([vessel(along=4500), vessel(along=6500, mmsi="316001235")], settings, NOW)
    js = (
        "import{commuterRisk}from'./canalwatch/static/model.mjs';let input='';for await(const x of process.stdin) input+=x;const b=JSON.parse(input);console.log(JSON.stringify([0,15,30,70,150].map(m=>commuterRisk(b,m,"
        + str(int(NOW.timestamp() * 1000))
        + "))));"
    )
    results = json.loads(
        subprocess.run(
            ["node", "--input-type=module", "-e", js],
            input=json.dumps(b),
            text=True,
            capture_output=True,
            check=True,
        ).stdout
    )
    for offset, actual in zip([0, 15, 30, 70, 150], results):
        expected = arrival_risk(b, offset, NOW)
        assert actual["state"] == expected["state"]
        for field in (
            "probability_lower_bound",
            "probability_upper_bound",
            "expected_delay_lower_minutes",
            "expected_delay_upper_minutes",
        ):
            if expected.get(field) is None:
                assert actual.get(field) is None
            else:
                assert actual[field] == pytest.approx(expected[field], abs=0.051)


def test_archive_retains_rejected_positions_static_features_and_exports(tmp_path, settings):
    db = Store(tmp_path / "canalwatch.sqlite3")
    e = decode(message(), NOW)
    e["static"].update(ship_type=70, length_m=25, imo=1234567)
    assert db.ingest(e, settings)
    assert not db.ingest(e, settings)
    db.record_port_snapshot({"fetched_at": iso(NOW), "rows": [{"vessel_name": "A\tB\\C\nD"}]})
    counts = export(tmp_path / "canalwatch.sqlite3", tmp_path / "exports")
    assert counts["ais_observations"] == 2 and counts["hopa_snapshots"] == 1
    records = [json.loads(x) for x in (tmp_path / "exports/ais_observations.jsonl").read_text().splitlines()]
    assert records[0]["payload"]["vessel"]["length_m"] == 25
    assert records[0]["payload"]["features"]["remaining_route_m"] > 0
    assert records[1]["accepted"] == 0
    source = db.source_id
    db.close()
    archive = next((tmp_path / "ais-archive").glob("*.gz"))
    archived = [json.loads(x) for x in gzip.decompress(archive.read_bytes()).splitlines()]
    assert len(archived) == 2 and archived[1]["disposition"] == "duplicate_or_out_of_order"
    assert archived[1]["observation_id"] > archived[0]["observation_id"]
    db = Store(tmp_path / "canalwatch.sqlite3")
    assert db.source_id == source
    db.prune(NOW + timedelta(days=8), settings)
    assert db.history_stats()["positions_retained"] == 0
    assert db.history_stats()["observations_retained"] == 2
    db.close()
    assert tsv("A\tB\\C\nD") == r"A\tB\\C\nD"


def test_additive_database_upgrade_preserves_existing_positions(tmp_path, settings):
    path = tmp_path / "canalwatch.sqlite3"
    legacy = sqlite3.connect(path)
    legacy.executescript(
        'CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL); INSERT INTO meta VALUES("owner_marker", "123"); CREATE TABLE profiles(mmsi TEXT PRIMARY KEY,data TEXT NOT NULL);'
    )
    legacy.commit()
    legacy.close()
    db = Store(path)
    assert db.get_meta("owner_marker") == 123
    assert db.db.execute("PRAGMA user_version").fetchone()[0] == 2
    assert db.ingest(decode(message(), NOW), settings)
    db.close()


def test_legacy_custom_timing_migrates_and_new_ranges_take_precedence():
    s = Settings.model_validate({"commercial_lead_minutes": 10, "commercial_duration_minutes": 50})
    assert (s.commercial_closure_lead_min, s.commercial_closure_lead_max) == (5, 15)
    assert (s.commercial_duration_min, s.commercial_duration_max) == (37.5, 75)
    s = Settings.model_validate(
        {"commercial_lead_minutes": 10, "commercial_closure_lead_min": 3, "commercial_closure_lead_max": 7}
    )
    assert s.commercial_closure_lead_min == 3
    with pytest.raises(ValueError):
        Settings(commercial_duration_min=90, commercial_duration_max=30)


def test_imo_match_conflicts_and_observed_berth_departure(settings):
    v = vessel(along=-4000, delta=240, imo=1234567, departing_berth=True)
    row = board("in_port", NOW - timedelta(days=4), imo="1234567")
    matched = match_port_rows(row, [v])[0]
    assert matched["match_confirmed"] is True and matched["match_method"] == "imo"
    wrong = board(imo="9876543", mmsi=v["mmsi"])
    assert match_port_rows(wrong, [v])[0]["matched_mmsi"] is None
    out = correlate_port_calls(row, [v], settings.model_copy(update={"hopa_enabled": True}), NOW, [])[0]
    assert out["supports_forecast"] and out["canal_direction"] == "outbound"
    assert v["port_context"]["event_kind"] == "in_port"


def test_history_revisions_capture_changes_without_repeating_final_state(tmp_path, settings):
    db = Store(tmp_path / "canalwatch.sqlite3")
    engine = Predictor()
    data = engine.update([vessel(along=4000)], settings, NOW)["history_updates"]
    db.save_predictions(data, NOW, settings)
    db.save_predictions(data, NOW + timedelta(seconds=10), settings)
    assert db.history_stats()["prediction_revisions"] == 1
    db.save_predictions(data, NOW + timedelta(seconds=60), settings)
    assert db.history_stats()["prediction_revisions"] == 2
    data[0]["status"] = "cancelled"
    db.save_predictions(data, NOW + timedelta(seconds=61), settings)
    db.save_predictions(data, NOW + timedelta(hours=1), settings)
    assert db.history_stats()["prediction_revisions"] == 3
    db.close()


def test_invalid_explicit_identity_cannot_fall_back_to_same_name():
    assert match_port_rows(board(mmsi="invalid"), [vessel()])[0]["matched_mmsi"] is None
    assert match_port_rows(board(imo="123"), [vessel()])[0]["matched_mmsi"] is None


def test_pleasure_forecast_keeps_identity_while_its_slot_range_changes(settings):
    engine = Predictor()
    first = engine.update([vessel(along=3000, kind=36, length=9)], settings, NOW)["candidates"][0]
    assert first["kind"] == "recreational" and first["pleasure_slots"]
    later = NOW + timedelta(seconds=30)
    # The stored range was wider; the new one is a subset. Still the same opening.
    engine.episodes[first["id"]]["pleasure_slots"] = first["pleasure_slots"] + ["2026-09-16T23:30:00.000000Z"]
    second = engine.update([vessel(now=later, along=2880, kind=36, length=9)], settings, later)
    assert [p["id"] for p in second["candidates"]] == [first["id"]]
    # A completely different set of slots is a different opening.
    engine.episodes[first["id"]]["pleasure_slots"] = ["2026-09-16T23:30:00.000000Z"]
    third = engine.update([vessel(now=later, along=2880, kind=36, length=9)], settings, later)
    assert len({p["id"] for p in third["candidates"]}) == 2


@pytest.mark.parametrize("kind", [51, 55])
def test_rescue_and_police_harbour_motion_does_not_create_a_commuter_alert(settings, kind):
    boat = vessel(kind=kind, length=20, along=-6000, delta=240)
    assert Predictor().update([boat], settings, NOW)["bridge_events"] == []
    # Close to the canal, the same boat is still forecast.
    near = vessel(kind=kind, length=20, along=-1200, delta=240)
    assert Predictor().update([near], settings, NOW)["bridge_events"]
