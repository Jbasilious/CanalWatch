> Release 1.3.1: use the bundle’s START-HERE.md for installation and current timing behavior. The guide below documents the earlier release.

# Host CanalWatch in SWAG

This package serves the CanalWatch dashboard from **your existing SWAG container** and connects it to your running backend. This release uses the CanalWatch `/v1` API. **Update the backend to 1.3.0 for the new route and speed modelling, all-cargo lift policy, history and closure-range features.** For an existing installation, replace only the webpage files and retain your working NGINX configuration. Your current `canal.basilious.ca` hostname and SSL setup do not need changes for this update.

The browser opens `https://bridge.your-domain.com/`. SWAG serves the HTML, CSS, JavaScript and map code, and forwards the dashboard's `/v1/` requests to CanalWatch. Both use the same HTTPS origin. You do not enter a backend URL or enable CORS in the browser, and no Node.js runtime is needed in SWAG.

## 1. Choose the address

Use a dedicated hostname such as `bridge.your-domain.com`, with DNS pointing to your existing SWAG endpoint and a SWAG certificate covering that hostname. If your existing wildcard certificate covers it, reuse that certificate. Otherwise include the hostname in your normal SWAG certificate configuration before reloading.

This bundle runs at the **root of that hostname**, not under `/canalwatch/` on a shared site. It leaves SWAG's existing default page and other subdomain configurations in place.

SWAG supports static files under `/config/www` and loads subdomain files from `/config/nginx/proxy-confs`. The mapping below follows [LinuxServer's SWAG guide](https://docs.linuxserver.io/general/swag/).

## 2. Copy the webpage into SWAG

Extract `canalwatch-swag-1.3.0.zip` on Unraid and open a terminal inside the extracted `canalwatch-swag-1.3.0` directory. Identify the host path mapped to **`/config`** in your SWAG container; it is often `/mnt/user/appdata/swag`, but use the actual mapping from your Unraid template.

| File or directory in the ZIP | Destination inside SWAG |
| --- | --- |
| `www/canalwatch/index.html` | `/config/www/canalwatch/index.html` |
| `www/canalwatch/static/` | `/config/www/canalwatch/static/` |
| `nginx/proxy-confs/canalwatch.subdomain.conf.sample` | `/config/nginx/proxy-confs/canalwatch.subdomain.conf` after editing |

For the usual appdata mapping, run:

```bash
SWAG_CONFIG=/mnt/user/appdata/swag
mkdir -p "$SWAG_CONFIG/www/canalwatch"
cp -a www/canalwatch/. "$SWAG_CONFIG/www/canalwatch/"
```

The files are static and readable by SWAG; they do not contain an AISStream key or token. For a later frontend update, copy the new `www/canalwatch/` contents over the existing site and refresh the page. Preserve your customized proxy configuration.

## 3. Configure the connection to CanalWatch

Open `nginx/proxy-confs/canalwatch.subdomain.conf.sample` in a text editor. Change these two lines:

```nginx
server_name bridge.your-domain.com;
set $canalwatch_backend http://192.168.1.10:8088;
```

Use your real hostname and the backend address **reachable from the SWAG container**. There is no trailing slash on the backend URL.

| Backend connection | Value for `$canalwatch_backend` |
| --- | --- |
| Via Unraid's LAN IP and published backend port | `http://YOUR-UNRAID-LAN-IP:8088` (adjust the host port if changed) |
| Both containers already share the same user-defined Docker network | `http://canalwatch:8080` (use the actual container name) |

The backend uses **8080 internally**; the original Unraid mapping exposes **8088 on the host**. `localhost` inside SWAG refers to SWAG itself. Docker container names require a shared user-defined network; see [SWAG's Docker networking instructions](https://docs.linuxserver.io/general/swag/#docker-networking). If Unraid network isolation prevents access to its LAN address, use the shared-network option and persist that network choice in your container templates.

After editing, copy the configuration into place. If a file with this exact name already exists, save a copy before replacing it.

```bash
cp nginx/proxy-confs/canalwatch.subdomain.conf.sample \
  "$SWAG_CONFIG/nginx/proxy-confs/canalwatch.subdomain.conf"
```

The final name ends in **`.subdomain.conf`**, without `.sample`. Keep SWAG's existing `default.conf`; its normal include loads this additional server. If you customized that file, retain the top-level `include /config/nginx/proxy-confs/*.subdomain.conf;` line.

The supplied configuration:

- Serves the dashboard and all local assets from SWAG, including the JavaScript MIME type required for `.mjs` modules.
- Forwards `GET /v1/status`, `/v1/map`, `/v1/ports`, `/v1/events` and vessel tracks. Track query strings and the browser's bearer header are preserved.
- Disables proxy buffering and proxy caching for the API so the live stream arrives promptly. The [NGINX proxy buffering documentation](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_buffering) explains this behavior.
- Compresses the dashboard, API JSON and live stream with gzip. With buffering off, nginx flushes the compressor at each event, so updates are not delayed; snapshots shrink about 7x.
- Returns 404 for backend admin/configuration routes and missing assets. Configuration changes remain available directly on your backend.

If your backend requires `READ_TOKEN`, open **Connection** in the dashboard and enter that read token. It stays in that browser tab's session. AISStream and admin credentials stay on the backend. If you want to make read access private, configure a read token there; an unset read token permits anyone who can reach this hostname to read the dashboard data. HTTP Basic authentication also uses the Authorization header, so use the dashboard's read-token method for this configuration rather than layering Basic auth over it.

## 4. Check and reload

Substitute your actual SWAG container name if it is not `swag`:

```bash
docker exec swag nginx -t
```

Only after that reports success:

```bash
docker exec swag nginx -s reload
```

Open **`https://bridge.your-domain.com/`**. The dashboard displays the next predicted lift window, arrival-offset assessment, vessel map and port tabs. During the off-season the page remains available and shows the backend's paused state and wake information.

The basemap uses OpenStreetMap tiles requested by the browser. No Google Maps API key is needed. Tile failures do not stop the vessel and port tables. The dashboard reconnects to the live stream and polls every 30 seconds only while the stream is not delivering; stale or unavailable data is labelled, never presented as confirmation that the bridge is down.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| SWAG welcome page instead of CanalWatch | Confirm the exact `server_name`, enabled `.subdomain.conf` filename, DNS hostname and successful reload. |
| Page has no styling or controls | Check that `static/` is inside `/config/www/canalwatch/`. `/static/model.mjs` must return JavaScript, not HTML or an octet-stream MIME type. |
| Page loads but connection fails with 502 | Check the backend host/port from inside SWAG and the two containers' network reachability. |
| Backend asks for a read token | Enter the backend's `READ_TOKEN` in Connection, not its AISStream or admin key. |
| Works locally but updates stall through another proxy/CDN | Bypass caching and buffering for `/v1/*` in that additional proxy. Keep the supplied SWAG stream settings. |
| Page says setup, stale or off-season | The proxy can be working while the backend has no fresh AIS data or has seasonally paused collection. Read the displayed data-quality reason. |

For a reachability check, use the **same backend URL** you configured above:

```bash
docker exec swag curl -fsS --max-time 5 http://192.168.1.10:8088/health/live
```

Keep the backend's appdata directory and environment settings in place. This frontend installation neither changes them nor starts/stops the backend.

## Validation

The frontend uses the same assets as the backend dashboard. See the release `VALIDATION.md` in the source bundle for checks and limits. The existing SWAG proxy configuration is unchanged in this release; no new proxy paths are required. Keep your working hostname, certificate and Docker network configuration.
