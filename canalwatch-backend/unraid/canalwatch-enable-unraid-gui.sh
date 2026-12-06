#!/bin/bash
# Prepare a Docker Manager template for the confirmed CanalWatch installation.
# Usage: bash canalwatch-enable-unraid-gui.sh [locally-loaded-image-tag]
# The running container is not stopped, removed, renamed, or reconfigured here.
set -euo pipefail
umask 077

cw_name=canalwatch
cw_data=/mnt/user/appdata/canalwatch
cw_templates=/boot/config/plugins/dockerMan/templates-user
cw_template="$cw_templates/my-canalwatch.xml"
cw_backup_name=canalwatch-before-gui

if ! command -v docker >/dev/null || ! test -d /usr/local/emhttp/plugins/dynamix.docker.manager; then
  echo 'Run this script in the Unraid terminal.' >&2
  exit 1
fi
if test "$#" -gt 1; then
  echo 'Usage: bash canalwatch-enable-unraid-gui.sh [locally-loaded-image-tag]' >&2
  exit 1
fi
if docker container inspect "$cw_backup_name" >/dev/null 2>&1; then
  echo 'canalwatch-before-gui already exists. Keep it and resolve the earlier migration before running this again.' >&2
  exit 1
fi
if test "$(docker inspect --format '{{.State.Running}}' "$cw_name")" != true; then
  echo 'Start the existing canalwatch container, then run this script again.' >&2
  exit 1
fi
cw_source_image=$(docker inspect --format '{{.Image}}' "$cw_name")
cw_target_image=${1:-$(docker inspect --format '{{.Config.Image}}' "$cw_name")}
if ! docker image inspect "$cw_target_image" >/dev/null 2>&1; then
  echo "Image $cw_target_image is not loaded. Load its archive with docker load first." >&2
  exit 1
fi
if ! test -d "$cw_data"; then
  echo 'Expected appdata folder is missing; no template was changed.' >&2
  exit 1
fi

cw_temp=$(mktemp -d /tmp/canalwatch-gui.XXXXXX)
trap 'rm -rf -- "$cw_temp"' EXIT
docker inspect "$cw_name" "$cw_source_image" > "$cw_temp/inspect.json"

