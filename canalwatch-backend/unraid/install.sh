#!/bin/bash
set -euo pipefail

# Run from the Unraid terminal. This installs a new container; it never replaces one.
image_file="${1:-canalwatch-1.3.0-linux-amd64.tar.gz}"
canalwatch_data_dir="${CANALWATCH_DATA_DIR:-/mnt/user/appdata/canalwatch}"
canalwatch_port="${CANALWATCH_PORT:-8088}"
command -v docker >/dev/null || { echo 'Docker is required.' >&2; exit 1; }
test -f "$image_file" || { echo "Image archive not found: $image_file" >&2; exit 1; }
if docker container inspect canalwatch >/dev/null 2>&1; then
  echo 'A canalwatch container already exists. See README.md for updating it.' >&2
  exit 1
fi
mkdir -p "$canalwatch_data_dir"
chown 99:100 "$canalwatch_data_dir"
env_file="$canalwatch_data_dir/canalwatch.env"
if ! test -f "$env_file"; then
  command -v openssl >/dev/null || { echo 'OpenSSL is needed to generate an admin token.' >&2; exit 1; }
  read -r -s -p 'AISStream API key: ' canalwatch_ais_key
  echo
  test -n "$canalwatch_ais_key" || { echo 'A key is required.' >&2; exit 1; }
  umask 077
  {
    printf 'AISSTREAM_API_KEY=%s\n' "$canalwatch_ais_key"
    printf 'ADMIN_TOKEN=%s\n' "$(openssl rand -hex 32)"
    printf 'READ_TOKEN=\nCORS_ORIGINS=\n'
  } > "$env_file"
  unset canalwatch_ais_key
fi
docker load -i "$image_file"
docker run -d --name canalwatch --restart unless-stopped --init \
  --user 99:100 --read-only --tmpfs /tmp:rw,noexec,nosuid,size=16m \
  --cap-drop ALL --security-opt no-new-privileges:true --memory 256m --cpus 1 \
  --log-opt max-size=5m --log-opt max-file=3 \
  --env-file "$env_file" -p "$canalwatch_port:8080" \
  -v "$canalwatch_data_dir:/data" canalwatch:1.3.0
echo "CanalWatch installed. Open http://YOUR-UNRAID-IP:$canalwatch_port/"
echo "Persistent settings: $canalwatch_data_dir/settings.json"
echo "Admin token is stored in $env_file. Keep this file private."
