from datetime import datetime, timedelta

import pytest

from canalwatch.ais import decode
from canalwatch.config import Settings, UTC, iso
from canalwatch.geometry import unproject

NOW = datetime(2026, 9, 16, 15, 0, tzinfo=UTC)


@pytest.fixture
def settings():
    return Settings(hopa_enabled=False)


def message(at=NOW, along=2000, cross=0, mmsi="316001234", kind="PositionReport", **extra):
    s = Settings()
    lat, lon = unproject(along, cross, s)
    body = {
        "Valid": True,
        "UserID": int(mmsi),
        "Latitude": lat,
        "Longitude": lon,
        "Sog": 8,
        "Cog": 238 if along > 0 else 58,
        "TrueHeading": 511,
        "NavigationalStatus": 0,
        **extra,
    }
    return {
        "MessageType": kind,
        "MetaData": {"MMSI": int(mmsi), "ShipName": "TEST VESSEL", "time_utc": iso(at)},
        "Message": {kind: body},
    }


def vessel(now=NOW, along=2000, delta=-240, cross=0, kind=70, length=180, mmsi="316001234", **extra):
    points = []
    for at, a in [(now - timedelta(seconds=60), along - delta), (now, along)]:
        obj = decode(message(at=at, along=a, cross=cross, mmsi=mmsi), at)
        points.append({**obj["position"], "source_clock": True, "at": iso(at), "received_at": iso(at)})
    return {
        "mmsi": mmsi,
        "name": "TEST VESSEL",
        "ship_type": kind,
        "length_m": length,
        "track": points,
        "position": points[-1],
        **extra,
    }
