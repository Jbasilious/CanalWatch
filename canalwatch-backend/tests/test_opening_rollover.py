from copy import deepcopy
from datetime import datetime, timedelta

from canalwatch.config import iso
from canalwatch.events import aggregate
from canalwatch.predictor import Predictor
from conftest import NOW, vessel


def test_observed_passage_expires_before_new_opening(settings):
    engine = Predictor()
    engine.update([vessel(along=600)], settings, NOW)
    crossed = NOW + timedelta(minutes=2)

    def departed(at):
        return vessel(
            now=at, along=-1200, delta=-240, latest_ais_crossing={"kind": "arrival", "at": iso(crossed)}
        )

    first = engine.update([departed(crossed)], settings, crossed)["current_event"]
    assert first is not None
    assert first["crossing_p50"] == iso(crossed)
    assert datetime.fromisoformat(first["reopen_p90"]) < crossed + timedelta(minutes=10)
    # Fresh positions of the departed ship must not prolong the old opening.
    later = crossed + timedelta(minutes=1)
    assert (
        engine.update([departed(later)], settings, later)["current_event"]["reopen_p90"]
        == first["reopen_p90"]
    )
    later = NOW + timedelta(minutes=35)
    b = engine.update([departed(later), vessel(now=later, along=600, mmsi="316001235")], settings, later)
    assert b["current_event"]["mmsis"] == ["316001235"]
    assert b["current_event"]["crossing_p50"] > iso(later)
    assert all(p["mmsi"] != "316001234" for p in b["candidates"])


def test_new_commercial_forecast_uses_clearance_not_hour_long_prior(settings):
    s = settings.model_copy(update={"commercial_duration_min": 60, "commercial_duration_max": 120})
    b = Predictor().update([vessel(along=600)], s, NOW)
    for _, crossing, end in b["candidates"][0]["scenarios"]:
        assert 120 < end - crossing < 600


def test_wide_overlapping_windows_do_not_chain_separate_passages(settings):
    p = Predictor().update([vessel(along=600)], settings, NOW)["candidates"][0]
    a, b = deepcopy(p), deepcopy(p)
    b["id"] += "-later"
    b["mmsi"] = "316001235"
    for field in [k for k in b if "_p" in k and isinstance(b[k], str)]:
        try:
            b[field] = iso(datetime.fromisoformat(b[field]) + timedelta(minutes=20))
        except ValueError:
            pass
    b["scenarios"] = [[x + 1200 for x in row] for row in b["scenarios"]]
    a["reopen_p50"] = iso(NOW + timedelta(hours=1))
    assert len(aggregate([a, b], settings, NOW)) == 2


def test_old_timing_is_not_restored_after_upgrade(settings):
    p = Predictor().update([vessel(along=600)], settings, NOW)["candidates"][0]
    p.pop("timing_revision")
    assert Predictor([p]).episodes == {}


def test_near_simultaneous_vessels_can_still_share_an_event(settings):
    b = Predictor().update([vessel(along=600), vessel(along=650, mmsi="316001235")], settings, NOW)
    assert len(b["bridge_events"]) == 1
    assert b["current_event"]["member_count"] == 2


def test_observed_crossing_bracket_is_preserved(settings):
    engine = Predictor()
    engine.update([vessel(along=600)], settings, NOW)
    at = NOW + timedelta(minutes=4)
    b = engine.update([vessel(now=at, along=-300, latest_ais_crossing={
        "kind": "arrival", "at": iso(at - timedelta(minutes=1)),
        "earliest_at": iso(at - timedelta(minutes=2)), "latest_at": iso(at),
    })], settings, at)
    event = b["current_event"]
    assert event["crossing_p10"] < event["crossing_p50"] < event["crossing_p90"]
    assert event["crossing_p90"] <= iso(at)
