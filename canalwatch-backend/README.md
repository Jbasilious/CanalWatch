> Release 1.3.1: use the bundle’s START-HERE.md for installation and current timing behavior. The guide below documents the earlier release.

# CanalWatch 1.3.0 — dashboard and backend

A persistent Burlington Canal Lift Bridge estimator for an x86-64 Unraid server. It collects AISStream positions and vessel details, estimates possible lift windows, records canal crossings, and displays Hamilton port information in a responsive dashboard. No Google Maps key, Waze integration, or paid routing service is required.

**Hosting the frontend in SWAG:** use the standalone `canalwatch-swag-1.3.0.zip` and [SWAG setup guide](swag/README.md). It serves the static dashboard in SWAG and proxies requests to your backend. For the new prediction rules, update the backend and frontend together using [the 1.3.0 upgrade guide](UPGRADE-1.3.0.md); preserve the working proxy configuration. Build the ZIP from this source with `python3 swag/package.py /path/to/canalwatch-swag-1.3.0.zip`.

## Install on Unraid

The supplied `canalwatch-1.3.0-linux-amd64.tar.gz` is a **Docker image archive**, not a source archive. `canalwatch:1.3.0` is a local image tag; it has not been published to Docker Hub. Load it before using the Unraid template. Do not use Unraid's “force update” to pull this local image.

1. Copy the image archive and extract the source ZIP onto a share your Unraid terminal can access.
2. Run the installer from that terminal, passing the image's full path:

   ```bash
   bash /path/to/canalwatch-backend/unraid/install.sh /path/to/canalwatch-1.3.0-linux-amd64.tar.gz
   ```

3. Enter your AISStream key when prompted. The script generates an admin token and saves credentials in `/mnt/user/appdata/canalwatch/canalwatch.env` with restricted file permissions.
4. Open `http://YOUR-UNRAID-IP:8088/`. The API explorer is at `/docs`; current data is at `/v1/status`.

The container starts automatically with Docker and recovers after network outages. On first start it needs actual AIS receptions before it can predict. Static vessel details can take several minutes to arrive. A quiet stream, disconnected receiver, or missing key does not mean the bridge is down.

### Unraid GUI alternative

Run `docker load -i /path/to/canalwatch-1.3.0-linux-amd64.tar.gz`, create `/mnt/user/appdata/canalwatch`, and make it writable by UID 99 / GID 100. Copy `unraid/canalwatch.xml` to `/boot/config/plugins/dockerMan/templates-user/my-canalwatch.xml`; choose the template under Docker → Add Container. Enter the AIS key, set autostart in Unraid, and apply. The image runs as UID 99 / GID 100, with `/data` mapped to appdata and container port 8080 mapped to host port 8088.

### Plain Docker alternative

Create `/mnt/user/appdata/canalwatch/canalwatch.env` containing:

```dotenv
AISSTREAM_API_KEY=your_key_here
ADMIN_TOKEN=your_long_random_admin_token
```

Then:

```bash
docker load -i canalwatch-1.3.0-linux-amd64.tar.gz
mkdir -p /mnt/user/appdata/canalwatch
chown 99:100 /mnt/user/appdata/canalwatch
chmod 600 /mnt/user/appdata/canalwatch/canalwatch.env
docker run -d --name canalwatch --restart unless-stopped --init \
  --env-file /mnt/user/appdata/canalwatch/canalwatch.env \
  -p 8088:8080 -v /mnt/user/appdata/canalwatch:/data \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=16m \
  --cap-drop ALL --security-opt no-new-privileges:true \
  --memory 256m --cpus 1 \
  --log-opt max-size=5m --log-opt max-file=3 canalwatch:1.3.0
```

`compose.yaml` is also included. Copy `.env.example` to `.env`, enter your key, prepare the appdata directory, load the archive, then use `docker compose up -d --no-build`. To build from source, use `docker build -t canalwatch:1.3.0 .` instead. The delivered base is pinned to linux/amd64; another architecture requires a compatible `BASE_IMAGE` build argument.


## Dashboard and prediction model

