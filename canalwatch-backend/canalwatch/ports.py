from __future__ import annotations

import hashlib
import re
import urllib.error
import urllib.request
from datetime import datetime

from bs4 import BeautifulSoup

from .config import HOPA_SOURCE, TORONTO, Settings, iso
from .geometry import project


def normalized_name(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", value.upper())


def parse_hopa(html: str, fetched_at: datetime) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    tables_found = 0
    for table in soup.find_all("table"):
        trs = table.find_all("tr")
        if not trs:
            continue
        headers = [
            re.sub(r"\s+", " ", cell.get_text(" ", strip=True)).lower()
            for cell in trs[0].find_all(["th", "td"])
        ]
        if "vessel name" not in headers:
            continue
        if "expected arrival date" in headers:
            kind, time_header = "expected_arrival", "expected arrival date"
        elif "departure date" in headers:
            kind, time_header = "departed", "departure date"
        elif "arrival date" in headers:
            kind, time_header = "in_port", "arrival date"
        else:
            continue
        tables_found += 1
        for tr in trs[1:]:
            cells = [
                re.sub(r"\s+", " ", cell.get_text(" ", strip=True))[:500]
                for cell in tr.find_all(["td", "th"])
            ]
            if len(cells) != len(headers):
                continue
            fields = dict(zip(headers, cells))
            name, raw_time = fields["vessel name"], fields[time_header]
            if not name:
                continue
            parsed = None
            for fmt in ("%b %d %Y %I:%M%p", "%B %d %Y %I:%M%p", "%b %d, %Y %I:%M %p", "%Y-%m-%d %H:%M"):
                try:
                    parsed = datetime.strptime(raw_time, fmt).replace(tzinfo=TORONTO)
                    break
                except ValueError:
                    continue
            ident = hashlib.sha256(f"{kind}|{normalized_name(name)}|{raw_time}".encode()).hexdigest()[:24]
            rows.append(
                {
                    "id": ident,
                    "vessel_name": name,
                    "kind": kind,
                    "at": iso(parsed),
                    "reported_time_text": raw_time,
                    "timezone_assumed": "America/Toronto",
                    "source": "hopa_public_table",
                    "source_url": HOPA_SOURCE,
                    "fetched_at": iso(fetched_at),
                    "fields": fields,
                }
            )
    if tables_found < 3:
        raise ValueError("HOPA table structure changed or page incomplete; retaining previous data")
    return {
        "fetched_at": iso(fetched_at),
        "source_url": HOPA_SOURCE,
        "rows": rows,
        "table_count": tables_found,
    }


def fetch_hopa(now: datetime) -> dict:
    request = urllib.request.Request(
        HOPA_SOURCE,
        headers={
            "User-Agent": "CanalWatch/1.3 (personal bridge status collector; 15-minute cache)",
            "Accept": "text/html",
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        data = response.read(3_000_001)
        if len(data) > 3_000_000:
            raise ValueError("HOPA response exceeds size limit")
        return parse_hopa(data.decode("utf-8", errors="replace"), now)


def match_port_rows(snapshot: dict, vessels: list[dict]) -> list[dict]:
    names: dict[str, list[str]] = {}
    known = {v["mmsi"] for v in vessels}
    for v in vessels:
        key = normalized_name(v.get("name", ""))
        if key:
            names.setdefault(key, []).append(v["mmsi"])
    result = []
    for row in snapshot.get("rows", []):
        matches = names.get(normalized_name(row["vessel_name"]), [])
        declared = str(row.get("mmsi") or row.get("fields", {}).get("mmsi") or "").strip()
        has_identifier = bool(re.fullmatch(r"\d{9}", declared))
        exact = has_identifier and declared in known
        imo = str(row.get("imo") or row.get("fields", {}).get("imo") or "").strip()
        imo_matches = [v["mmsi"] for v in vessels if imo and str(v.get("imo") or "") == imo]
        has_imo = bool(re.fullmatch(r"\d{7}", imo))
        if not has_identifier and has_imo:
            matches = imo_matches if len(imo_matches) == 1 else []
        if exact and has_imo and declared not in imo_matches:
            exact = False
            matches = []
        if (declared and not has_identifier) or (imo and not has_imo):
            exact = False
            matches = []
        if has_identifier and not exact:
            matches = []  # An explicit different identity must not fall back to a name match.
        result.append(
            {
                **row,
                "matched_mmsi": declared if exact else matches[0] if len(matches) == 1 else None,
                "match_method": "mmsi"
                if exact
                else "imo"
                if has_imo and len(matches) == 1
                else "unique_normalized_name_only"
                if len(matches) == 1
                else None,
                "match_confirmed": exact or (not has_identifier and has_imo and len(matches) == 1),
            }
        )
    return result


def correlate_port_calls(
    snapshot: dict, vessels: list[dict], settings: Settings, now: datetime, crossings: list[dict]
) -> list[dict]:
    """Attach fresh HOPA passage intent without treating port time as bridge time.

    A unique name link is useful supporting evidence but remains unconfirmed.
    Actual movement is still necessary before an opening ETA can be forecast.
    """
    rows = match_port_rows(snapshot, vessels)
    by_id = {v["mmsi"]: v for v in vessels}
    for v in vessels:
        v.pop("port_context", None)
    for row in rows:
        kind = row.get("kind")
        direction = "inbound" if kind == "expected_arrival" else "outbound" if kind == "departed" else None
        row.update(
            canal_direction=direction,
            canal_crossing_required=direction is not None,
            canal_status="awaiting_ais",
            supports_forecast=False,
        )
        fetched = row.get("fetched_at") or snapshot.get("fetched_at")
        try:
            cache_age = (now - datetime.fromisoformat(fetched)).total_seconds()
            event_at = datetime.fromisoformat(row["at"]) if row.get("at") else None
        except (TypeError, ValueError):
            cache_age, event_at = float("inf"), None
        fresh = settings.hopa_enabled and 0 <= cache_age <= settings.hopa_poll_minutes * 120
        v = by_id.get(row.get("matched_mmsi"))
        if not fresh:
            row["canal_status"] = "stale_port_record"
            continue
        if v is None:
            continue
        events = [e for e in crossings if e.get("mmsi") == v["mmsi"]]
        if events:
            last = max(events, key=lambda e: e["at"])
            row["last_ais_crossing"] = {
                k: last[k] for k in ("kind", "at", "earliest_at", "latest_at") if k in last
            }
            v["latest_ais_crossing"] = last
        p = v.get("position")
        if (
            not p
            or not 0
            <= (now - datetime.fromisoformat(p["at"])).total_seconds()
            <= settings.position_fresh_seconds
        ):
            row["canal_status"] = "awaiting_fresh_ais"
            continue
        along, _ = project(p["lat"], p["lon"], settings)
        if kind == "in_port":
            row["canal_status"] = "reported_in_port"
            if along >= 0 or not v.get("departing_berth"):
                continue
            direction = "outbound"
            row.update(canal_direction=direction, canal_crossing_required=True)
        if direction == "inbound" and along <= 0:
            row["canal_status"] = "position_in_harbour"
            continue
        if direction == "outbound" and along >= 0:
            row["canal_status"] = "position_on_lake"
            continue
        if event_at is None and kind == "in_port" and v.get("departing_berth"):
            event_at = now
        if event_at is None:
            row["canal_status"] = "port_time_unknown"
            continue
        delta = (event_at - now).total_seconds()
        horizon = settings.horizon_minutes * 60
        timely = (
            -3600 <= delta <= settings.hopa_intent_horizon_hours * 3600
            if direction == "inbound"
            else -horizon <= delta <= 900
        )
        if kind == "in_port" and v.get("departing_berth"):
            timely = True
        if not timely or direction is None:
            row["canal_status"] = "outside_forecast_horizon"
            continue
        row.update(
            canal_status="inbound_passage_pending" if direction == "inbound" else "outbound_passage_pending",
            supports_forecast=True,
        )
        context = {
            "row_id": row["id"],
            "event_kind": kind,
            "port_time": row["at"],
            "fetched_at": fetched,
            "source_url": row.get("source_url", HOPA_SOURCE),
            "direction": direction,
            "match_method": row["match_method"],
            "match_confirmed": row["match_confirmed"],
            "supports_forecast": True,
            "canal_crossing_required": True,
            "note": "HOPA port call supports canal passage; its timestamp is not a bridge lift time",
            "berth": row.get("fields", {}).get("berth") or row.get("fields", {}).get("pier"),
            "vessel_type": row.get("fields", {}).get("vessel type") or row.get("fields", {}).get("ship type"),
        }
        current = v.get("port_context")
        if current is None or (context["match_confirmed"], context["fetched_at"]) > (
            current["match_confirmed"],
            current["fetched_at"],
        ):
            v["port_context"] = context
    return rows
