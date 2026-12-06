import json
from datetime import datetime, timedelta

import pytest

from canalwatch.ais import decode, parse_time, resolve_eta
from canalwatch.config import UTC, iso
from conftest import NOW, message


@pytest.mark.parametrize(
    "kind", ["PositionReport", "StandardClassBPositionReport", "ExtendedClassBPositionReport"]
)
def test_all_position_classes_binary_frames(kind):
    result = decode(json.dumps(message(kind=kind)).encode(), NOW)
    assert result["position"]["sog_kn"] == 8
    assert result["source_clock"] is True
    assert result["position"]["nav_status"] == 0


@pytest.mark.parametrize(
    "values", [{"Latitude": 91}, {"Longitude": 181}, {"Latitude": "NaN"}, {"Valid": False}]
)
def test_invalid_positions(values):
    assert decode(message(**values), NOW) is None


def test_unavailable_movement_values_not_real_readings():
    p = decode(message(Sog=102.3, Cog=360, TrueHeading=511), NOW)["position"]
    assert p["sog_kn"] is p["cog_deg"] is p["heading_deg"] is None


def test_future_source_time_rejected():
    assert decode(message(at=NOW + timedelta(minutes=3)), NOW) is None


def test_go_style_timestamp_and_missing_clock():
    assert parse_time("2026-09-16 15:00:00.000000 +0000 UTC", NOW) == (NOW, True)
    assert parse_time("garbage", NOW) == (NOW, False)


def test_static_dimensions_draught_not_height():
    obj = message(
        kind="ShipStaticData",
        Name="CARGO@@",
        Type=70,
        Dimension={"A": 150, "B": 30, "C": 10, "D": 10},
        MaximumStaticDraught=8.1,
        Destination="HAMILTON@@",
        Eta={"Month": 9, "Day": 16, "Hour": 18, "Minute": 0},
    )
    static = decode(obj, NOW)["static"]
    assert static["length_m"] == 180
    assert static["beam_m"] == 20
    assert static["draught_reported"] == 8.1
    assert "air_draft_m" not in static
    assert static["declared_eta"] == iso(NOW.replace(hour=18))


def test_split_class_b_static_reports():
    obj = message(
        kind="StaticDataReport",
        ReportA={"Valid": True, "Name": "SAILBOAT"},
        ReportB={"Valid": False, "ShipType": 0},
    )
    assert decode(obj, NOW)["static"]["name"] == "SAILBOAT"
    obj = message(
        kind="StaticDataReport",
        ReportA={"Valid": False, "Name": ""},
        ReportB={
            "Valid": True,
            "ShipType": 36,
            "CallSign": "ABC",
            "Dimension": {"A": 8, "B": 2, "C": 2, "D": 1},
        },
    )
    assert decode(obj, NOW)["static"]["ship_type"] == 36
    assert decode(obj, NOW)["static"]["length_m"] == 10


def test_eta_resolves_new_year_and_leap_year():
    now = datetime(2026, 12, 31, tzinfo=UTC)
    assert resolve_eta({"Month": 1, "Day": 1, "Hour": 8, "Minute": 0}, now).startswith("2027-01-01")
    assert resolve_eta(
        {"Month": 2, "Day": 29, "Hour": 8, "Minute": 0}, datetime(2028, 2, 28, tzinfo=UTC)
    ).startswith("2028-02-29")
    assert resolve_eta({"Month": 0, "Day": 0, "Hour": 24, "Minute": 60}, NOW) is None
    assert resolve_eta({"Month": 2, "Day": 2, "Hour": 8, "Minute": 0}, NOW) is None


def test_malformed_ship_type_and_auxiliary_dimensions():
    assert "ship_type" not in decode(message(kind="ShipStaticData", Type="bad data"), NOW)["static"]
    obj = message(
        kind="StaticDataReport",
        mmsi="983160001",
        ReportB={"Valid": True, "ShipType": 37, "Dimension": {"A": 400, "B": 100, "C": 50, "D": 20}},
    )
    assert "length_m" not in decode(obj, NOW)["static"]