The frontend is static HTML/CSS/JavaScript; it runs in SWAG or the backend with no Node runtime. The map uses bundled Leaflet and OpenStreetMap tiles. It shows vessel locations, age, heading, inbound/outbound movement, history tracks, port arrivals/departures and optional forecast corridors. The main card and merged event list show road-stop and reopening ranges. The arrival control accepts 0–180 minutes plus uncertainty and an optional manually supplied Skyway time difference.

See [UPGRADE-1.3.0.md](UPGRADE-1.3.0.md) for installation, every new setting, history retention and MariaDB export. That guide includes the existing “3rd Party” Docker Manager migration helper.

The pipeline is:

1. Decode AIS, preserve normalized observations, and reject bad fixes from live state. Match HOPA by explicit MMSI, then IMO, then unique normalized name. Conflicting explicit identities never fall back to names.
2. Classify lift demand independently from canal intent. All cargo/tanker types 70–89 and HOPA-classified cargo/bulk/tankers require a lift under the user-selected policy, regardless of length. Other commercial/workboats are likely, sailing vessels are likely, and small motorboats remain uncertain/low likelihood. Fresh verified profiles can exclude non-cargo craft. Effective conservative height clearance is the lower of 3 m and nominal clearance minus the configured safety margin. AIS underwater draught is never air draft.
3. Project vessel position onto an inbound or outbound route. Use distance to intercept plus remaining polyline length; estimate travel in 200 m segments with slowing speed bands. HOPA intent can support lateral convergence but cannot override movement away. Harbour workboats need stronger exit evidence. An anchored/moored or stationary cargo vessel gets no fabricated timed ETA.
4. Blend observed movement with route speed medians when sufficient completed AIS transits exist. Seed profiles use more historical/prior weight farther out and more live speed near the canal. Route matching and speed labels remain provisional where learned history is unavailable.
5. Apply configurable lead/duration ranges. Commercial events are on demand. Recreational candidates round to Toronto :00/:30 only when qualifying demand exists; waiting sailboats can support a slot. Uncertain arrivals may span more than one possible slot. A slot is never treated as a guaranteed opening.
6. Merge overlapping/nearby median road-closure windows, including recreational and commercial demand where appropriate. Independent AIS gate crossings keep a possible road event visible until its assumed reopening; they do not confirm actual gate state.
7. Estimate arrival exposure from vessel-event timing scenarios and uniformly distributed arrival uncertainty, plus time needed for road crossing and an assumed post-opening queue. Dependence between ships is unknown: use maximum individual probability as a lower bound and capped sum as an upper bound. Expected-delay bounds are for route comparison under the model, not a measured travel forecast.

`P(cross_canal)` and `P(requires_lift)` are separate engineering priors. The nominal p10/p50/p90 intervals are not empirically calibrated. `confirmed_bridge_state` remains `unknown`; UI “Predicted road closure” is never a sensor reading. “No lift predicted” means no credible tracked candidate, not an open-road guarantee. Beyond 45 minutes an empty arrival forecast is unknown. Missing/stale/disconnected data suppress live event headlines and probability displays.

HOPA supplies an early watch up to 48 hours before expected arrival, but its ETA is not converted into bridge ETA. Actual trajectory drives short-term timing. Boats on the other side of the canal are not assigned another crossing from an old arrival/departure record. In-port status becomes outbound intent only after movement away from an observed mooring.

### Learning and historical data

SQLite schema migration is additive. Accepted recent positions support live tracks; all decoded position observations, including duplicate/out-of-order/implausible fixes, are stored with disposition, timestamps, vessel metadata and projected route features. Invalid undecodable frames only increment rejection diagnostics. No AISStream replay can recover missed data during outages.

Completed AIS canal transits are the training units. The model uses the final uninterrupted approach (up to four hours, gaps no longer than ten minutes), direction, berth where available, and observed outer-route geometry. Groups with five comparable commercial transits produce median corridors at equal remaining-path distances. Speed medians use route/distance/size bands with at least eight observations. Training uses up to 200 recent completed transits, at most 500 points each, and runs off the request loop once per minute when new passages exist. Berth branches appear only when the data support them; no prevalidated harbour berth map is bundled.

