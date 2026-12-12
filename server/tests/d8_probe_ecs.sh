#!/usr/bin/env bash
set -eu

bundle="$(cd -- "$(dirname -- "$0")" && pwd -P)"
site="${AGENTGUARD_D8_SITE:?Set AGENTGUARD_D8_SITE to the test Hub hostname}"
[[ "$site" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ && "$site" != *..* ]] || exit 2
release="${AGENTGUARD_D8_RELEASE:-/opt/agentguard-hub/server}"
nginx=/www/server/nginx/sbin/nginx
extension="/www/server/panel/vhost/nginx/extension/$site"
snippet="$extension/agentguard-d8-probe.conf"
unit=agentguard-d8-probe

if [[ "${1:-}" == stop ]]; then
  if [[ -f "$snippet" ]]; then
    grep -Fxq '# AgentGuard isolated D8 test' "$snippet"
    mv -- "$snippet" "$bundle/agentguard-d8-probe.disabled"
    "$nginx" -t
    "$nginx" -s reload
  fi
  systemctl stop "$unit" || :
  printf '%s\n' D8_ENTRY_REMOVED
  exit
fi

[[ -f "$bundle/token.env" && -f "$bundle/d8_probe_hub.py" ]]
[[ -f "$release/app/hub.py" ]]
grep -Fq "include $extension/*.conf;" "/www/server/panel/vhost/nginx/$site.conf"
[[ ! -e "$snippet" ]] || { printf '%s\n' 'D8 snippet already exists. Run this script with stop first.' >&2; exit 1; }
chmod 0600 "$bundle/token.env"
"$nginx" -t

stage="$(mktemp -d /var/tmp/agentguard-d8.XXXXXX)"
chmod 0755 "$stage"
install -m 0644 "$bundle/d8_probe_hub.py" "$stage/d8_probe_hub.py"
systemd-run --unit="$unit" --collect -p User=agentguard-hub -p Group=agentguard-hub \
  -p "WorkingDirectory=$stage" -p "EnvironmentFile=$bundle/token.env" -p RuntimeMaxSec=20min \
  --setenv="PYTHONPATH=$release" /opt/agentguard-hub/.venv/bin/python -m uvicorn d8_probe_hub:app \
  --host 127.0.0.1 --port 18192 --workers 1 --log-level warning --no-access-log

if ! (
  umask 022
  set -C
  cat > "$snippet" <<'NGINX'
# AgentGuard isolated D8 test
location ^~ /__agentguard_d8/ {
    proxy_pass http://127.0.0.1:18192/;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    access_log off;
}
NGINX
); then
  systemctl stop "$unit" || :
  exit 1
fi
if ! "$nginx" -t || ! "$nginx" -s reload; then
  mv -- "$snippet" "$bundle/agentguard-d8-probe.disabled"
  systemctl stop "$unit" || :
  exit 1
fi

for _ in {1..8}; do
  status="$(curl -s --max-time 3 -o /dev/null -w '%{http_code}' \
    "https://$site/__agentguard_d8/health" || :)"
  if [[ "$status" == 401 ]] && systemctl is-active --quiet "$unit"; then
    printf '%s\n' D8_ENDPOINT_READY
    exit
  fi
  sleep 1
done
journalctl -u "$unit" -n 20 --no-pager
exit 1
