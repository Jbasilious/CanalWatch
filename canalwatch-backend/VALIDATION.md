# CanalWatch 1.3.0 validation

## Checks performed

- **126 Python backend/asset tests passed**, using the unchanged vendor dependencies extracted from the delivered prior image. Two upstream dependency deprecation warnings were emitted by FastAPI/Starlette test-client imports.
- **26 frontend logic tests passed** in Node. The Python and JavaScript commuter calculations also agree on shared generated scenarios within rounding tolerance.
- **14 grouped browser checks passed** in local headless Chromium 153 at 1440×1050 and 390×844. They cover merged event ranges, reopening, arrival offset, route comparison, search, vessel dialog, port tabs, corridor control, mobile overflow, demo/live switching, read-token access and offline state. No page JavaScript errors occurred. Desktop/mobile screenshots were visually reviewed; time-range wrapping and countdown contrast were adjusted.
- Browser tests used synthetic API fixtures with the actual static files and Leaflet. External map-tile requests were blocked to exercise the missing-basemap fallback. No requests were sent to the user's live website. These are local browser checks, not tests of the user's SWAG deployment or a physical phone.
- The packaged application's real local HTTP server was exercised with its packaged dependencies. Version, merged predictions, normalized history counts, route GeoJSON, arrival risk, immediate SSE snapshots and exact static asset bytes passed. Synthetic AIS was inserted into an isolated temporary database; no fixture records are shipped in the image.
- Ruff code checks and Python formatting checks passed. Python API schema was regenerated for 1.3.0. The Unraid shell scripts pass shell syntax checks; the previously delivered GUI helper is included unchanged.
- Docker-save manifest/config IDs, uncompressed layer digests, pinned dependency-file digest, archive SHA-256 and packaged source/static correspondence were checked. The image reuses the previously verified base layers and unchanged vendor dependencies with a new application layer. It is tagged `canalwatch:1.3.0` for linux/amd64.

## Model and persistence coverage

Tests cover cargo at all lengths including missing dimensions, tankers, non-cargo verified clearance, the 3 m threshold, sailboat mast demand, recreational slots and waiting boats, no empty-slot openings, workboats staying in the harbour, approaches and turns away, stale data, off-season collection shutdown, route projection/intercept/curved distance, slower canal speed profiles, directional completed-transit learning, minimum sample counts, event merging, dependent probability bounds, arrival uncertainty, post-opening queues, retained predicted reopening after AIS passage, HOPA MMSI/IMO/name matching, conflicting identifiers, mooring departure, early port intent, SQLite migration, rejected-position retention, compressed archives, analysis exports and prediction revisions.

The real local WebSocket test includes compressed/binary messages, subscription acknowledgement, malformed payloads, immediate forecast refresh and seasonal disconnection. Source/API tests retain authentication, read tokens, settings validation, GeoJSON order, source freshness and forecast lifecycle guards.

## Remaining limits

There is no Docker daemon or Unraid host here, so a full `docker load` and container launch on Unraid was not performed. The local application test does not validate Unraid filesystem permissions, restart behaviour, resource limits or SWAG network reachability. The sample SWAG proxy configuration is unchanged from the prior release; this release introduces no new required proxy paths and did not repeat its prior NGINX/TLS test.

No user AISStream API key was supplied. No authenticated production AIS run or live HOPA scraping validation was performed for this release. The HOPA adapter is a best-effort public HTML reader. MariaDB schema/import examples were generated and escaping/export logic tested locally, but the user's database version, credentials and import policy were unavailable; no MariaDB server connection or end-to-end import was attempted.

Synthetic tests verify behaviour, not prediction accuracy. Initial routes are unverified geometric priors. Learned corridors and speed medians require actual completed AIS transits and are not yet validated against held-out local traffic. Vessel-crossing inference is not bridge ground truth. Lead times, road durations, timing quantiles, queue allowances and probability values remain uncalibrated engineering assumptions. No guaranteed reopening time or confirmed bridge state is provided.
