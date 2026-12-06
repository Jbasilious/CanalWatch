import math

from .config import Settings

EARTH_RADIUS = 6371000.0
KNOT = 0.514444


def project(lat: float, lon: float, settings: Settings) -> tuple[float, float]:
    """Along channel (+lake), cross channel; metres from the bridge."""
    east = (
        math.radians(lon - settings.bridge_lon) * EARTH_RADIUS * math.cos(math.radians(settings.bridge_lat))
    )
    north = math.radians(lat - settings.bridge_lat) * EARTH_RADIUS
    angle = math.radians(settings.canal_bearing_deg)
    return east * math.sin(angle) + north * math.cos(angle), east * math.cos(angle) - north * math.sin(angle)


def unproject(along: float, cross: float, settings: Settings) -> tuple[float, float]:
    angle = math.radians(settings.canal_bearing_deg)
    east = along * math.sin(angle) + cross * math.cos(angle)
    north = along * math.cos(angle) - cross * math.sin(angle)
    return settings.bridge_lat + math.degrees(north / EARTH_RADIUS), settings.bridge_lon + math.degrees(
        east / (EARTH_RADIUS * math.cos(math.radians(settings.bridge_lat)))
    )


def geo_point(lat: float, lon: float, properties: dict, ident=None) -> dict:
    feature = {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": properties,
    }
    if ident is not None:
        feature["id"] = ident
    return feature


def channel_features(s: Settings) -> list[dict]:
    def coords(a, c):
        lat, lon = unproject(a, c, s)
        return [lon, lat]

    return [
        geo_point(
            s.bridge_lat,
            s.bridge_lon,
            {
                "kind": "bridge",
                "name": "Burlington Canal Lift Bridge",
                "nominal_lowered_clearance_m": s.lowered_clearance_m,
            },
            "bridge",
        ),
        {
            "type": "Feature",
            "id": "canal",
            "geometry": {"type": "LineString", "coordinates": [coords(-1100, 0), coords(1200, 0)]},
            "properties": {"kind": "channel_axis", "approximate": True},
        },
        {
            "type": "Feature",
            "id": "crossing-gate",
            "geometry": {"type": "LineString", "coordinates": [coords(0, -150), coords(0, 150)]},
            "properties": {"kind": "port_crossing_gate", "approximate": True},
        },
    ]
