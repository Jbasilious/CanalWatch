# CanalWatch 1.3.0 upgrade

Update the backend and static webpage. Keep your working SWAG proxy, certificate and network configuration. No Google Maps key or MariaDB credentials are required.

## What changes

- All identified cargo vessels, tankers and bulk carriers require a lift under the model, regardless of length. The previous 100 m threshold is removed. Other commercial/workboats remain likely lift demand, with stronger canal-intent requirements for harbour workboats. Verified profiles can exclude non-cargo vessels; cargo policy takes priority.
- HOPA links use MMSI, then IMO, then a unique normalized name. Name links remain unconfirmed. Expected Hamilton arrivals provide early intent for up to 48 hours; recent departures and observed movement away from a mooring support outbound intent. HOPA times remain port times.
- Separate inbound/outbound polylines provide intercept distance plus remaining route distance. ETA integrates a slowing speed profile in 200 m segments. Completed AIS canal transits gradually train route branches and speed bands; at least five comparable transits are required. Initial outer corridors are geometric assumptions, not surveyed shipping routes.
- Recreational openings use Toronto :00/:30 slots only with a qualifying approaching or waiting vessel. A stationary cargo ship has uncertain opening timing rather than a fabricated ETA.
- The dashboard shows closure, passage and reopening ranges, combines related vessel windows, and estimates interruption risk at your arrival. Set travel time to the bridge, arrival uncertainty, and optionally the Skyway's extra time from your navigation app. Road traffic data is not fetched automatically.
- AIS observations, prediction revisions, port snapshots and completed transits are saved for analysis. No physical bridge state is measured.

## 1. Load the backend image

Copy the image onto Unraid and extract the source ZIP. Then:

```bash
docker load -i /path/to/canalwatch-1.3.0-linux-amd64.tar.gz
```

The tag is `canalwatch:1.3.0`. It is a local image, not a Docker Hub repository; do not use a forced registry update.

Before switching versions, stop CanalWatch, back up its complete appdata directory, and restart it. Include SQLite/WAL files, settings, secrets and archives. Choose a backup share with enough space:

```bash
docker stop --time 30 canalwatch
mkdir -p /path/to/backup/canalwatch-before-1.3.0
cp -a /mnt/user/appdata/canalwatch/. /path/to/backup/canalwatch-before-1.3.0/
docker start canalwatch
```

Replace the `/path/to/` placeholders. Preserve `/data` and the current database.

### If Docker Manager allows Edit

In **Docker → canalwatch → Edit**, set **Repository** to `canalwatch:1.3.0` and Apply. Retain keys, tokens, appdata, network and port. The last reported mapping was **8088 → 8080**, with `/mnt/user/appdata/canalwatch → /data`.

### If it still says “3rd Party” with no Edit

Run the included helper while the original container is running:

```bash
bash /path/to/canalwatch-backend/unraid/canalwatch-enable-unraid-gui.sh canalwatch:1.3.0
```

It imports existing configuration into a private Unraid template, preserving credentials and options. It validates the previously reported bridge network, 8088:8080 port and appdata mount, and stops with an explanation if these changed. It does not replace or stop the container.

After the helper reports success:

```bash
docker stop --time 30 canalwatch
docker rename canalwatch canalwatch-before-gui
```

In **Docker → Add Container**, select the generated **canalwatch** template and Apply. Enable Auto-Start. Keep `canalwatch-before-gui` stopped: two instances must not share `/data`. Retain it until the replacement works. If an earlier migration already created that backup name, resolve that migration instead of repeating these steps.

For rollback, stop the new container, preserve its new history separately, restore the pre-upgrade appdata backup, then recreate/start the old image with its original configuration. The helper keeps a private inspection/template backup in appdata; it includes credentials and must not be published.

### Existing Compose installation

Change the image in the existing Compose file to `canalwatch:1.3.0`, then run `docker compose up -d --no-build` from its directory after loading the image. Preserve environment and mounts. The new-install script deliberately refuses to replace an existing container.

## 2. Update SWAG webpage files

Extract `canalwatch-swag-1.3.0.zip`. From its `canalwatch-swag-1.3.0` directory:

```bash
cw_swag_config=/mnt/user/appdata/swag
mkdir -p "$cw_swag_config/www/canalwatch"
cp -a www/canalwatch/. "$cw_swag_config/www/canalwatch/"
```

Use the actual host directory mapped to SWAG `/config` if different. Keep the working `canalwatch.subdomain.conf`, certificate and network. Static-file replacement needs no NGINX reload. The page uses the same status, map, port, track and SSE endpoints as before.

Hard-refresh your existing website. Check for **CanalWatch 1.3.0**, “Predicted road closures,” arrival uncertainty, and “Forecast corridors” on the map. **Try demo** previews synthetic data without writing to the backend; return to live for real data.

## 3. New settings and migration

Existing settings are retained. Missing fields adopt defaults below. Edit individual fields inside `/mnt/user/appdata/canalwatch/settings.json`; do not replace the entire file with a fragment.

