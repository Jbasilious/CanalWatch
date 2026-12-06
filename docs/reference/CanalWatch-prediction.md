# Prediction logic and assumptions

## Observations versus estimates

The output is **LOW / POSSIBLE / LIKELY / UNKNOWN**. These are explainable heuristic categories, not measured probabilities. “Low” means no overlapping lift is indicated by current observations, not that the bridge is confirmed down. Stream-health confidence is tracked separately.

The official operator says large vessels receive on-demand lifts; pleasure-craft opportunities occur on the hour and half hour during navigation season. It reports typical recreational openings of 5–10 minutes and commercial openings of 30–60 minutes, with longer multi-vessel operations possible. Vessels can require substantial advance notice. These facts motivate conservative timing windows; the numerical buffers below are implementation assumptions, not published bridge schedules. [Official operating guidance](https://www.canada.ca/en/public-services-procurement/services/infrastructure-buildings/bridges-docks-dams/burlington-bridge.html)

## 1. Build usable vessel tracks

Subscribe to Class A position reports, both supported Class B position report forms, and Class A/B static data. Accept valid report coordinates rather than reusing metadata's last-known coordinates. Decode binary frames as UTF-8 JSON as well as text frames; require a compressed subscription acknowledgement for live-health status.

Reject unusable positions, unavailable speed/course sentinel values, reports over ten minutes old at ingestion, source clocks over thirty seconds ahead, out-of-order/duplicate fixes, and implausible position jumps. Keep sixty observations per vessel across a twenty-minute history. Predict only from reports at most five minutes old; strong evidence additionally requires a trusted source time no older than two minutes. Missing source timestamps remain explicitly untrusted.

A live WebSocket alone does not establish local AIS reception. After a twenty-second warm-up, require a trusted local position report within two minutes. Otherwise use an unknown-data policy. The service's fallible delivery and lack of durable replay are why a cold start cannot be called clear. [AIS Stream documentation](https://aisstream.io/documentation)

## 2. Identify canal approaches

Use a local east/north tangent plane around 43.299105, -79.795317. The approximate canal approach axis points at 58 degrees toward Lake Ontario. Position and velocity are projected into this plane.

For position vector r and velocity v:

```text
t_closest = -dot(r, v) / dot(v, v)
miss_distance = length(r + v * t_closest)
```

Require a future closest approach within ninety minutes and a small projected miss of the canal. Apply a widening approach corridor to allow ships to line up farther away. Compare reported course with displacement across observations 15–600 seconds apart; incompatible movement directions are rejected. Strong commercial evidence requires a closing and consistent track or presence in the canal throat. A missing course can use a derived velocity at lower confidence.

Moored/anchored and slow ships outside the throat do not trigger openings just because they are nearby. Ships moving away are excluded outside the throat. A vessel still in the throat can indicate that gates remain closed after crossing. Static ship types and lengths distinguish likely commercial from recreational traffic but never establish mast height or air draft.

The coordinates, corridor widths and axis are engineering geometry seeds and need local replay/field validation. The road classifier uses a narrow crossing gate at the lift span; it does not assume any route near the bridge is a crossing. Skyway candidates are validated against returned road geometry.

## 3. Construct and retain possible closure intervals

For each credible approach, compute the crossing time from the observation timestamp plus closest-approach time. Add timing uncertainty of at least two minutes, increasing with horizon, report age, and low position accuracy.

| Vessel evidence | Advance allowance | Total hold guard before uncertainty/queue |
| --- | ---: | ---: |
| Commercial / long ship | 15 minutes | 90 minutes |
| Recreational type | 2 minutes | 15 minutes |
| Type/height uncertain | 10 minutes | 60 minutes |

The guards deliberately include extended operations. They do **not** predict every observed vessel needs a lift. Small vessels that fit underneath can cause false positives, particularly when static data is missing.

An approaching recreational vessel's estimated passage is aligned to the next half-hour slot in `America/Toronto`. An independent arrival-overlap cue around a clock slot raises “possible” only, even if no vessel is seen. A slot alone never creates a vessel closure window or a “likely” classification.

Remember possible closures after the vessel disappears or begins to move away. Repeated UI refreshes cannot extend an event without a new report. Remove expired events. A remembered opening is intentionally conservative after a ship changes plans; without bridge-position observations, the app cannot reliably clear it early.

Merge overlapping intervals as a union rather than summing individual ship waits. Queue clearance can extend the union into a subsequent opening. Multiple ships can therefore create a hold longer than the single-ship guard. Delays beyond these guards remain possible; no finite AIS heuristic can bound an operator-controlled opening with certainty.

## 4. Evaluate at the driver's arrival

Google route geometry identifies the crossing step. Traffic-aware preceding legs plus proportional crossing-step progress produce a driving ETA to the bridge. Because step-level traffic time is not returned, traffic is distributed in proportion to the crossing leg's static step durations; the uncertainty window covers some of this approximation. It is not a distance fraction of the whole journey. [Routes response fields](https://developers.google.com/maps/documentation/routes/reference/rest/v2/TopLevel/computeRoutes)

```text
arrival_centre = check_time + bridge_driving_ETA + user_offset
arrival_spread = max(2 minutes, 20% of bridge_driving_ETA)
arrival_interval = [max(now, centre - spread), centre + spread + 45 seconds]
```

Offset defaults to +2 minutes. Queue clearance defaults to 4 minutes. If the chosen offset would put the entire arrival in the past, the interval is clamped to the present. Arrival more than forty-five minutes away is unknown unless observed evidence already establishes overlapping risk: additional vessels can arrive outside the current observation horizon.

Any overlapping strong commercial window yields **likely**; weaker vessel evidence yields **possible**. Unusable coverage or a long horizon yields **unknown** without overlapping vessel evidence. Clock-slot cues yield **possible** when coverage is otherwise usable. Remaining observations yield **low**.

The worst waiting time over the arrival interval is computed against the union of possible closures and their queue buffers. Possible-vessel and clock-slot allowances have minimum engineering penalties; none is a calibrated expected value.

## 5. Choose a route

1. Ignore routes older than three minutes or crossing routes without usable crossing ETA.
2. Identify the fastest verified bypass and the canal candidate with the smallest adjusted time.
3. If a likely opening overlaps arrival, choose the bypass regardless of its extra time.
4. With **Avoid when AIS is uncertain** enabled, unknown conditions also choose the bypass. This includes no key, silent coverage, reconnects and cold starts. The alternative policy is a user-set uncertainty allowance.
5. Otherwise compare `max(traffic duration, static duration + bridge allowance)` with bypass traffic duration. Prefer the bypass within a one-minute tie.
6. If avoidance is required but no bypass was verified, show the failure instead of silently opening a canal route.

The time formula cannot separate congestion elsewhere on the route from an already-reported bridge queue. It is a transparent comparison rule, not an exact expected travel-time model. The mandatory likely/unknown avoidance policy provides the conservative protection independent of that approximation.

## Seasons and non-vessel closures

Automatic season mode suppresses the clock-slot cue in January, February and the first half of March. This is an approximate winter guard. Annual Seaway dates must not be treated as fixed. An explicit season override changes the cue, but actual vessel evidence still takes precedence. Road maintenance and closures are not inferred from the season setting.

## Field validation before claiming accuracy

Collect operator-confirmed lift-start/end and road-gate reopening times, alongside AIS and route snapshots. Split by day so adjacent samples cannot leak between training and evaluation. Measure missed blocked arrivals, unnecessary bypass minutes, interval coverage, and decision quality at 5/10/20/30-minute arrival horizons. Stratify by commercial/recreational traffic, season, receiver outage, direction and simultaneous vessels.

Tune approach geometry and timing guards on historical days, then evaluate on held-out days. Only after a sufficiently representative labelled dataset exists should probability calibration replace these qualitative categories. A trusted live bridge/gate sensor would materially improve both current-state detection and early clearing of remembered closure events.