# Use Python already installed in the running backend; no Unraid package install.
# Inspection data and generated XML contain credentials and stay on this server.
cw_generator=$(cat <<'PY'
import json
import shlex
import sys
from decimal import Decimal
from xml.etree import ElementTree as ET

def require(condition, message):
    if not condition:
        raise SystemExit(message + '; no template was changed.')

records = json.load(sys.stdin)
require(len(records) == 2, 'Expected container and source image inspection')
c, image = records
h, config = c['HostConfig'], c['Config']
base = image['Config']
require(c['Name'] == '/canalwatch', 'Container name differs')
require(h['NetworkMode'] == 'bridge', 'Network differs from the confirmed bridge network')
require(set(c.get('NetworkSettings', {}).get('Networks', {})) == {'bridge'}, 'Additional Docker networks need a custom template')
require(h['PortBindings'] == {'8080/tcp': [{'HostIp': '', 'HostPort': '8088'}]}, 'Port mapping differs from the confirmed 8088:8080 mapping')
mounts = c['Mounts']
require(len(mounts) == 1 and mounts[0].get('Type') == 'bind'
        and mounts[0].get('Source') == '/mnt/user/appdata/canalwatch'
        and mounts[0].get('Destination') == '/data'
        and mounts[0].get('RW') is True
        and mounts[0].get('Propagation', 'rprivate') == 'rprivate', 'Appdata mount differs from the confirmed configuration')
require(config.get('Cmd') == base.get('Cmd') and config.get('Entrypoint') == base.get('Entrypoint'), 'A custom startup command needs a custom template')
require(config.get('WorkingDir') == base.get('WorkingDir'), 'A custom working directory needs a custom template')
require(config.get('Healthcheck') == base.get('Healthcheck'), 'A custom health check needs a custom template')
require(config.get('StopSignal') == base.get('StopSignal'), 'A custom stop signal needs a custom template')
labels = config.get('Labels') or {}
require(not labels.get('com.docker.compose.project'), 'This container is controlled by Docker Compose')
require(labels.get('net.unraid.docker.managed', '') in ('', 'dockerman'), 'Another manager owns this container')
for field in ('Devices', 'DeviceRequests', 'DeviceCgroupRules', 'VolumesFrom', 'Links', 'Binds', 'Mounts'):
    if field == 'Binds':
        # The bind itself is validated above from Docker's resolved mount list.
        continue
    if field == 'Mounts':
        continue
    require(not h.get(field), 'Unsupported custom setting: ' + field)
for field in ('PidMode', 'UTSMode', 'CgroupParent', 'UsernsMode', 'ContainerIDFile', 'Ulimits', 'StorageOpt', 'Sysctls', 'MaskedPaths', 'ReadonlyPaths'):
    if field in ('MaskedPaths', 'ReadonlyPaths'):
        continue  # Docker's normal default lists are applied again by Docker.
    require(not h.get(field), 'Unsupported custom setting: ' + field)
require(not h.get('AutoRemove'), 'Auto-remove is enabled')
require(not h.get('PublishAllPorts'), 'Publish-all-ports is enabled')
require(h.get('IpcMode', 'private') in ('', 'private'), 'Custom IPC mode needs a custom template')

root = ET.Element('Container', version='2')
def field(name, value=''):
    ET.SubElement(root, name).text = str(value)

field('Name', 'canalwatch')
field('Repository', sys.argv[1])
field('Registry')
field('Network', 'bridge')
field('Privileged', str(bool(h.get('Privileged'))).lower())
field('Overview', 'Burlington Canal Lift Bridge estimates. Existing appdata, port and environment imported from the running container.')
field('Category', 'Network:Other')
field('WebUI', 'http://[IP]:[PORT:8080]/')
field('Shell', 'sh')
field('TemplateURL')
field('Icon')

extra = []
def option(flag, value):
    extra.extend([flag, str(value)])

if config.get('User'):
    option('--user', config['User'])
if h.get('ReadonlyRootfs'):
    extra.append('--read-only')
if h.get('Init'):
    extra.append('--init')
restart = h.get('RestartPolicy') or {}
policy = restart.get('Name') or 'no'
if policy == 'on-failure' and restart.get('MaximumRetryCount'):
    policy += ':' + str(restart['MaximumRetryCount'])
option('--restart', policy)
for key, flag in [('Memory', '--memory'), ('MemorySwap', '--memory-swap'), ('MemoryReservation', '--memory-reservation'), ('CpuShares', '--cpu-shares'), ('CpuPeriod', '--cpu-period'), ('CpuQuota', '--cpu-quota'), ('ShmSize', '--shm-size')]:
    if h.get(key):
        option(flag, h[key])
if h.get('NanoCpus'):
    option('--cpus', Decimal(h['NanoCpus']) / Decimal(1_000_000_000))
if h.get('CpusetCpus'):
    option('--cpuset-cpus', h['CpusetCpus'])
if h.get('CpusetMems'):
    option('--cpuset-mems', h['CpusetMems'])
if h.get('PidsLimit') is not None:
    option('--pids-limit', h['PidsLimit'])
for path, options in (h.get('Tmpfs') or {}).items():
    option('--tmpfs', path + (':' + options if options else ''))
for key, flag in [('CapAdd', '--cap-add'), ('CapDrop', '--cap-drop'), ('SecurityOpt', '--security-opt'), ('Dns', '--dns'), ('DnsOptions', '--dns-option'), ('DnsSearch', '--dns-search'), ('ExtraHosts', '--add-host'), ('GroupAdd', '--group-add')]:
    for value in h.get(key) or []:
        option(flag, value)
log = h.get('LogConfig') or {}
if log.get('Type'):
    option('--log-driver', log['Type'])
for key, value in (log.get('Config') or {}).items():
    option('--log-opt', key + '=' + value)
base_labels = base.get('Labels') or {}
for key, value in labels.items():
    if not key.startswith('net.unraid.docker.') and base_labels.get(key) != value:
        option('--label', key + '=' + value)
field('ExtraParams', shlex.join(extra))

def setting(name, target, value, kind, mode='', mask=False):
    node = ET.SubElement(root, 'Config', Name=name, Target=target, Default='', Mode=mode,
                         Description=name, Type=kind, Display='always', Required='false',
                         Mask=str(mask).lower())
    node.text = value

setting('Web API', '8080', '8088', 'Port', 'tcp')
setting('Appdata', '/data', '/mnt/user/appdata/canalwatch', 'Path', 'rw')
def environment(items):
    return dict(item.split('=', 1) for item in items or [])

current_env, base_env = environment(config.get('Env')), environment(base.get('Env'))
application_keys = {'AISSTREAM_API_KEY', 'AISSTREAM_API_KEY_FILE', 'ADMIN_TOKEN', 'ADMIN_TOKEN_FILE',
                    'READ_TOKEN', 'READ_TOKEN_FILE', 'CORS_ORIGINS', 'TZ', 'DATA_DIR'}
for key, value in current_env.items():
    # Keep overrides and application settings; let a future image supply its own defaults.
    if key in application_keys or base_env.get(key) != value:
        require(all(ord(ch) >= 32 or ch in '\t\n\r' for ch in value), 'Environment contains unsupported XML control characters')
        setting(key, key, value, 'Variable', mask=any(word in key.upper() for word in ('KEY', 'TOKEN', 'SECRET', 'PASSWORD')))

ET.indent(root, space='  ')
print(ET.tostring(root, encoding='unicode', xml_declaration=True))
PY
)
docker exec -i "$cw_name" python -c "$cw_generator" "$cw_target_image" \
  < "$cw_temp/inspect.json" > "$cw_temp/my-canalwatch.xml"

cw_backup=$(mktemp -d "$cw_data/unraid-gui-backup.XXXXXX")
cp "$cw_temp/inspect.json" "$cw_backup/inspect.json"
if test -f "$cw_template"; then
  cp "$cw_template" "$cw_backup/previous-template.xml"
fi
mkdir -p "$cw_templates"
cp "$cw_temp/my-canalwatch.xml" "$cw_template"
cp "$cw_temp/my-canalwatch.xml" "$cw_backup/generated-template.xml"
echo "Prepared template: $cw_template"
echo "Private configuration backup: $cw_backup"
echo "Repository selected: $cw_target_image"
echo 'Your existing container is still running.'
echo
echo 'Next, run: docker stop --time 30 canalwatch && docker rename canalwatch canalwatch-before-gui'
echo 'Then: Docker > Add Container > Template: canalwatch > Apply.'
echo 'Keep the old container stopped. Enable Auto-Start for the new canalwatch container.'