| Setting | Default | Meaning |
| --- | --- | --- |
| `conservative_clearance_m` | 3 | Engineering height threshold; not live clearance |
| `horizon_minutes` | 180 for new installs | Existing shorter horizons remain unchanged |
| `hopa_enabled` | true | Optional HOPA board |
| `hopa_intent_horizon_hours` | 48 | Early expected-arrival intent |
| `commercial_closure_lead_min` / `_max` | 4 / 12 | Assumed minutes before passage |
| `commercial_duration_min` / `_max` | 30 / 60 | Assumed road-closure duration |
| `recreational_closure_lead_min` / `_max` | 0 / 2 | Assumed minutes before slot |
| `recreational_duration_min` / `_max` | 5 / 10 | Assumed closure duration |
| `event_merge_gap_minutes` | 3 | Group nearby median closure windows |
| `queue_delay_max_minutes` | 15 | Extra vessel delay when a waiter is ahead |
| `route_segment_m` | 200 | Integration step; allowed 100–250 |
| `route_min_passages` | 5 | Comparable completed transits before route learning |
| `speed_min_samples` | 8 | Speeds per route/distance/size band |
| `history_retention_days` | 180 | Indexed normalized AIS observation history |
| `archive_enabled` | true | Daily compressed observation archives |
| `archive_retention_days` | 0 | Unlimited archive retention; monitor disk space |
| `prediction_revision_seconds` | 60 | Periodic snapshots; state changes also saved |
| `arrival_uncertainty_minutes` | 2 | Default uncertainty either side of arrival |
| `road_crossing_minutes` | 1 | Time needed for road crossing |
| `road_queue_clearance_minutes` | 4 | Additional road queue after reopening |
| `no_candidate_reliable_horizon_minutes` | 45 | Farther empty forecasts are unknown |

Speed priors use the `speed_profile` array returned by `GET /v1/settings` on the backend. Each band has `remaining_m`, `large_kn`, `other_kn`; distance thresholds start at zero and increase. Length 80 m is used only for speed modelling, never as a lift threshold.

Legacy `commercial_lead_minutes`, `commercial_duration_minutes` and `recreational_duration_minutes` are still accepted. Customized non-default values migrate to proportional ranges when neither new endpoint is provided. Old defaults adopt the ranges above. Once new range fields are present, edit those; legacy fixed fields no longer control timing.

Schema additions are automatic. Existing positions, profiles, port events and settings remain. Old 1.0–1.2 predictions remain in history but are recomputed from fresh evidence instead of reused as live 1.3 forecasts. Observation archives begin at upgrade; missing historical AIS cannot be recovered.

## 4. Optional MariaDB analysis

Live collection and prediction use local SQLite. MariaDB is optional for analysis and is not a startup dependency. No connection to your server was made during development.

```bash
docker exec canalwatch python -m canalwatch.analysis export --output /data/exports
```

Files appear in `/mnt/user/appdata/canalwatch/exports`: JSONL, MariaDB-loadable TSV and a row-count manifest. These contain normalized positions (including rejected fixes/reasons), route features, vessel metadata, HOPA links, prediction revisions, inferred transits and HOPA snapshots. Application credentials are excluded.

The source includes `examples/mariadb-analysis.sql`. Select an existing dedicated analysis database and an authorized account. From a machine with a MariaDB client and a local copy of the exports, change into that exports directory and run:

```bash
mariadb --host=192.168.11.10 --port=3306 --user=YOUR_ANALYSIS_USER --password \
  --local-infile=1 YOUR_ANALYSIS_DATABASE < /path/to/canalwatch-backend/examples/mariadb-analysis.sql
```

The client prompts for the password. Your server must already permit `LOCAL INFILE`; the package does not create users or change server permissions. Stable source/record IDs support repeat imports into these dedicated tables. Review warnings and compare counts with `manifest.json`. This is an explicit export/import workflow, not automatic replication. Your MariaDB version and import configuration were not available for a live test.

Daily `ais-archive/YYYY-MM-DD.jsonl.gz` files keep observations beyond the indexed retention window when archive retention is unlimited. Analyze copies of closed-day files: today's gzip stream remains open until rotation or clean shutdown. Interrupted writes may leave a partial final member; indexed SQLite data is independent. Archives/exports use UTC. Back up appdata and monitor disk space.

## Interpretation and limits

Displayed times are Toronto predictions. AIS crossing evidence does not confirm road gate state. Probabilities and p10/p50/p90 windows use engineering priors; calibration and empirical interval coverage are unknown. Related vessels use probability bounds instead of an independence assumption. Untracked boats, operator decisions and exceptional queues remain outside the model.

Completed AIS transits teach routes and speeds. They cannot teach actual closure lead/duration without bridge observations. Gate timestamps would enable that calibration later. The map labels seed geometry as approximate.

The seasonal guard remains March 15–January 15 inclusive in Toronto time, with explicit season intervals and manual overrides. Off-season collectors sleep while the API, webpage and spring wake scheduler remain active. This is not a live bridge calendar.

The [PSPC bridge page](https://www.canada.ca/en/public-services-procurement/services/infrastructure-buildings/bridges-docks-dams/burlington-bridge.html) describes nominal 5 m lowered clearance, large-vessel on-demand operation, recreational hour/half-hour openings, and typical 5–10 / 30–60 minute durations. The conservative 3 m threshold and lead ranges here are model assumptions.
