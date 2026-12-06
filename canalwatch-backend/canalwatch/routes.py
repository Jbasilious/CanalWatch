"""Forecast corridors and passage-trained speeds; never nautical navigation routes."""

from __future__ import annotations

import math
from statistics import median
from datetime import datetime, timedelta

from .config import Settings, iso
from .geometry import KNOT, project, unproject


def quantile(values, q):
    values = sorted(values)
    if not values:
        return 0.0
    x = (len(values) - 1) * q
    lo = int(x)
    return values[lo] + (values[min(lo + 1, len(values) - 1)] - values[lo]) * (x - lo)


def lengths(points):
    remaining = [0.0] * len(points)
    for i in range(len(points) - 2, -1, -1):
        remaining[i] = remaining[i + 1] + math.dist(points[i], points[i + 1])
    return remaining


def at_distance(points, distance):
    remaining = lengths(points)
    for i in range(len(points) - 1):
        if remaining[i] >= distance >= remaining[i + 1]:
            f = (remaining[i] - distance) / max(1, remaining[i] - remaining[i + 1])
            return [points[i][j] + f * (points[i + 1][j] - points[i][j]) for j in (0, 1)]
    return points[0] if distance > remaining[0] else points[-1]


def route_projection(point, points):
    remaining = lengths(points)
    best = None
    for i, (a, b) in enumerate(zip(points, points[1:])):
        vector = (b[0] - a[0], b[1] - a[1])
        length = math.hypot(*vector)
        if length < 1:
            continue
        f = max(0, min(1, sum((point[j] - a[j]) * vector[j] for j in (0, 1)) / length**2))
        intercept = [a[j] + f * vector[j] for j in (0, 1)]
        cross = math.dist(point, intercept)
        result = {
            "cross_track_m": cross,
            "remaining_route_m": (1 - f) * length + remaining[i + 1],
            "intercept": intercept,
            "tangent": [x / length for x in vector],
            "segment": i,
            "along_route_m": remaining[0] - ((1 - f) * length + remaining[i + 1]),
        }
        if best is None or cross < best["cross_track_m"]:
            best = result
    return best


def seed_routes():
    # Broad geometric priors until real completed transits supply route shapes.
    # Only the canal axis is shared; outer branches are explicitly unverified.
    routes = []
    for direction, sign in [("inbound", 1), ("outbound", -1)]:
        for branch, offset in [("centre", 0), ("north", -1), ("south", 1)]:
            points = [
                [sign * a, offset * c]
                for a, c in [
                    (35000, 9000),
                    (12000, 4500),
                    (6500, 3000),
                    (3500, 1900),
                    (2000, 650),
                    (1200, 0),
                    (0, 0),
                ]
            ]
            routes.append(
                {
                    "id": f"seed-{direction}-{branch}",
                    "direction": direction,
                    "points": points,
                    "source": "unverified_geometric_prior",
                    "passages": 0,
                    "speed_samples": {},
                    "berth": None,
                }
            )
    return routes


