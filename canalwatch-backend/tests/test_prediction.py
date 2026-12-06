import math
from datetime import datetime, timedelta

import pytest

from canalwatch.config import Profile
from canalwatch.geometry import unproject
from canalwatch.predictor import Predictor, approach, lift_eligibility, pleasure_slot
from conftest import NOW, vessel


def profile(**values):
    return {
        "source": "Measured vessel height",
        "verified_on": "2026-01-01",
        "valid_until": "2026-12-31",
        **values,
    }


@pytest.mark.parametrize(
    "air_draft,category",
    [(2.99, "not_expected"), (3.0, "required"), (4.25, "required"), (12.0, "required")],
)
def test_height_clearance_margin(settings, air_draft, category):
    result = lift_eligibility(
        vessel(kind=37, length=8, profile=profile(air_draft_m=air_draft)), settings, NOW
    )
    assert result["category"] == category


def test_expired_height_does_not_suppress_ship(settings):
    v = vessel(kind=0, profile=profile(air_draft_m=2, valid_until="2026-02-01"))
    assert lift_eligibility(v, settings, NOW)["category"] == "likely"


def test_small_sailboat_mast_is_not_ignored(settings):
    v = vessel(kind=36, length=8)
    assert lift_eligibility(v, settings, NOW)["category"] == "likely"
    result = Predictor().update([v], settings, NOW)
    assert result["next_lift"] is not None
    assert len(result["candidates"]) == 1
    assert "slot" in result["candidates"][0]["basis"]


def test_small_motorboat_low_likelihood_not_categorical_exclusion(settings):
    v = vessel(kind=37, length=8)
    assert lift_eligibility(v, settings, NOW)["category"] == "low_likelihood"


def test_underwater_draught_is_not_air_draft(settings):
    v = vessel(kind=0, draught_reported=1.5)
    assert lift_eligibility(v, settings, NOW)["category"] == "likely"


def test_known_small_boat_not_candidate(settings):
    v = vessel(kind=37, length=8, profile=profile(air_draft_m=2))
    assert Predictor().update([v], settings, NOW)["candidates"] == []


def test_conflicting_profile_rejected():
    with pytest.raises(ValueError):
        Profile(**profile(air_draft_m=20, requires_lift=False))


def test_inbound_and_outbound_eta(settings):
    inbound = approach(vessel(along=2400), settings, NOW)
    outbound = approach(vessel(along=-2400, delta=240), settings, NOW)
    assert inbound["state"] == outbound["state"] == "approaching"
    assert inbound["direction"] == "inbound"
    assert outbound["direction"] == "outbound"
    assert inbound["bridge_eta"] == outbound["bridge_eta"]


@pytest.mark.parametrize(
    "v,expected",
    [
        (vessel(delta=240), "moving_away"),
        (vessel(delta=0), "stationary"),
        (vessel(cross=2000), "not_approaching"),
    ],
)
def test_nonapproaches(settings, v, expected):
    assert approach(v, settings, NOW)["state"] == expected


def test_course_turning_away_overrides_long_baseline(settings):
    v = vessel()
    v["position"]["cog_deg"] = 58
    assert approach(v, settings, NOW)["state"] == "turning_away"


def test_stale_data_rejected_but_single_fix_has_preliminary_eta(settings):
    assert approach(vessel(), settings, NOW + timedelta(minutes=5))["state"] == "stale"
    v = vessel()
    v["track"] = [v["position"]]
    ap = approach(v, settings, NOW)
    assert ap["state"] == "approaching"
    assert ap["provisional"] is True
    assert ap["timing_stage"] == "preliminary"
    assert ap["position_count"] == 1


def test_forecast_id_stable_and_turn_away_cancels(settings):
    engine = Predictor()
    p = engine.update([vessel(along=6000)], settings, NOW)["next_lift"]
    later = NOW + timedelta(seconds=30)
    q = engine.update([vessel(now=later, along=5880)], settings, later)["next_lift"]
    assert p["id"] == q["id"]
    result = engine.update([vessel(now=later, along=5880, delta=240)], settings, later)
    assert result["next_lift"] is None
    assert engine.episodes[p["id"]]["status"] == "cancelled"


def test_outage_retains_uncertain_window_and_then_expires(settings):
    engine = Predictor()
    engine.update([vessel(along=1200)], settings, NOW)
    result = engine.update([], settings, NOW + timedelta(minutes=5))
    assert result["next_lift"] is None
    assert result["candidates"][0]["status"] == "uncertain"
    assert Predictor(result["candidates"]).update([], settings, NOW + timedelta(hours=3))["candidates"] == []


def test_multi_vessel_windows_merge_and_offseason_clears(settings):
    engine = Predictor()
    ships = [vessel(mmsi="316001234"), vessel(mmsi="316001235", along=-2400, delta=240)]
    result = engine.update(ships, settings, NOW)
    assert len(result["closure_windows"]) == 1
    assert len(result["closure_windows"][0]["mmsis"]) == 2
    assert engine.update(ships, settings, NOW, active=False)["candidates"] == []


def test_slot_rounds_up_without_automatic_openings(settings):
    assert pleasure_slot(NOW + timedelta(minutes=1)).minute == 30
    assert pleasure_slot(NOW) == NOW
    assert Predictor().update([], settings, NOW)["next_lift"] is None


def test_current_possible_lift_separate_from_next(settings):
    ships = [vessel(along=600), vessel(along=6000, mmsi="316001235")]
    result = Predictor().update(ships, settings, NOW)
    assert result["current_lift"]["mmsi"] == "316001234"
    assert result["next_lift"]["mmsi"] == "316001235"


