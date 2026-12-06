import asyncio
from datetime import timedelta

import pytest

from canalwatch.ais import decode
from canalwatch.config import HOPA_SOURCE, Settings, iso
from canalwatch.ports import correlate_port_calls, match_port_rows
from canalwatch.predictor import Predictor
from canalwatch.service import Service
from conftest import NOW, message, vessel


def board(kind="expected_arrival", at=None, fetched=NOW, **extra):
    return {
        "fetched_at": iso(fetched),
        "rows": [
            {
                "id": "port-call",
                "vessel_name": "TEST VESSEL",
                "kind": kind,
                "at": iso(at or NOW + timedelta(minutes=45)),
                "fetched_at": iso(fetched),
                "source_url": HOPA_SOURCE,
                "fields": {},
                **extra,
            }
        ],
    }


def correlate(snapshot, ships, settings, crossings=None):
    return correlate_port_calls(
        snapshot, ships, settings.model_copy(update={"hopa_enabled": True}), NOW, crossings or []
    )


def test_hopa_arrival_supports_an_early_off_axis_lake_approach(settings):
    v = vessel(along=6000, cross=1800)
    assert Predictor().update([v], settings, NOW)["next_lift"] is None
    row = correlate(board(), [v], settings)[0]
    prediction = Predictor().update([v], settings, NOW)["next_lift"]
    assert row["canal_crossing_required"] is True and row["canal_direction"] == "inbound"
    assert row["supports_forecast"] is True
    assert prediction["timing_stage"] == "port_supported"
    assert prediction["provisional"] is True
    assert prediction["port_context"]["match_confirmed"] is False
    assert prediction["bridge_eta"] != row["at"]
    assert "unconfirmed" in prediction["reasons"][-1]


def test_hopa_departure_supports_harbour_route_to_exit(settings):
    v = vessel(along=-5000, delta=240, cross=1800)
    row = correlate(board("departed", NOW - timedelta(minutes=5)), [v], settings)[0]
    prediction = Predictor().update([v], settings, NOW)["next_lift"]
    assert row["canal_status"] == "outbound_passage_pending"
    assert prediction["direction"] == "outbound"
    assert prediction["timing_stage"] == "port_supported"


@pytest.mark.parametrize(
    "kind,along,delta,status",
    [
        ("expected_arrival", -5000, -240, "position_in_harbour"),
        ("departed", 5000, 240, "position_on_lake"),
    ],
)
def test_port_call_does_not_predict_a_second_crossing_after_passage(settings, kind, along, delta, status):
    v = vessel(along=along, delta=delta)
    row = correlate(board(kind, NOW), [v], settings)[0]
    assert row["canal_status"] == status
    assert row["supports_forecast"] is False and "port_context" not in v
    assert Predictor().update([v], settings, NOW)["next_lift"] is None


def test_departure_record_cannot_override_observed_movement_away(settings):
    v = vessel(along=-5000, delta=-240, cross=1800)
    correlate(board("departed", NOW), [v], settings)
    assert Predictor().update([v], settings, NOW)["next_lift"] is None


def test_in_port_does_not_mean_departing_and_stationary_has_no_eta(settings):
    v = vessel(along=-5000, delta=0)
    row = correlate(board("in_port", NOW - timedelta(days=1)), [v], settings)[0]
    assert row["canal_status"] == "reported_in_port"
    assert row["supports_forecast"] is False
    correlate(board("departed", NOW), [v], settings)
    assert Predictor().update([v], settings, NOW)["next_lift"] is None


def test_stale_port_board_does_not_supply_route_intent(settings):
    v = vessel(along=6000, cross=1800)
    row = correlate(board(fetched=NOW - timedelta(minutes=40)), [v], settings)[0]
    assert row["canal_status"] == "stale_port_record" and "port_context" not in v
    assert Predictor().update([v], settings, NOW)["next_lift"] is None


def test_schedule_alone_does_not_fabricate_a_bridge_countdown(settings):
    row = correlate(board(), [], settings)[0]
    assert row["canal_crossing_required"] is True
    assert row["canal_status"] == "awaiting_ais" and row["supports_forecast"] is False
    assert Predictor().update([], settings, NOW)["next_lift"] is None


def test_old_or_undated_departure_does_not_create_an_outbound_forecast(settings):
    v = vessel(along=-5000, delta=240, cross=1800)
    snapshot = board("departed", NOW - timedelta(days=2))
    assert correlate(snapshot, [v], settings)[0]["supports_forecast"] is False
    snapshot["rows"][0]["at"] = None
    assert correlate(snapshot, [v], settings)[0]["canal_status"] == "port_time_unknown"
    assert "port_context" not in v


def test_name_ambiguity_cannot_become_a_port_supported_forecast(settings):
    ships = [vessel(along=6000, cross=1800), vessel(mmsi="316001235", along=6000, cross=1800)]
    assert correlate(board(), ships, settings)[0]["matched_mmsi"] is None
    assert all("port_context" not in v for v in ships)
    assert Predictor().update(ships, settings, NOW)["next_lift"] is None


def test_explicit_mmsi_resolves_names_and_does_not_fall_back_on_conflict(settings):
    ships = [vessel(), vessel(mmsi="316001235")]
    match = match_port_rows(board(mmsi="316001235"), ships)[0]
    assert match["matched_mmsi"] == "316001235" and match["match_confirmed"] is True
    assert match_port_rows(board(mmsi="316009999"), ships[:1])[0]["matched_mmsi"] is None


def test_recorded_canal_crossing_is_returned_as_separate_evidence(settings):
    v = vessel(along=-5000, delta=0)
    row = correlate(
        board("in_port", NOW),
        [v],
        settings,
        [{"mmsi": v["mmsi"], "kind": "arrival", "at": iso(NOW - timedelta(minutes=20))}],
    )[0]
    assert row["last_ais_crossing"]["kind"] == "arrival"
    assert row["supports_forecast"] is False


def test_service_cross_references_cached_port_board_before_forecasting(tmp_path, monkeypatch):
    monkeypatch.setenv("AISSTREAM_API_KEY", "local-test-key")

    async def scenario():
        svc = Service(tmp_path)
        svc.config.replace(Settings(season_mode="active", hopa_enabled=True))
        try:
            for at, along in [(NOW - timedelta(seconds=60), 6240), (NOW, 6000)]:
                svc.store.ingest(decode(message(at=at, along=along, cross=1800), at), svc.config.settings)
            svc.store.set_meta("hopa", board())
            svc.collector["connected"] = True
            svc.last_ais_at = iso(NOW)
            await svc.refresh(NOW)
            assert svc.snapshot["bridge"]["next_lift"]["timing_stage"] == "port_supported"
            assert svc.ports()["port_board"][0]["supports_forecast"] is True
            ship = next(f for f in svc.geojson()["features"] if f["properties"].get("kind") == "vessel")
            assert ship["properties"]["port_context"]["direction"] == "inbound"
            await svc.refresh(NOW + timedelta(minutes=40))
            assert svc.snapshot["bridge"]["next_lift"] is None
            assert svc.ports()["port_board"][0]["supports_forecast"] is False
        finally:
            await svc.stop()

    asyncio.run(scenario())
