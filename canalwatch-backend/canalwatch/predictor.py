from __future__ import annotations

from datetime import datetime

from .config import Profile, Settings, TORONTO, iso
from .routes import RouteModel, route_approach
from .events import candidate, pleasure_slot as pleasure_slot, aggregate, arrival_risk, observe_passage


# AIS types that manoeuvre around the harbour and canal all day: fishing, towing, dredging,
# diving, pilot, search and rescue, tug, port tender, anti-pollution, law enforcement and
# local vessels. Away from the canal they need strong evidence before a lift is forecast.
HARBOUR_WORKBOAT_TYPES = (30, 31, 32, 33, 34, 50, 51, 52, 53, 54, 55, 59)


def age_seconds(at: str, now: datetime) -> float:
    return max(0, (now - datetime.fromisoformat(at)).total_seconds())


def lift_eligibility(vessel: dict, s: Settings, now: datetime) -> dict:
    kind = int(vessel.get("ship_type") or 0)
    length = float(vessel.get("length_m") or 0)
    commercial = 60 <= kind <= 89 or 40 <= kind <= 49 or kind in (30, 31, 32, 33, 34, 50, 52, 53, 54, 59)
    port_type = str((vessel.get("port_context") or {}).get("vessel_type") or "").lower()
    cargo = 70 <= kind <= 89 or any(word in port_type for word in ("cargo", "tanker", "bulk", "freighter"))
    if cargo:
        return {
            "category": "required",
            "confidence": "assumed",
            "assumed": True,
            "commercial": True,
            "cargo": True,
            "requires_lift_probability": 0.995,
            "source": "cargo_assumption",
            "air_draft_m": None,
            "reasons": [
                "Cargo/tanker vessel: lift required by assumption regardless of length",
                "AIS underwater draught is not vessel height; no bridge opening is confirmed",
            ],
        }
    reasons = []
    profile = vessel.get("profile")
    usable = False
    if profile:
        try:
            p = Profile.model_validate(profile)
            usable = p.verified_on <= now.astimezone(TORONTO).date() <= p.valid_until
        except ValueError:
            usable = False
        if not usable:
            reasons.append(
                "Height/lift profile expired, future-dated, or invalid; reverting to AIS heuristics"
            )
        else:
            if p.requires_lift is True:
                return {
                    "category": "required",
                    "confidence": "high",
                    "requires_lift_probability": 0.99,
                    "reasons": ["Verified vessel-specific lift requirement"],
                    "source": p.source,
                }
            if p.air_draft_m is not None:
                effective = min(
                    s.conservative_clearance_m, s.lowered_clearance_m - s.clearance_safety_margin_m
                )
                if p.air_draft_m < effective and p.requires_lift is not True:
                    return {
                        "category": "not_expected",
                        "confidence": "high",
                        "requires_lift_probability": 0.01,
                        "reasons": [
                            f"Verified air draft {p.air_draft_m:g} m is below conservative clearance {effective:g} m"
                        ],
                        "source": p.source,
                        "air_draft_m": p.air_draft_m,
                    }
                return {
                    "category": "required",
                    "confidence": "high",
                    "requires_lift_probability": 0.99,
                    "reasons": ["Verified height reaches or exceeds conservative clearance"],
                    "source": p.source,
                    "air_draft_m": p.air_draft_m,
                }
            if p.requires_lift is False:
                return {
                    "category": "not_expected",
                    "confidence": "high",
                    "requires_lift_probability": 0.01,
                    "reasons": ["Verified vessel-specific no-lift record"],
                    "source": p.source,
                }
    if commercial:
        return {
            "category": "likely",
            "confidence": "assumed",
            "assumed": True,
            "commercial": True,
            "cargo": False,
            "requires_lift_probability": 0.85,
            "source": "commercial_assumption",
            "air_draft_m": None,
            "reasons": ["Commercial/work vessel: lift likely; canal commitment is assessed separately"],
        }
    # Type and dimensions are supporting evidence, not measured vertical clearance.
    if length >= 50:
        category, confidence = "likely", "medium"
        reasons.append("Large vessel; height not measured by standard AIS")
    elif kind == 36:
        category, confidence = "likely", "assumed"
        reasons.append("Sailing vessel may have a mast above clearance, regardless of hull size")
    elif kind == 37 and 0 < length <= 12:
        category, confidence = "low_likelihood", "low"
        reasons.append(
            "Small pleasure craft may fit, but AIS does not report air draft or mast configuration"
        )
    elif kind in (31, 32, 52):
        category, confidence = "possible", "low"
        reasons.append("Tug/tow height and attached cargo are unknown")
    else:
        category, confidence = "possible", "low"
        reasons.append("Insufficient verified height information")
    return {
        "category": category,
        "confidence": confidence,
        "reasons": reasons,
        "source": "ais_type_and_dimensions",
        "requires_lift_probability": 0.9
        if kind == 36
        else 0.15
        if category == "low_likelihood"
        else 0.7
        if category == "likely"
        else 0.4,
        "air_draft_m": None,
    }