Default indexed observation retention is 180 days, recent display tracks seven days, and passage/prediction/port records 365 days. Daily gzip observation archives are unlimited by default (`archive_retention_days=0`); monitor disk use or set a limit. Prediction revisions are written every minute and on status changes. HOPA board snapshots and latest learned routes persist across restarts. The `/v1/status` history/learning fields report counts and explicitly say bridge ground truth is unavailable.

The optional `python -m canalwatch.analysis export --output /data/exports` command streams retained SQLite analysis records to JSONL and escaped TSV. `examples/mariadb-analysis.sql` imports them into a dedicated MariaDB analysis database. No MariaDB credentials, driver or live-server dependency are added to prediction. This release does not automatically replicate archives or query MariaDB models back into the predictor.

Actual closure lead time, reopening duration and probability calibration require independent bridge observations. No learning step treats earlier model predictions as bridge truth. Correlation is a first implementation with heuristic route clusters and limited AIS coverage; accuracy must be evaluated against held-out real approaches and gate observations.

## Off-season operation

Default `auto` mode collects **March 15 through January 15 inclusive**, in `America/Toronto`. It disconnects AIS and stops HOPA polling January 16 through March 14. The small API/scheduler process stays running and automatically resumes collection in spring. Exiting the container would prevent a timed spring restart or cause a Docker restart loop.

This is a conservative collection guard, not an official annual bridge calendar. The bridge generally aligns with the Seaway, whose closing dates can extend into January and change. Use official annual notices to supply explicit intervals; Seaway dates do not establish an exact Burlington lift calendar.

Edit `/mnt/user/appdata/canalwatch/settings.json`; valid edits reload within five seconds. You may supply explicit inclusive `season_intervals` with `start`, `end` and `source`, and set `schedule_reviewed_on`. Explicit intervals apply to their March-through-February navigation year; unspecified years use the conservative fallback. `needs_schedule_review` makes an unreviewed/old schedule visible to a future frontend. A malformed edit keeps the last valid settings and exposes `config_error`.

`season_mode: "active"` forces year-round collection; `"inactive"` pauses it indefinitely; `"auto"` follows the schedule. Use active mode during an extension beyond the configured end date. Smaller vessels can still use the canal in winter, so hibernation intentionally leaves a winter AIS/port-history gap. It does not declare the canal closed.

## Frontend API

| Endpoint | Data |
|---|---|
| `GET /v1/status` | Merged events, per-vessel candidates, risk curve, early port watch, history and learning status |
| `GET /v1/bridge?arrival_offset_minutes=15` | Arrival-risk distribution; optional `arrival_uncertainty_minutes` and `crossing_minutes` |
| `GET /v1/vessels` | Position, speed, heading, static/voyage details, eligibility and approach reasons |
| `GET /v1/map` | GeoJSON bridge point, channel geometry, seed/learned forecast corridors and vessel points |
| `GET /v1/vessels/{mmsi}/track?hours=6` | GeoJSON track split at long gaps, timestamped points |
| `GET /v1/ports` | HOPA board, AIS cross-references, pending/already-passed canal status and recorded crossings |
| `GET /v1/ports/events` | AIS crossings, optional MMSI filter |
| `GET /v1/ports/history` | Previously collected HOPA board records |
| `GET /v1/predictions/history` | Latest state of stored forecast episodes; not observed lifts |
| `GET /v1/events` | Server-sent full snapshots containing status, map and port data |
| `GET /v1/settings` | Non-secret settings and configuration status |
| `PUT /v1/settings` | Replace settings; requires admin token |
| `GET/PUT/DELETE /v1/profiles[/{mmsi}]` | Manage verified vessel records; requires admin token |
| `GET /health/live` | Process/scheduler health; winter and missing AIS are not restart failures |
| `GET /health/ready` | Receiving AIS or intentionally in winter mode; otherwise 503 |
| `GET /docs` and `/openapi.json` | Interactive explorer and OpenAPI schema |

