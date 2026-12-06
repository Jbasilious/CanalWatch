# CanalWatch — Claude project handoff

**Prepared:** 2026-12-06  
**Latest known source release:** 1.3.1 (artifact created 2026-09-18)  
**Project:** Burlington Canal Lift Bridge commuter prediction dashboard  
**Owner environment:** Unraid + Docker, SWAG reverse proxy, OPNsense LAN

## Instructions for Claude

You are taking over an existing software project. Treat the included `source/canalwatch-1.3.1/` tree as the latest known source of truth. Read, in order:

1. `source/canalwatch-1.3.1/canalwatch-backend/README.md`
2. `source/canalwatch-1.3.1/canalwatch-backend/UPGRADE-1.3.1.md`
3. `source/canalwatch-1.3.1/canalwatch-backend/VALIDATION.md`
4. `source/canalwatch-1.3.1/canalwatch-backend/DASHBOARD.md`
5. `reference/CanalWatch-prediction.md`
6. `reference/canalwatch-swag-setup.md`

Inspect the full source and tests before proposing changes. Preserve the existing architecture and user decisions unless there is a clear reason to change them. Do not assume the 1.3.1 image was deployed: the artifact exists, but live Docker loading/startup and live prediction accuracy were not tested. Do not invent missing secrets, live bridge state, or historical ground truth.

## What the project does

CanalWatch estimates likely road closures and reopening windows at the Burlington Canal Lift Bridge in Burlington, Ontario. It is a prediction/decision-support tool for commuters, not an official bridge-status service. It estimates vessel approaches, likely passage and reopening; it does **not** measure bridge gates, confirm that the road is closed/open, or fetch live road traffic. The dashboard can compare arrival risk with an extra Skyway travel-time value supplied by the user.

Core user-facing capabilities in 1.3.x:
- Bridge outlook and predicted road-closure windows, with uncertainty and confidence/data-quality explanations.
- Vessel map, recent AIS tracks, forecast corridors, vessel details and approach reasoning.
- HOPA arrivals/in-port/departures and independent AIS-inferred harbour crossings.
- Arrival-risk estimate based on travel time to the bridge, arrival uncertainty and road-crossing/queue assumptions.
- Learning/history counts for AIS routes and speeds; no false claim that model predictions are ground truth.

## Data sources and modelling decisions

### HOPA
- Public Hamilton-Oshawa Port Authority vessel-tracker tables are used as an early intent signal: expected arrivals, in-port vessels and recent departures.
- The HTML adapter is best-effort, not an official supported API. It polls every 15 minutes, caches the last successful board, preserves history and marks stale/error state when unavailable.
- Port ETA is not bridge ETA. HOPA is not used as proof that a vessel is at the bridge.
- Cross-reference preference: MMSI, then IMO, then unique normalized name; name-only matches remain unconfirmed and identifier conflicts suppress links.

### AISStream
- Live AIS positions/static data supply vessel movement, heading/course, speed, dimensions/type and tracks.
- No historical replay is available after outages; local observation history begins when collection runs.
- Validate timestamps, positions, speed/course sentinels, ordering, jumps and track freshness. Do not treat an active WebSocket alone as proof that local AIS reception is healthy.
- AIS-derived canal crossings are inferred from gate-side crossings with hysteresis; they are harbour crossings, not bridge-lift observations.

### Lift-demand policy
- All identified cargo vessels, tankers and bulk carriers require a lift regardless of length; the old 100 m cutoff was removed.
- Other commercial/workboats are likely lift demand, with stronger canal-intent requirements for harbour workboats.
- Verified vessel profiles can exclude non-cargo vessels; cargo policy takes priority.
- Recreational openings use Toronto :00/:30 slots only when there is a qualifying approaching or waiting vessel. Do not fabricate a lift simply because the clock reaches a slot.
- A stationary cargo vessel has uncertain opening timing rather than a fabricated ETA.

### Geometry and prediction
- Approximate local east/north tangent-plane seed around 43.299105, -79.795317; approximate canal approach axis 58 degrees toward Lake Ontario. These are engineering seeds, not surveyed navigation geometry.
- Separate inbound/outbound polylines, intercept/remaining-route distance, slowing speed profile in 200 m segments; completed transits gradually train route branches and speed bands after at least five comparable passages.
- Track corridor and course consistency; nearby moored/anchored/slow vessels should not trigger a lift solely by proximity.
- Forecasts are heuristic engineering estimates, not empirically calibrated probabilities. Untracked craft, operator decisions, holds, queues and missing AIS coverage can invalidate them.
- The bridge's actual clearance/gate state is never measured. Actual closure lead/reopening calibration requires independent observed bridge timestamps.