def approach(vessel, settings, now):
    return route_approach(vessel, settings, now)


class Predictor:
    def __init__(self, restored=None, route_model=None):
        # Old timing assumptions are re-evaluated from fresh AIS after upgrading.
        self.episodes = {
            p["id"]: p
            for p in restored or []
            if p.get("model_version") == "1.3.0"
            and p.get("timing_revision") == 2
            and p.get("status") in ("forecast", "possible_in_progress", "uncertain")
        }
        self.route_model = route_model or RouteModel()
        # The 0–180 min commuter curve is for the dashboard; replays don't score it.
        self.risk_curve = True

    def update(self, vessels, s, now, active=True):
        by_id = {v["mmsi"]: v for v in vessels}
        for v in vessels:
            v["lift_eligibility"] = lift_eligibility(v, s, now)
            v["approach"] = route_approach(v, s, now, self.route_model)
        waiting = [
            v
            for v in vessels
            if v["approach"]["state"] == "waiting_near_channel"
            and v["lift_eligibility"]["category"] in ("likely", "required")
        ]
        touched = set()
        for v in vessels if active else []:
            ap = v["approach"]
            if ap["state"] == "approaching" and any(
                w["mmsi"] != v["mmsi"]
                and w["approach"]["direction"] == ap["direction"]
                and abs(w["approach"]["along_channel_m"]) < abs(ap["along_channel_m"]) < 5000
                for w in waiting
            ):
                ap["queue_delay_max_minutes"] = s.queue_delay_max_minutes
            # Workboats manoeuvring in the harbour require stronger intent evidence.
            if (v.get("ship_type") or 0) in HARBOUR_WORKBOAT_TYPES and not v.get("port_context"):
                if (
                    abs(ap.get("along_channel_m", 0)) > 1800
                    and (ap.get("canal_crossing_probability") or 0) < 0.8
                ):
                    continue
            c = candidate(v, s, now)
            if not c:
                continue
            slots = set(c.get("pleasure_slots") or [])
            matches = [
                (len(slots & set(p.get("pleasure_slots") or [])), p["created_at"], p)
                for p in self.episodes.values()
                if p["mmsi"] == v["mmsi"]
                and p["direction"] == c["direction"]
                and p["status"] in ("forecast", "possible_in_progress", "uncertain")
                # A pleasure-craft forecast keeps its identity while its slot range narrows
                # or shifts; only a completely different set of slots is another opening.
                and (p["kind"] != "recreational" or slots & set(p.get("pleasure_slots") or []))
            ]
            old = max(matches, key=lambda m: m[:2])[2] if matches else None
            ident = old["id"] if old else f"{v['mmsi']}-{int(now.timestamp())}-{c['direction']}-{c['kind']}"
            began = datetime.fromisoformat(c["closure_start_p50"]) <= now
            self.episodes[ident] = {
                **c,
                "id": ident,
                "created_at": old["created_at"] if old else iso(now),
                "updated_at": iso(now),
                "possible_started_at": iso(now) if began else None,
                "status": "possible_in_progress" if began else "forecast",
            }
            touched.add(ident)
        for ident, p in self.episodes.items():
            if ident in touched or p["status"] in ("expired", "cancelled", "season_paused"):
                continue
            v = by_id.get(p["mmsi"])
            if (
                v
                and v.get("latest_ais_crossing")
                and v["latest_ais_crossing"]["at"] >= p["created_at"]
                and v["latest_ais_crossing"]["kind"]
                == ("arrival" if p["direction"] == "inbound" else "departure")
            ):
                observe_passage(p, v["latest_ais_crossing"], now)
            if not active:
                p["status"] = "season_paused"
            elif now > datetime.fromisoformat(p["reopen_p90"]):
                p["status"] = "expired"
            elif v and v["lift_eligibility"]["category"] == "not_expected":
                p["status"] = "cancelled"
            elif (
                v
                and v.get("latest_ais_crossing")
                and v["latest_ais_crossing"]["at"] >= p["created_at"]
                and v["latest_ais_crossing"]["kind"]
                == ("arrival" if p["direction"] == "inbound" else "departure")
            ):
                p["status"] = "possible_in_progress"
                p["passage_observed_at"] = v["latest_ais_crossing"]["at"]
                p["evidence_at"] = v["position"]["at"]
                p["reasons"] = ["AIS canal passage was observed; road reopening is still predicted"]
            elif p.get("possible_started_at"):
                p["status"] = "uncertain"
            elif v and v["approach"]["state"] in (
                "moving_away",
                "turning_away",
                "stationary",
                "not_approaching",
                "unreliable_track",
            ):
                p["status"] = "cancelled"
            else:
                p["status"] = "uncertain"
            p["updated_at"] = iso(now)
        live = [
            p
            for p in self.episodes.values()
            if p["status"] in ("forecast", "possible_in_progress", "uncertain")
        ]
        events = aggregate(live, s, now)
        current = sorted(
            [e for e in events if e["state"] == "EXPECTED_ACTIVE"],
            key=lambda e: e["crossing_p50"],
            reverse=True,
        )
        upcoming = [e for e in events if e["state"] != "EXPECTED_ACTIVE"]
        # Legacy per-vessel fields remain available; the dashboard uses merged bridge_events.
        likely = sorted(
            [p for p in live if p["headline_eligible"] and p["status"] != "uncertain"],
            key=lambda p: p["opening_estimate"],
        )
        previous = sorted(live, key=lambda p: p["evidence_at"], reverse=True)
        waiter = waiting[0] if waiting and active else None
        result = {
            "bridge_events": events,
            "next_event": upcoming[0] if upcoming else None,
            "current_event": current[0] if current else None,
            "state": current[0]["state"]
            if current
            else upcoming[0]["state"]
            if upcoming
            else "WATCH"
            if waiter or live
            else "CLEAR",
            "next_lift": next((p for p in likely if p["status"] == "forecast"), None),
            "current_lift": next((p for p in likely if p["status"] == "possible_in_progress"), None),
            "waiting_lift": {
                "mmsi": waiter["mmsi"],
                "name": waiter.get("name", waiter["mmsi"]),
                "direction": waiter["approach"]["direction"],
                "evidence_at": waiter["position"]["at"],
                "confidence": "low",
                "timing_stage": "waiting",
                "conditional": True,
                "reasons": ["Vessel waiting; opening request and timing unknown"],
            }
            if waiter
            else None,
            "last_lift_estimate": previous[0] if previous else None,
            "candidates": live,
            "closure_windows": events,
            "forecast_horizon_minutes": s.horizon_minutes,
            "commercial_lead_minutes": (s.commercial_closure_lead_min + s.commercial_closure_lead_max) / 2,
            "confirmed_bridge_state": "unknown",
            "probabilities_calibrated": False,
            "model_version": "1.3.0",
            "estimate_type": "route_and_speed_model_with_uncalibrated_priors",
            "coverage_note": "No bridge sensor. CLEAR means no credible tracked candidate; untracked openings remain possible.",
            "commuter_settings": {
                k: getattr(s, k)
                for k in (
                    "position_fresh_seconds",
                    "arrival_uncertainty_minutes",
                    "road_crossing_minutes",
                    "road_queue_clearance_minutes",
                    "no_candidate_reliable_horizon_minutes",
                )
            },
        }
        result["arrival_risk_curve"] = (
            [{"offset_minutes": m, **arrival_risk(result, m, now)} for m in range(0, 181, 5)]
            if active and self.risk_curve
            else []
        )
        recent = list(self.episodes.values())
        result["history_updates"] = recent
        self.episodes = {p["id"]: p for p in recent if age_seconds(p["updated_at"], now) < 86400}
        return result