GeoJSON coordinates use **longitude, latitude**, unlike AISStream subscription boxes. API timestamps use UTC ISO 8601. Render clock times in `America/Toronto`. The bridge/channel location is configurable approximate geometry, not a navigation chart.

An SSE `snapshot` event contains `status`, `map`, and `ports`; reconnects receive the full latest state. Event IDs identify updates within a process lifetime and are not a durable replay cursor. Polling `/v1/status` and `/v1/map` also works; the dashboard uses SSE plus a 30-second fallback poll. Read-only CORS is enabled only for origins you put in `CORS_ORIGINS`. If `READ_TOKEN` is set, send a bearer header; browser `EventSource` cannot set that header, so use a fetch-based SSE client or same-origin authenticated proxy. Never put tokens in URLs.

The backend supplies map data, not map tiles. The dashboard includes a Leaflet map with OpenStreetMap attribution. The included dashboard uses locally bundled Leaflet 1.9.4 and requests ordinary OpenStreetMap tiles directly from the browser, with attribution. It does not preload or bulk-download tiles. A network connection is required for the basemap; positions and vessel tables remain available if tiles fail.

## Port information and provenance

HOPA's public vessel tracker publishes expected arrivals, vessels in port, and recent departures. The optional collector reads those tables every 15 minutes, caches the last successful board, and preserves historical records. Source URL, fetch age, raw time text, assumed local timezone and parsing status are exposed. A changed page, HTTP rejection or unavailable site retains the last successful data with a stale/error indicator. The HTML adapter is best-effort, not an official supported HOPA API. It never accesses the authenticated Marine Gateway portal.

AIS port events are inferred from crossing both sides of a canal gate with 120 m hysteresis and a maximum 15-minute gap. Startup sightings are not arrivals. These represent harbour entry/exit, not berth arrivals or road closures. MMSI and IMO matches are preferred; unique name-only links stay unconfirmed. Explicit identifier conflicts suppress linkage. Current position, source age and departure movement guard against stale intent. The port board shows expected/reported port times separately from inferred crossings and predicted road events.

AIS coverage can omit movements. There is no AISStream historical replay after an outage. The yearless AIS voyage ETA is resolved near the report date, with implausible/default dates rejected; it remains self-reported. The latest raw voyage fields and their timestamps are retained.

## Persistence, resources and maintenance

`/data` holds SQLite in WAL mode, daily compressed archives, settings, profiles and learned routes. New history begins when this version starts. Pruning runs every six hours; it retains static/profile metadata separately from short display tracks. Map vessels include the previous 24 hours with explicit age. Use a cache/SSD appdata share for frequent writes; RAM/CPU use depends on AIS density and number of clients. The supplied configuration limits RAM to 256 MB and CPU to one core, with logs at 3 × 5 MB. Monitor disk growth when retaining archives indefinitely.

Run **one instance and one Uvicorn worker per data directory**. Multiple processes would duplicate the AIS subscription and prediction scheduler. Secret values are never returned in status or logged as payloads. Admin writes require a bearer token and are disabled if none is configured. Reads default to trusted LAN access; set `READ_TOKEN` or place behind your authenticated reverse proxy if exposing elsewhere. Each secret also supports a mounted `*_FILE` alternative. Restrict the permissions on host credential files and backup copies.

To back up, stop the container, copy the whole appdata directory, and restart it. This preserves database/WAL consistency. Follow the upgrade guide to switch the image while retaining `/data` and credentials. Do not delete appdata. Changing environment values requires recreating the container; editing a mounted secret file or `settings.json` is detected while running. The installer deliberately refuses to replace an existing container.

## Build and validation

```bash
docker build -t canalwatch:1.3.0 .
python -m venv .venv
.venv/bin/pip install -r requirements-dev.in
.venv/bin/pytest -q
node --test tests/frontend.test.mjs
```

Runtime dependencies are pinned and SHA-256 locked in `requirements.txt`. The prebuilt archive reuses digest-verified Python 3.12.14 Debian Bookworm amd64 base layers and the unchanged locked vendor dependencies from the prior release, with a new application layer. `BUILD-INFO.json` records its image ID/base digest and `VALIDATION.md` records the checks performed and their limits.