### 1.3.1 timing correction
1.3.1 fixes opening rollover and reopening estimates:
- Observed AIS passages replace the old crossing estimate, preserving the AIS observation bracket when available.
- Reopening is anchored to passage; repeated positions from a departed ship cannot slide reopening later.
- Commercial reopening uses full hull length + clearance margin at near-bridge transit speed, then gate-release allowance. The old 30–60 min total commercial-duration assumption no longer controls reopening.
- Default `bridge_release_min/max` = 2/5 min; `vessel_clearance_margin_m` = 50 m; near-bridge speed is first `speed_profile` band (default 3 kn). Missing length defaults to 225 m for large/cargo vessels and 50 m otherwise. These are assumptions, not calibrated measurements.
- Separate passages more than default 3-minute `event_merge_gap_minutes` apart remain separate even if broad closure windows overlap.
- Frontend expires stale current events even when AIS evidence timestamp is fresh. Old timing-revision forecasts are not restored as current live forecasts; history remains.
- Recreational timing unchanged.

## Deployment environment known from prior work

- Unraid server on LAN `192.168.11.x`.
- CanalWatch Docker container name: `canalwatch`.
- Backend container port `8080`; published host mapping last reported `8088 -> 8080/tcp`.
- Persistent appdata: `/mnt/user/appdata/canalwatch` mounted as `/data`.
- Docker network last reported: `bridge`.
- Public dashboard hostname: `canal.basilious.ca`, served via existing SWAG reverse proxy. Keep the existing hostname, TLS certificate and working proxy unless deliberately changing them.
- SWAG config host path commonly `/mnt/user/appdata/swag`, mapped to `/config`; verify actual mapping before use.
- Existing MariaDB host `192.168.11.10:3306` is optional for analysis only. Runtime collection/prediction uses local SQLite; MariaDB is not a startup dependency and no MariaDB connection was made during development.
- The user has OPNsense at `192.168.11.1`; do not change router/proxy settings without explicit authorization.
- Last reported backend release before the 1.3.1 package was 1.3.0. The 1.3.1 release archive was created on 2026-09-18; whether it was installed is unverified. Confirm the live container image/tag before deployment.

## 1.3.1 validation status

The release notes report:
- 130 Python tests before the final two regression cases; all six opening-rollover regression tests passed including the final two.
- 27 frontend tests passed.
- Python lint passed.
- The image reused digest-verified base and unchanged dependency layers from 1.3.0.
- Docker loading and live Unraid startup were **not** executed; live lift accuracy was **not** calibrated or validated against real bridge observations.

Read `source/canalwatch-1.3.1/canalwatch-backend/VALIDATION.md` for the full recorded validation and limitations.

## Important configuration defaults from 1.3.0 baseline

The 1.3.0 upgrade guide documents these defaults; 1.3.1 adds the timing fields described above. Existing settings should be migrated, not overwritten:

| Setting | Default | Meaning |
|---|---:|---|
| `horizon_minutes` | 180 | Prediction horizon for new installs |
| `hopa_enabled` | true | Enable HOPA board |
| `hopa_intent_horizon_hours` | 48 | Early expected-arrival intent |
| `commercial_closure_lead_min/max` | 4 / 12 min | Assumed lead before passage |
| `commercial_duration_min/max` | 30 / 60 min | Legacy/compatibility settings; 1.3.1 commercial reopening no longer uses this total duration |
| `recreational_closure_lead_min/max` | 0 / 2 min | Assumed lead before slot |
| `recreational_duration_min/max` | 5 / 10 min | Assumed recreational closure duration |
| `event_merge_gap_minutes` | 3 | Group close passage events |
| `queue_delay_max_minutes` | 15 | Extra vessel delay when a waiter is ahead |
| `route_segment_m` | 200 | Route integration step |
| `route_min_passages` | 5 | Comparable completed transits before route learning |
| `speed_min_samples` | 8 | Samples per speed band |
| `history_retention_days` | 180 | Indexed normalized AIS history |
| `archive_enabled` | true | Daily compressed observation archives |
| `archive_retention_days` | 0 | Unlimited archive retention; monitor disk |
| `prediction_revision_seconds` | 60 | Prediction snapshots |
| `arrival_uncertainty_minutes` | 2 | Default arrival uncertainty either side |
| `road_crossing_minutes` | 1 | Road crossing time |
| `road_queue_clearance_minutes` | 4 | Road queue after reopening |
| `no_candidate_reliable_horizon_minutes` | 45 | Beyond this, empty forecast is unknown |
| `season_mode` | auto | Conservative collector schedule |

Seasonal default: collection March 15–January 15 inclusive in `America/Toronto`; collector sleeps Jan 16–Mar 14 while API/scheduler stays alive. This is a conservative collection guard, not the official bridge calendar. Manual override and explicit intervals exist. Do not interpret winter pause as canal closure.

## Storage and analysis

