"""Conditional road events and commuter exposure under explicit, uncalibrated priors."""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib

from .config import TORONTO, iso
from .routes import quantile

SAMPLES = 41


def pleasure_slot(t):
    local = t.astimezone(TORONTO)
    floor = local.replace(minute=local.minute // 30 * 30, second=0, microsecond=0)
    return floor if floor == local else floor + timedelta(minutes=30)


def sample_three(lo, mid, hi, u):
    if u < 0.5:
        return mid + (u - 0.5) / 0.4 * (mid - lo)
    return mid + (u - 0.5) / 0.4 * (hi - mid)


def release_seconds(v, s, u):
    """Full hull + margin beyond AIS antenna, then lowering and gate release.

    Forecast transit speed uses the near-bridge profile, not offshore SOG.
    These are explicit engineering assumptions, not measured gate timings.
    """
    large = (v.get("length_m") or 0) >= 80 or 70 <= (v.get("ship_type") or 0) <= 89
    band = s.speed_profile[0]
    speed_kn = band.large_kn if large else band.other_kn
    length = v.get("length_m") or (225 if large else 50)
    clearance = (length + s.vessel_clearance_margin_m) / (max(0.5, speed_kn) * 0.514444)
    return clearance + 60 * (s.bridge_release_min * (1 - u) + s.bridge_release_max * u)


def observe_passage(p, crossing, now):
    """Anchor once to the recorded passage; repeated AIS must not slide the end."""
    if p.get("passage_observed_at") == crossing["at"]:
        return
    observed = datetime.fromisoformat(crossing["at"]).timestamp()
    # Preserve bracketing uncertainty when the AIS crossing has it.
    lo = datetime.fromisoformat(crossing.get("earliest_at") or crossing["at"]).timestamp()
    hi = datetime.fromisoformat(crossing.get("latest_at") or crossing["at"]).timestamp()
    for i, row in enumerate(p["scenarios"]):
        u = (i + 0.5) / len(p["scenarios"])
        at = lo + (observed - lo) * u * 2 if u < 0.5 else observed + (hi - observed) * (u - 0.5) * 2
        lead, tail = row[1] - row[0], row[2] - row[1]
        row[:] = [round(at - lead), round(at), round(at + tail)]
    for name, col in [("closure_start", 0), ("crossing", 1), ("reopen", 2)]:
        for q in (10, 50, 90):
            p[f"{name}_p{q}"] = iso(
                datetime.fromtimestamp(quantile([x[col] for x in p["scenarios"]], q / 100), now.tzinfo)
            )
    for alias, field in {
        "opening_estimate": "closure_start_p50",
        "opening_earliest": "closure_start_p10",
        "opening_latest": "closure_start_p90",
        "bridge_eta": "crossing_p50",
        "road_reopens_estimate": "reopen_p50",
        "road_reopens_latest": "reopen_p90",
    }.items():
        p[alias] = p[field]
    p["passage_observed_at"] = crossing["at"]


def candidate(v, s, now):
    el, ap = v["lift_eligibility"], v["approach"]
    recreational = (v.get("ship_type") or 0) in (36, 37) and not el.get("cargo")
    waiting = recreational and ap["state"] == "waiting_near_channel"
    if (ap["state"] != "approaching" and not waiting) or el["category"] == "not_expected":
        return None
    p_cross = ap.get("canal_crossing_probability") or 0
    p_lift = el["requires_lift_probability"]
    probability = p_cross * p_lift
    if probability < 0.15:
        return None
    if waiting:
        lo = mid = hi = now.timestamp()
    else:
        lo, mid, hi = [
            datetime.fromisoformat(ap[k]).timestamp() for k in ("eta_earliest", "bridge_eta", "eta_latest")
        ]
    queue_delay = ap.get("queue_delay_max_minutes", 0) * 60
    scenarios = []
    slots = set()
    for i in range(SAMPLES):
        u = (i + 0.5) / SAMPLES
        arrival = max(now.timestamp(), sample_three(lo, mid, hi, u)) + queue_delay * u
        if recreational:
            slot = pleasure_slot(datetime.fromtimestamp(arrival, now.tzinfo))
            # A waiting vessel can still belong to the just-started slot.
            prior = slot - timedelta(minutes=30)
            if waiting and 0 <= (now - prior).total_seconds() <= 120:
                slot = prior
            slots.add(iso(slot))
            opening = slot.timestamp()
            lead = 60 * (s.recreational_closure_lead_max * (1 - u) + s.recreational_closure_lead_min * u)
            start = opening - lead
            crossing = max(arrival, opening) + 120
            duration = 60 * (s.recreational_duration_min * (1 - u) + s.recreational_duration_max * u)
        else:
            crossing = arrival
            lead = 60 * (s.commercial_closure_lead_max * (1 - u) + s.commercial_closure_lead_min * u)
            start = crossing - lead
            duration = lead + release_seconds(v, s, u)
        reopen = max(start + duration, crossing + 120)
        scenarios.append([round(start), round(crossing), round(reopen)])
    times = {}
    for name, column in [("closure_start", 0), ("crossing", 1), ("reopen", 2)]:
        for q in (10, 50, 90):
            times[f"{name}_p{q}"] = iso(
                datetime.fromtimestamp(quantile([x[column] for x in scenarios], q / 100), now.tzinfo)
            )
    return {
        "mmsi": v["mmsi"],
        "name": v.get("name", v["mmsi"]),
        "direction": ap["direction"],
        "kind": "recreational" if recreational else "commercial",
        "cargo": el.get("cargo", False),
        **times,
        "opening_estimate": times["closure_start_p50"],
        "opening_earliest": times["closure_start_p10"],
        "opening_latest": times["closure_start_p90"],
        "bridge_eta": times["crossing_p50"],
        "road_reopens_estimate": times["reopen_p50"],
        "road_reopens_latest": times["reopen_p90"],
        "requires_lift_probability": p_lift,
        "canal_crossing_probability": p_cross,
        "arrives_in_window_probability": 0.8,
        "event_probability": round(probability, 3),
        "probabilities_calibrated": False,
        "probability_basis": "engineering_priors",
        "interval_meaning": "Nominal p10–p90 from assumed timing distribution; empirical coverage unknown",
        "confidence": "high"
        if probability >= 0.85 and ap.get("timing_stage") == "near_canal"
        else "medium"
        if probability >= 0.6
        else "low",
        "timing_stage": "waiting_for_slot" if waiting else ap.get("timing_stage", "preliminary"),
        "provisional": True,
        "eligibility": el["category"],
        "lift_assumed": el.get("assumed", False),
        "headline_eligible": probability >= 0.2,
        "conditional": True,
        "basis": "Demand-dependent hour/half-hour pleasure-craft slot"
        if recreational
        else "Passage plus hull clearance and configurable lowering/gate-release allowance",
        "evidence_at": v["position"]["at"],
        "port_context": v.get("port_context"),
        "route_id": ap.get("route_id"),
        "route_source": ap.get("route_source"),
        "scenarios": scenarios,
        "pleasure_slots": sorted(slots),
        "model_version": "1.3.0",
        "timing_revision": 2,
        "reasons": el["reasons"]
        + [ap["reason"]]
        + (["Vessel ahead may cause queuing or following delay"] if queue_delay else []),
    }


def aggregate(predictions, settings, now):
    groups = []
    for p in sorted(predictions, key=lambda x: x["closure_start_p50"]):
        if not p.get("headline_eligible") or p["status"] in (
            "uncertain",
            "cancelled",
            "expired",
            "season_paused",
        ):
            continue
        if datetime.fromisoformat(p["reopen_p90"]) < now:
            continue
        start = datetime.fromisoformat(p["closure_start_p50"]).timestamp()
        if (
            groups
            # A long closure prior must not chain separate passages together.
            and abs(
                datetime.fromisoformat(p["crossing_p50"]).timestamp()
                - datetime.fromisoformat(groups[-1][0]["crossing_p50"]).timestamp()
            )
            <= settings.event_merge_gap_minutes * 60
            and start
            <= max(datetime.fromisoformat(x["reopen_p50"]).timestamp() for x in groups[-1])
            + settings.event_merge_gap_minutes * 60
        ):
            groups[-1].append(p)
        else:
            groups.append([p])
    events = []
    for members in groups:
        samples = [
            [
                min(p["scenarios"][i][0] for p in members),
                min(p["scenarios"][i][1] for p in members),
                max(p["scenarios"][i][2] for p in members),
            ]
            for i in range(SAMPLES)
        ]
        times = {}
        for name, col in [("closure_start", 0), ("crossing", 1), ("reopen", 2)]:
            for q in (10, 50, 90):
                times[f"{name}_p{q}"] = iso(
                    datetime.fromtimestamp(quantile([r[col] for r in samples], q / 100), now.tzinfo)
                )
        start, end = [datetime.fromisoformat(times[k]) for k in ("closure_start_p50", "reopen_p90")]
        probability = max(p["event_probability"] for p in members)
        state = (
            "EXPECTED_ACTIVE"
            if start <= now <= end
            else "IMMINENT"
            if (start - now).total_seconds() <= 900 and probability >= 0.6
            else "LIKELY"
            if probability >= 0.7
            else "WATCH"
        )
        identifier = hashlib.sha256("|".join(sorted(p["id"] for p in members)).encode()).hexdigest()[:16]
        events.append(
            {
                "id": "event-" + identifier,
                **times,
                "state": state,
                "kind": "commercial" if any(p["kind"] == "commercial" for p in members) else "recreational",
                "name": members[0]["name"]
                if len(members) == 1
                else f"{len(members)} vessels · one possible closure",
                "mmsi": members[0]["mmsi"],
                "mmsis": [p["mmsi"] for p in members],
                "prediction_ids": [p["id"] for p in members],
                "member_count": len(members),
                "members": [
                    {
                        "mmsi": p["mmsi"],
                        "name": p["name"],
                        "direction": p["direction"],
                        "kind": p["kind"],
                        "crossing_p50": p["crossing_p50"],
                        "requires_lift_probability": p["requires_lift_probability"],
                        "canal_crossing_probability": p["canal_crossing_probability"],
                    }
                    for p in members
                ],
                "event_probability": probability,
                "probability_lower_bound": probability,
                "probability_upper_bound": min(1, sum(p["event_probability"] for p in members)),
                "probabilities_calibrated": False,
                "interval_meaning": members[0]["interval_meaning"],
                "confidence": max(
                    (p["confidence"] for p in members), key=lambda c: {"low": 0, "medium": 1, "high": 2}[c]
                ),
                "confirmed": False,
                "evidence_at": max(p["evidence_at"] for p in members),
                "opening_estimate": times["closure_start_p50"],
                "opening_earliest": times["closure_start_p10"],
                "opening_latest": times["closure_start_p90"],
                "road_reopens_estimate": times["reopen_p50"],
                "road_reopens_latest": times["reopen_p90"],
                "bridge_eta": times["crossing_p50"],
                "reasons": [
                    "Related vessel passage windows are combined; continuous bridge opening is unconfirmed"
                ]
                if len(members) > 1
                else members[0]["reasons"],
                "meaning": "One predicted road-closure event; no observed gate state",
            }
        )
    return events


def arrival_risk(bridge, offset, now, quality="receiving_ais", uncertainty=None, crossing=None):
    config = bridge.get("commuter_settings", {})
    uncertainty = config.get("arrival_uncertainty_minutes", 2) if uncertainty is None else uncertainty
    crossing = config.get("road_crossing_minutes", 1) if crossing is None else crossing
    at = now.timestamp() + max(0, min(180, offset)) * 60
    lo, last_arrival = max(now.timestamp(), at - uncertainty * 60), at + uncertainty * 60
    hi = last_arrival + crossing * 60
    arrivals = [lo + (last_arrival - lo) * (i + 0.5) / 9 for i in range(9)]
    result = {
        "arrival_at": iso(datetime.fromtimestamp(at, now.tzinfo)),
        "arrival_window_start": iso(datetime.fromtimestamp(lo, now.tzinfo)),
        "arrival_window_end": iso(datetime.fromtimestamp(hi, now.tzinfo)),
        "probability": None,
        "probability_lower_bound": None,
        "probability_upper_bound": None,
        "probabilities_calibrated": False,
        "untracked_vessel_risk": "unknown",
        "state": "unknown",
        "basis": "Tracked-vessel engineering estimates with uniform arrival uncertainty; not a measured or calibrated chance",
    }
    if quality != "receiving_ais":
        return result
    weights, expected, waits = [], [], []
    queue = config.get("road_queue_clearance_minutes", 4) * 60
    for p in bridge.get("candidates", []):
        if p.get("status") not in ("forecast", "possible_in_progress"):
            continue
        if (now - datetime.fromisoformat(p["evidence_at"])).total_seconds() > config.get(
            "position_fresh_seconds", 180
        ):
            continue
        hit, delays = 0, []
        for start, _, end in p.get("scenarios", []):
            for arrival in arrivals:
                overlap = start <= arrival + crossing * 60 and end + queue >= arrival
                hit += int(overlap)
                delays.append(max(0, end + queue - arrival) / 60 if overlap else 0)
        if not delays:
            continue
        likelihood = p.get("event_probability", 0)
        weights.append(likelihood * hit / len(delays))
        expected.append(likelihood * sum(delays) / len(delays))
        waits.extend(x for x in delays if x > 0)
    lower, upper = max(weights, default=0), min(1, sum(weights))
    if lower == 0 and offset > config.get("no_candidate_reliable_horizon_minutes", 45):
        return result
    result["state"] = "likely" if lower >= 0.65 else "possible" if upper >= 0.15 else "low"
    result["tracked_vessel_probability"] = round(lower, 3)
    # With no candidate at all, the probability of an interruption is unknown, not zero.
    if weights:
        result.update(
            probability=round(lower, 3),
            probability_lower_bound=round(lower, 3),
            probability_upper_bound=round(upper, 3),
        )
    result.update(
        expected_delay_lower_minutes=round(max(expected, default=0), 1),
        expected_delay_upper_minutes=round(sum(expected), 1),
        conditional_delay_p10_minutes=round(quantile(waits, 0.1), 1) if waits else None,
        conditional_delay_p90_minutes=round(quantile(waits, 0.9), 1) if waits else None,
    )
    return result