def test_cargo_without_dimensions_requires_lift(settings):
    assert lift_eligibility(vessel(kind=70, length=0), settings, NOW)["category"] == "required"


@pytest.mark.parametrize("kind", [30, 31, 32, 33, 34, 40, 49, 50, 52, 53, 54, 59, 60, 69, 70, 79, 80, 89])
def test_commercial_types_do_not_wait_for_height_or_minimum_size(settings, kind):
    result = lift_eligibility(vessel(kind=kind, length=8), settings, NOW)
    assert result["category"] == ("required" if kind >= 70 else "likely")
    assert result["assumed"] is True
    assert result["source"] == ("cargo_assumption" if kind >= 70 else "commercial_assumption")


@pytest.mark.parametrize("length", [0, 8, 99.9, 100, 100.1, 225])
def test_all_cargo_lengths_require_lift_under_policy(settings, length):
    v = vessel(length=length, profile=profile(air_draft_m=2, requires_lift=False))
    el = lift_eligibility(v, settings, NOW)
    assert el["category"] == "required" and el["cargo"] is True
    assert el["requires_lift_probability"] == 0.995
    result = Predictor().update([v], settings, NOW)
    assert result["candidates"][0]["cargo"] is True
    assert "commercial_over_100m" not in result["candidates"][0]


def test_unknown_type_is_not_claimed_commercial_but_can_show_early_eta(settings):
    v = vessel(kind=0, length=0, along=6000)
    v["track"] = [v["position"]]
    result = Predictor().update([v], settings, NOW)
    p = result["next_lift"]
    assert p is not None and p["provisional"] is True
    assert p["lift_assumed"] is False
    assert v["lift_eligibility"]["category"] == "possible"


def test_single_fix_does_not_use_heading_in_place_of_missing_course(settings):
    v = vessel()
    v["track"] = [v["position"]]
    v["position"].update(cog_deg=None, heading_deg=238)
    assert approach(v, settings, NOW)["state"] == "warming_up"


def test_single_fix_at_anchor_does_not_start_an_eta(settings):
    v = vessel(along=6000)
    v["track"] = [v["position"]]
    v["position"]["nav_status"] = 1
    assert approach(v, settings, NOW)["state"] == "stationary"
    assert Predictor().update([v], settings, NOW)["next_lift"] is None


def test_entrance_route_accepts_off_axis_approach_without_aiming_at_span(settings):
    v = vessel(along=6000, cross=1800)
    old_lat, old_lon = unproject(6240, 1890, settings)
    v["track"][0].update(lat=old_lat, lon=old_lon)
    v["position"]["cog_deg"] = (settings.canal_bearing_deg + math.degrees(math.atan2(-1.5, -4))) % 360
    ap = approach(v, settings, NOW)
    assert ap["state"] == "approaching"
    assert ap["route_distance_m"] > math.hypot(6000, 1800)
    assert ap["speed_model"]["method"] == "segmented_route_speed_profile"
    assert ap["provisional"] is True


def test_parallel_off_axis_traffic_is_not_mistaken_for_canal_approach(settings):
    assert approach(vessel(along=6000, cross=1800), settings, NOW)["state"] == "not_approaching"


def test_impossible_position_jump_is_not_published(settings):
    assert approach(vessel(delta=-5000), settings, NOW)["state"] == "unreliable_track"


def test_early_eta_refines_without_changing_forecast_identity(settings):
    v = vessel(along=6000)
    v["track"] = [v["position"]]
    engine = Predictor()
    early = engine.update([v], settings, NOW)["next_lift"]
    later = NOW + timedelta(seconds=60)
    refined = engine.update([vessel(now=later, along=5760)], settings, later)["next_lift"]
    assert early["id"] == refined["id"]
    assert early["provisional"] is True and refined["provisional"] is True
    # Two positions improve timing, but do not turn seed routes into learned routes.
    assert refined["route_source"] == "unverified_geometric_prior"
    assert (
        datetime.fromisoformat(refined["opening_earliest"])
        <= datetime.fromisoformat(refined["opening_estimate"])
        <= datetime.fromisoformat(refined["opening_latest"])
    )


def test_slowing_vessel_can_retract_unobserved_lift_start(settings):
    engine = Predictor()
    first = engine.update([vessel(along=600)], settings, NOW)["current_lift"]
    later = NOW + timedelta(seconds=30)
    slow = vessel(now=later, along=570, delta=-30)
    slow["position"]["sog_kn"] = 1
    result = engine.update([slow], settings, later)
    assert result["current_lift"] is None
    assert result["next_lift"]["id"] == first["id"]
    assert result["next_lift"]["possible_started_at"] is None


def test_waiting_ship_has_no_invented_opening_time(settings):
    v = vessel(along=500, delta=0)
    result = Predictor().update([v], settings, NOW)
    assert result["next_lift"] is None and result["current_lift"] is None
    assert result["waiting_lift"]["mmsi"] == v["mmsi"]
    assert "opening_estimate" not in result["waiting_lift"]


def test_default_horizon_allows_distant_three_hour_outlook(settings):
    assert settings.horizon_minutes == 180
    result = Predictor().update([vessel(along=30000)], settings, NOW)
    assert result["next_lift"] is not None
    assert result["next_lift"]["provisional"] is True
    assert (
        Predictor().update([vessel(along=30000)], settings.model_copy(update={"horizon_minutes": 30}), NOW)[
            "next_lift"
        ]
        is None
    )