- SQLite in WAL mode under `/data` is runtime source of truth.
- `/data` also holds settings, profiles, learned routes and daily compressed AIS archives.
- `python -m canalwatch.analysis export --output /data/exports` writes JSONL, escaped TSV and a manifest for analysis; the MariaDB import example is `canalwatch-backend/examples/mariadb-analysis.sql`.
- Exports contain normalized AIS positions (including rejected fixes/reasons), route features, vessel metadata, HOPA links/snapshots, prediction revisions and inferred transits. Application credentials are excluded.
- The MariaDB import is explicit/manual, not replication. The project does not query MariaDB models back into prediction.
- Back up the entire appdata directory with the container stopped, including SQLite/WAL, settings, secrets and archives. Never run two instances against the same `/data` directory.

## API overview

The 1.3.1 backend exposes (see OpenAPI example and README for full schemas):
- `GET /v1/status`
- `GET /v1/bridge?arrival_offset_minutes=...`
- `GET /v1/vessels`
- `GET /v1/map`
- `GET /v1/vessels/{mmsi}/track?hours=...`
- `GET /v1/ports`, `/v1/ports/events`, `/v1/ports/history`
- `GET /v1/predictions/history`
- `GET /v1/events` (SSE snapshots)
- `GET/PUT /v1/settings` (PUT admin-authenticated)
- `GET/PUT/DELETE /v1/profiles[/{mmsi}]` (writes admin-authenticated)
- `GET /health/live`, `/health/ready`, `/docs`, `/openapi.json`

Timestamps in API are UTC ISO 8601; dashboard clock uses `America/Toronto`. GeoJSON coordinates are longitude, latitude. SSE sends full snapshots and event IDs are process-local, not durable replay cursors. Dashboard uses SSE plus 30-second polling fallback.

## Security and secret handling

- The included source and release package do not contain the user's live AISStream key, admin token, read token, or appdata database.
- Never commit or upload `.env`, `settings.json` if it contains secrets, Docker inspect output, Unraid template backups, or raw appdata backups to Claude without reviewing/redacting secrets first.
- Admin writes require a bearer token and are disabled if no admin token is configured. Optional `READ_TOKEN` can protect read endpoints; reads otherwise default to trusted LAN access. Do not expose the backend directly to the public internet.
- The 2026-10-08 external security review observed public `https://canal.basilious.ca/v1/status` returning operational diagnostics without a token. This may be intentional for a public dashboard, but review whether operational collector/history diagnostics should be separated or protected. The review also found missing CSP/frame/nosniff headers on the public dashboard; recommendations are in `reference/basilious-security-review-2026-10-08.md`. No production changes were made by that review.
- Secret values should be mounted via `*_FILE` where practical and host credential files should have restrictive permissions.

## Unresolved work / next priorities

1. Confirm what image tag is actually running on Unraid and whether 1.3.1 was ever deployed. The package is present but deployment isn't proven.
2. If deploying 1.3.1, make a verified stopped-container backup of `/mnt/user/appdata/canalwatch` first; preserve environment, network, port and `/data` mount. Update SWAG static files from the same release. Do not force a registry pull; image is locally loaded.
3. Verify Docker load, container health, SWAG-to-backend reachability, `/health/live`, `/health/ready`, API, SSE, and dashboard footer version.
4. Record real bridge lift/road-gate timestamps independently. Without bridge ground truth, closure lead/reopening duration and probabilities cannot be calibrated.
5. Validate route geometry/corridors with held-out local AIS tracks and field observations; account for AIS coverage gaps, operator holds and multi-vessel events.
6. Review public status diagnostics and response security headers without breaking the dashboard.
7. Monitor SQLite/archive disk growth and test restore from a full appdata backup.

## Included files

- `source/canalwatch-1.3.1/`: extracted complete 1.3.1 source release (backend Python, frontend, tests, docs, Unraid helpers, SWAG assets, examples, build metadata). The Docker image tar is intentionally not duplicated here; it remains in the original release ZIP.
- `release/canalwatch-1.3.1-update.zip`: original complete 1.3.1 release bundle including source, SWAG assets and prebuilt linux/amd64 Docker image.
- `reference/`: earlier prediction assumptions, upgrade/deployment docs, dashboard/SWAG instructions, SHA sums, and security review.

## Missing from this export

This export contains the project source/release artifacts and documentation found in the ChatGPT Library. It does **not** contain the live Unraid `/mnt/user/appdata/canalwatch` contents (SQLite database/WAL, learned routes, live archives, current `settings.json`, credentials, or current container inspection), nor the current SWAG/OPNsense configuration. Those reside on the user's server and were not accessible from this chat. If Claude needs runtime history/state, make a stopped-container backup locally and selectively share a redacted copy; keep secrets out of prompts and repositories.