See `VALIDATION.md` for checks actually performed. No Docker daemon or Unraid host was available, and no user AISStream key or MariaDB credentials were provided. The live website was not accessed. The public HOPA HTML adapter remains best-effort and can fail if the source changes or rejects requests.

## Replay and back-testing

`python -m canalwatch.replay` re-runs recorded AIS history through the production prediction code and scores the forecasts, so a model or setting change can be measured before it is deployed. Work on a **copy** of the appdata database (stop the container or copy `canalwatch.sqlite3` together with its `-wal` file, then check `PRAGMA quick_check`); the source is opened read-only and each run writes a new output directory.

```bash
# What the live system actually forecast, scored against observed passages
python -m canalwatch.replay score --source copy/canalwatch.sqlite3 --predictions copy/canalwatch.sqlite3 --report runs/live.json
# Replay with defaults, then with a candidate change, and compare
python -m canalwatch.replay run --source copy/canalwatch.sqlite3 --output runs/baseline
python -m canalwatch.replay run --source copy/canalwatch.sqlite3 --output runs/fresh420 --set position_fresh_seconds=420
python -m canalwatch.replay compare runs/baseline/report.json runs/fresh420/report.json
```

- `run` drives `Service.refresh` on a simulated clock (`--tick`, default 30 s) while observations are fed in arrival order. Static vessel data is restored from each observation's vessel snapshot, HOPA boards from `port_snapshots` at their original fetch times, and verified profiles from the source. `--settings` starts from a settings file (for example the live one), `--set key=value` overrides fields, `--start/--end` limit the period (UTC), and `--archive-dir` reads the daily `ais-archive` files instead of SQLite.
- `--routes learn` (default) starts with no learned routes and learns as passages occur, like a fresh install. `frozen` uses the source's current learned routes (trained partly on the replayed period, so optimistic). `seed` disables learning.
- Scoring uses a fixed **reference crossing detector**, independent of the live gate logic: a side change across the bridge line using accepted fixes within 6 km along and 1.5 km across the canal axis, at most 30 minutes apart. It reports forecast accuracy and p10–p90 coverage by lead time, warning lead, headline continuity (how often a shown forecast disappears before the passage), forecasts per passage, shown forecasts with no nearby passage, and recall/precision of the stored gate crossings.
- These are AIS bridge-line passages, not observed lifts or road closures. Closure lead, reopening and lift requirement still cannot be scored without independent bridge observations. Replays record observations exactly as live does (route learning reads berth context from them) but never write archives; the first `--warmup` minutes (default 120) are not scored.

On Windows, tests and replays also need `tzdata` (included in `requirements-dev.in` for that platform).

## Sources and operating references

- [PSPC bridge operations and clearance](https://www.canada.ca/en/public-services-procurement/services/infrastructure-buildings/bridges-docks-dams/burlington-bridge.html)
- [AISStream protocol, compression, reconnect and delivery limits](https://aisstream.io/documentation)
- [AISStream generated message schemas](https://github.com/aisstream/ais-message-models)
- [US Coast Guard AIS static/voyage fields](https://www.navcen.uscg.gov/ais-class-a-static-voyage-message-5)
- [HOPA Hamilton vessel tracker](https://www.hopaports.ca/locations/port-of-hamilton/vessel-tracking/)
- [2026 Seaway opening/target closing notice](https://greatlakes-seaway.com/wp-content/uploads/2026/02/notice20260219_en.pdf)
- [Docker image archive loading](https://docs.docker.com/reference/cli/docker/image/load/)
- [Unraid container configuration](https://docs.unraid.net/unraid-os/using-unraid-to/run-docker-containers/managing-and-customizing-containers/)

Dashboard map references: [Leaflet 1.9.4](https://leafletjs.com/download.html), [Leaflet API](https://leafletjs.com/reference.html), [OpenStreetMap tile usage policy](https://operations.osmfoundation.org/policies/tiles/). The Leaflet licence and local JavaScript/CSS assets are included under `canalwatch/static/vendor`.
