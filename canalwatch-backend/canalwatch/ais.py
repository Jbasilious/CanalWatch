from __future__ import annotations

import json
import math
from datetime import datetime, timedelta

from .config import UTC, iso

POSITION_TYPES = ("PositionReport", "StandardClassBPositionReport", "ExtendedClassBPositionReport")
MESSAGE_TYPES = list(POSITION_TYPES) + ["ShipStaticData", "StaticDataReport"]


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def clean(value):
    return str(value).replace("@", "").strip()[:200] if value is not None else ""


def ship_type(value):
    n = number(value)
    return int(n) if n is not None and n.is_integer() and 1 <= n <= 99 else None


def parse_time(value, fallback: datetime) -> tuple[datetime, bool]:
    if not value:
        return fallback, False
    try:
        text = str(value).strip()
        if text.endswith(" UTC"):
            text = text[:-4]
        result = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if result.tzinfo is None:
            result = result.replace(tzinfo=UTC)
        return result.astimezone(UTC), True
    except ValueError:
        return fallback, False


def resolve_eta(eta: dict, now: datetime) -> str | None:
    try:
        month, day, hour, minute = (int(eta[k]) for k in ("Month", "Day", "Hour", "Minute"))
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            return None
        options = []
        for year in (now.year - 1, now.year, now.year + 1):
            try:
                options.append(datetime(year, month, day, hour, minute, tzinfo=UTC))
            except ValueError:
                pass
        candidate = min(options, key=lambda t: abs((t - now).total_seconds()))
        # A self-reported voyage ETA outside this window is probably stale/default.
        return iso(candidate) if now - timedelta(days=7) <= candidate <= now + timedelta(days=90) else None
    except (KeyError, ValueError, TypeError):
        return None


def dimensions(body: dict) -> dict:
    dim = body.get("Dimension") or body.get("Dimensions") or {}
    values = [number(dim.get(k)) for k in "ABCD"]
    out = {}
    if all(v is not None and v >= 0 for v in values[:2]) and sum(values[:2]) > 0:
        out["length_m"] = sum(values[:2])
    if all(v is not None and v >= 0 for v in values[2:]) and sum(values[2:]) > 0:
        out["beam_m"] = sum(values[2:])
    return out


def decode(raw: str | bytes | dict, received_at: datetime) -> dict | None:
    obj = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
    if not isinstance(obj, dict):
        return None
    kind = obj.get("MessageType")
    if kind not in MESSAGE_TYPES:
        return None
    body = (obj.get("Message") or {}).get(kind) or {}
    if body.get("Valid") is False:
        return None
    meta = obj.get("MetaData") or {}
    mmsi = str(meta.get("MMSI") or body.get("UserID") or "")
    if not mmsi.isdigit() or not 8 <= len(mmsi) <= 9:
        return None
    mmsi = mmsi.zfill(9)
    timestamp, source_clock = parse_time(meta.get("time_utc"), received_at)
    if timestamp > received_at + timedelta(seconds=60):
        return None
    static = {"name": clean(meta.get("ShipName"))}
    result = {
        "mmsi": mmsi,
        "at": iso(timestamp),
        "received_at": iso(received_at),
        "type": kind,
        "source_clock": source_clock,
        "static": static,
    }
    if kind in POSITION_TYPES:
        lat, lon = number(body.get("Latitude")), number(body.get("Longitude"))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        sog, cog, heading = (number(body.get(k)) for k in ("Sog", "Cog", "TrueHeading"))
        result["position"] = {
            "lat": lat,
            "lon": lon,
            "sog_kn": sog if sog is not None and 0 <= sog < 102.3 else None,
            "cog_deg": cog if cog is not None and 0 <= cog < 360 else None,
            "heading_deg": heading if heading is not None and 0 <= heading < 360 else None,
            "nav_status": body.get("NavigationalStatus", body.get("NavStatus")),
            "accuracy_high": body.get("PositionAccuracy"),
            "ais_class": "A" if kind == "PositionReport" else "B",
        }
        if kind == "ExtendedClassBPositionReport":
            static.update(dimensions(body))
            static.update(
                {"name": clean(body.get("Name")) or static["name"], "ship_type": ship_type(body.get("Type"))}
            )
    elif kind == "ShipStaticData":
        static.update(dimensions(body))
        static.update(
            {
                "name": clean(body.get("Name")) or static["name"],
                "ship_type": ship_type(body.get("Type")),
                "imo": body.get("ImoNumber"),
                "callsign": clean(body.get("CallSign")),
                "destination": clean(body.get("Destination")),
                "declared_eta": resolve_eta(body.get("Eta") or {}, timestamp),
                "eta_raw": body.get("Eta"),
                "draught_reported": body.get("MaximumStaticDraught"),
                "voyage_updated_at": iso(timestamp),
            }
        )
        # Keep the decoded draught as reported. It is NEVER a height input.
    elif kind == "StaticDataReport":
        part_a = body.get("ReportA") or {}
        part_b = body.get("ReportB") or {}
        if part_a.get("Valid") is not False:
            static["name"] = clean(part_a.get("Name")) or static["name"]
        if part_b.get("Valid") is not False:
            # Auxiliary craft MMSIs beginning 98 can encode the mother ship in dimension bits.
            if not mmsi.startswith("98"):
                static.update(dimensions(part_b))
            static.update(
                {"ship_type": ship_type(part_b.get("ShipType")), "callsign": clean(part_b.get("CallSign"))}
            )
    result["static"] = {k: v for k, v in static.items() if v is not None and v != "" and v != 0}
    if kind == "ShipStaticData":
        # Explicit unknown voyage fields clear a previous voyage's cached destination/ETA.
        result["static"]["declared_eta"] = static["declared_eta"]
        result["static"]["destination"] = static["destination"] or None
    return result