class RouteModel:
    def __init__(self, learned=None):
        self.learned = learned or []

    def routes(self):
        return self.learned + seed_routes()

    def train(self, passages, settings: Settings):
        """Group completed transits by direction and observed outer route/berth.

        Median positions are taken at equal remaining path distances. No bridge
        closure labels are used, and no predicted passage is a training label.
        """
        groups = []
        for trip in sorted(passages, key=lambda x: x["at"]):
            if not trip.get("commercial"):
                continue
            points = trip["points"]
            if len(points) < 8:
                continue
            xy = [project(p["lat"], p["lon"], settings) for p in points]
            xy.append((0, 0))
            total = lengths(xy)[0]
            if total < 800:
                continue
            signature = at_distance(xy, min(3000, total))
            group = next(
                (
                    g
                    for g in groups
                    if g["direction"] == trip["direction"]
                    and math.dist(g["signature"], signature) < 700
                    and (not trip.get("berth") or not g["berth"] or trip["berth"] == g["berth"])
                ),
                None,
            )
            if group is None:
                group = {
                    "direction": trip["direction"],
                    "signature": signature,
                    "berth": trip.get("berth"),
                    "trips": [],
                }
                groups.append(group)
            group["trips"].append((trip, xy, total))
        learned = []
        for group in groups:
            trips = group["trips"][-200:]
            if len(trips) < settings.route_min_passages:
                continue
            extent = min(30000, quantile([t[2] for t in trips], 0.25))
            distances = list(range(0, int(extent), settings.route_segment_m))
            points = []
            for distance in reversed(distances):
                samples = [at_distance(xy, distance) for _, xy, total in trips if total >= distance]
                points.append([median(p[j] for p in samples) for j in (0, 1)])
            points[-1] = [0, 0]
            speeds = {}
            for trip, xy, _ in trips:
                remaining = lengths(xy)
                for i, (a, b) in enumerate(zip(trip["points"], trip["points"][1:])):
                    seconds = (
                        datetime.fromisoformat(b["at"]) - datetime.fromisoformat(a["at"])
                    ).total_seconds()
                    if not 5 <= seconds <= 300:
                        continue
                    speed = math.dist(xy[i], xy[i + 1]) / seconds / KNOT
                    if 0.8 <= speed <= 25:
                        size = (
                            "large"
                            if (trip.get("length_m") or 0) >= 80 or 70 <= (trip.get("ship_type") or 0) <= 89
                            else "other"
                        )
                        band = str(int(remaining[i] // 1000)) + ":" + size
                        speeds.setdefault(band, []).append(speed)
            learned.append(
                {
                    "id": f"learned-{group['direction']}-{len(learned) + 1}",
                    "direction": group["direction"],
                    "berth": group["berth"],
                    "source": "completed_ais_transits",
                    "passages": len(trips),
                    "points": points,
                    "speed_samples": {k: v[-500:] for k, v in speeds.items()},
                    "trained_through": max(t[0]["at"] for t in trips),
                }
            )
        self.learned = learned

    def match(self, position, direction, settings, velocity=None, berth=None):
        point = project(position["lat"], position["lon"], settings)
        choices = []
        for route in self.routes():
            if route["direction"] != direction:
                continue
            match = route_projection(point, route["points"])
            if match is None:
                continue
            alignment = sum(a * b for a, b in zip(match["tangent"], velocity)) if velocity else 0
            score = match["cross_track_m"] + (max(0, -alignment) * 300)
            if route["source"] == "completed_ais_transits":
                score -= 180
            if berth and route.get("berth") == berth:
                score -= 150
            choices.append((score, route, match))
        _, route, match = min(choices, key=lambda x: x[0])
        return route, match

    def annotate(self, vessel, settings):
        p = vessel["position"]
        along, cross = project(p["lat"], p["lon"], settings)
        route, match = self.match(p, "inbound" if along > 0 else "outbound", settings)
        return {
            "route_id": route["id"],
            "route_source": route["source"],
            "direction": route["direction"],
            "along_route_m": round(match["along_route_m"]),
            "distance_from_route_m": round(match["cross_track_m"]),
            "remaining_route_m": round(match["remaining_route_m"]),
            "canal_along_m": round(along),
            "canal_cross_m": round(cross),
            "hopa_link": vessel.get("port_context"),
        }

    def eta(self, route, match, observed_speed_kn, vessel, settings):
        distance = match["remaining_route_m"]
        weight = 0.8 if distance < 1500 else 0.5 if distance < 5000 else 0.2
        large = (vessel.get("length_m") or 0) >= 80 or 70 <= (vessel.get("ship_type") or 0) <= 89
        total = match["cross_track_m"] / max(0.8 * KNOT, observed_speed_kn * KNOT)
        learned_bands = 0
        segments = 0
        remaining = distance
        while remaining > 0:
            segment = min(settings.route_segment_m, remaining)
            middle = remaining - segment / 2
            profile = next(b for b in reversed(settings.speed_profile) if middle >= b.remaining_m)
            seed = profile.large_kn if large else profile.other_kn
            band = str(int(middle // 1000)) + (":large" if large else ":other")
            samples = route.get("speed_samples", {}).get(band, [])
            learned = len(samples) >= settings.speed_min_samples
            expected = median(samples) if learned else seed
            live = observed_speed_kn if distance - middle < 500 else min(observed_speed_kn, expected * 1.6)
            speed = max(0.8, weight * live + (1 - weight) * expected)
            total += segment / (speed * KNOT)
            segments += 1
            learned_bands += int(learned)
            remaining -= segment
        return total, {
            "method": "segmented_route_speed_profile",
            "segment_m": settings.route_segment_m,
            "observed_speed_weight": weight,
            "learned_speed_segments": learned_bands,
            "segments": segments,
            "speed_prior": "learned_and_configured" if learned_bands else "configured_initial_assumption",
        }

    def features(self, settings):
        return [
            {
                "type": "Feature",
                "id": r["id"],
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [lon, lat] for lat, lon in [unproject(*p, settings) for p in r["points"]]
                    ],
                },
                "properties": {
                    "kind": "prediction_route",
                    "route_id": r["id"],
                    "direction": r["direction"],
                    "source": r["source"],
                    "passages": r["passages"],
                    "berth": r.get("berth"),
                    "approximate": True,
                },
            }
            for r in self.routes()
        ]


def route_approach(v, settings, now, model=None):
    model = model or RouteModel()
    p = v.get("position")
    if not p:
        return {"state": "no_position", "reason": "No AIS position", "canal_crossing_probability": None}
    age = (now - datetime.fromisoformat(p["at"])).total_seconds()
    along, cross = project(p["lat"], p["lon"], settings)
    direction = "inbound" if along > 0 else "outbound"
    out = {
        "state": "not_approaching",
        "age_seconds": round(max(0, age)),
        "direction": direction,
        "along_channel_m": round(along),
        "cross_channel_m": round(cross),
        "canal_crossing_probability": 0.05,
        "probabilities_calibrated": False,
    }
    if not 0 <= age <= settings.position_fresh_seconds:
        return {**out, "state": "stale", "reason": "Fresh AIS required", "canal_crossing_probability": None}
    if abs(along) > 35000 or abs(cross) > 12000:
        return {**out, "reason": "Outside forecast coverage"}
    track = [
        x
        for x in v.get("track", [])
        if 10 <= (datetime.fromisoformat(p["at"]) - datetime.fromisoformat(x["at"])).total_seconds() <= 240
    ]
    reported = None
    if p.get("sog_kn") is not None and p.get("cog_deg") is not None:
        angle = math.radians(p["cog_deg"] - settings.canal_bearing_deg)
        reported = (math.cos(angle) * p["sog_kn"] * KNOT, math.sin(angle) * p["sog_kn"] * KNOT)
    if track:
        velocities = []
        for old in track:
            xy = project(old["lat"], old["lon"], settings)
            dt = (datetime.fromisoformat(p["at"]) - datetime.fromisoformat(old["at"])).total_seconds()
            velocities.append(((along - xy[0]) / dt, (cross - xy[1]) / dt))
        velocity = (median(x[0] for x in velocities), median(x[1] for x in velocities))
    elif reported is not None:
        velocity = reported
    else:
        return {**out, "state": "warming_up", "reason": "Need course and speed or a second position"}
    speed = math.hypot(*velocity)
    holding = abs(along) < 800 and abs(cross) < 180 and p.get("nav_status") not in (5, 6)
    if (
        speed < 0.4
        or (p.get("sog_kn") is not None and p["sog_kn"] < 0.8)
        or (not track and p.get("nav_status") in (1, 5, 6))
    ):
        return {
            **out,
            "state": "waiting_near_channel" if holding else "stationary",
            "canal_crossing_probability": 0.75 if holding else 0.1,
            "reason": "Vessel in the canal holding area; opening request is unknown"
            if holding
            else "Stationary or moored vessel",
        }
    if speed > 25:
        return {**out, "state": "unreliable_track", "reason": "Implausible approach speed"}
    port = v.get("port_context") or {}
    support = port.get("supports_forecast") and port.get("direction") == direction
    route, match = model.match(p, direction, settings, velocity, port.get("berth"))
    progress = sum(x * y for x, y in zip(velocity, match["tangent"]))
    to_intercept = [match["intercept"][0] - along, match["intercept"][1] - cross]
    convergence = sum(x * y for x, y in zip(velocity, to_intercept)) / max(1, match["cross_track_m"])
    old_matches = [route_projection(project(x["lat"], x["lon"], settings), route["points"]) for x in track]
    approaching_route = convergence > 0.25 or any(
        m["cross_track_m"] > match["cross_track_m"] + 20 for m in old_matches
    )
    # HOPA can support lateral convergence, but never movement away from both route and entrance.
    if progress < 0.25 and not (support and approaching_route):
        return {**out, "state": "moving_away", "reason": "No progress along or toward the canal route"}
    if reported and p["sog_kn"] >= 1:
        recent_progress = sum(x * y for x, y in zip(reported, match["tangent"]))
        recent_convergence = sum(x * y for x, y in zip(reported, to_intercept))
        if recent_progress < -0.1 and recent_convergence <= 0:
            return {**out, "state": "turning_away", "reason": "Latest course contradicts canal approach"}
    entry = 1200 if along > 0 else -1200
    da = entry - along if abs(along) > 1400 else -along
    dc = -cross
    t = max(0, (da * velocity[0] + dc * velocity[1]) / max(0.01, speed**2))
    miss = math.hypot(da - t * velocity[0], dc - t * velocity[1])
    corridor = 250 if abs(along) < 1500 else min(1400, 250 + abs(along) * 0.1)
    if match["cross_track_m"] > corridor and not (support and approaching_route) and not (miss < 250):
        return {**out, "reason": "Outside the probable route corridor"}
    # Without intent support, reject tracks whose continuation misses the narrow entrance.
    if not support and route["source"] != "completed_ais_transits":
        entry = 1200 if along > 0 else -1200
        da = entry - along if abs(along) > 1400 else -along
        dc = -cross
        t = max(0, (da * velocity[0] + dc * velocity[1]) / max(0.01, speed**2))
        miss = math.hypot(da - t * velocity[0], dc - t * velocity[1])
        if miss > min(1200, 180 + abs(along) * 0.08):
            return {
                **out,
                "reason": "Course lacks evidence of canal commitment",
                "projected_miss_m": round(miss),
            }
    probability = 0.2 + (0.25 if progress > speed * 0.6 else 0.05) + (0.15 if track else 0.05)
    if match["cross_track_m"] < 200:
        probability += 0.1
    if support:
        probability += 0.25 if port.get("match_confirmed") else 0.18
    destination = str(v.get("destination") or "").upper()
    if direction == "inbound" and ("HAMILTON" in destination or "CAHAM" in destination):
        probability += 0.15
    if v.get("departing_berth") and direction == "outbound":
        probability += 0.1 if support else 0.03
    if abs(along) < 1500 and abs(cross) < 150 and progress > 0.25:
        probability = max(probability, 0.96 if track else 0.85)
    probability = round(min(0.99, probability), 3)
    travel, speed_basis = model.eta(route, match, speed / KNOT, v, settings)
    remaining = max(0, travel - age)
    if remaining > settings.horizon_minutes * 60:
        return {
            **out,
            "reason": "Route ETA outside forecast horizon",
            "canal_crossing_probability": probability,
        }
    provisional = not track or route["source"] != "completed_ais_transits" or match["cross_track_m"] > 350
    relative = 0.5 if not track else 0.4 if provisional else 0.25
    if match["cross_track_m"] > corridor:
        relative = 0.65
    uncertainty = max(60 if not provisional else 180, remaining * relative) + age
    return {
        **out,
        "state": "approaching",
        "canal_crossing_probability": probability,
        "bridge_eta": iso(now + timedelta(seconds=remaining)),
        "eta_earliest": iso(now + timedelta(seconds=max(0, remaining - uncertainty))),
        "eta_latest": iso(now + timedelta(seconds=remaining + uncertainty)),
        "eta_uncertainty_seconds": round(uncertainty),
        "confidence": "high" if not provisional and probability >= 0.95 else "medium" if track else "low",
        "timing_stage": "near_canal"
        if abs(along) < 1500
        else "port_supported"
        if support and match["cross_track_m"] > 350
        else "preliminary"
        if provisional
        else "tracking",
        "provisional": provisional,
        "position_count": len(track) + 1,
        "speed_toward_bridge_kn": round(max(0, progress) / KNOT, 1),
        "route_id": route["id"],
        "route_source": route["source"],
        "route_passages": route["passages"],
        "route_distance_m": round(match["remaining_route_m"] + match["cross_track_m"]),
        "remaining_route_m": round(match["remaining_route_m"]),
        "distance_from_route_m": round(match["cross_track_m"]),
        "along_route_m": round(match["along_route_m"]),
        "speed_model": speed_basis,
        "reason": (
            "AIS movement and HOPA intent support the canal route"
            + ("; name-only identity is unconfirmed" if not port.get("match_confirmed") else "")
        )
        if support
        else "AIS trajectory supports progress along the canal route",
    }
