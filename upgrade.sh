#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ $EUID -eq 0 ]] || { echo 'Run as root.'; exit 1; }
HERE=$(cd -- "$(dirname -- "$0")" && pwd)
# A failed first install may leave app.py behind before the service is installed.
if [[ ! -f /opt/redline-sales/app.py ]] ||
   [[ ! -f /etc/systemd/system/redline-sales.service && ! -x /usr/local/bin/redline-sales ]]; then
  exec bash "$HERE/install.sh"
fi
backup=$(mktemp -d /root/redline-sales-upgrade-XXXXXXXX)
old_running=0
old_enabled=0
if systemctl is-active --quiet redline-sales.service; then old_running=1; fi
if systemctl is-enabled --quiet redline-sales.service; then old_enabled=1; fi
echo "[01/04] Stopping sales bot only (main panel is not touched)"
systemctl stop redline-sales.service
echo "[02/04] Backup: $backup"
cp -a /opt/redline-sales "$backup/code"
if [[ -f /etc/systemd/system/redline-sales.service ]]; then cp -a /etc/systemd/system/redline-sales.service "$backup/service"; fi
if [[ -f /usr/local/bin/redline-sales ]]; then cp -a /usr/local/bin/redline-sales "$backup/launcher"; fi
# Stop first; back up the entire service state including TLS, cookie sessions and SQLite.
if [[ -d /var/lib/redline-sales ]]; then cp -a /var/lib/redline-sales "$backup/data"; fi
restore_code() {
  echo "Upgrade interrupted; restoring previous code from $backup"
  systemctl stop redline-sales.service || true
  cp -a "$backup/code/." /opt/redline-sales/
  if [[ -f "$backup/service" ]]; then cp -a "$backup/service" /etc/systemd/system/redline-sales.service; fi
  if [[ -f "$backup/launcher" ]]; then cp -a "$backup/launcher" /usr/local/bin/redline-sales; fi
  systemctl daemon-reload
  if [[ $old_enabled == 1 ]]; then systemctl enable redline-sales.service >/dev/null; fi
  if [[ $old_running == 1 ]]; then systemctl start redline-sales.service || true; fi
}
echo "[03/04] Installing v0.2.4 code"
if ! bash "$HERE/install.sh"; then
  restore_code
  exit 1
fi
echo "[04/04] Applying additive DB migration and starting service"
if ! runuser -u redline-sales-bot -- /usr/bin/python3 -c 'import sys; sys.path.insert(0,"/opt/redline-sales"); from app import Store,ROOT; Store(ROOT/"sales.sqlite3")'; then
  restore_code
  exit 1
fi
if [[ $old_enabled == 1 ]]; then systemctl enable redline-sales.service >/dev/null; fi
if [[ $old_running == 1 ]]; then
  if ! systemctl start redline-sales.service; then
    restore_code
    exit 1
  fi
  started_pid=$(systemctl show -p MainPID --value redline-sales.service)
  sleep 6
  if [[ "$started_pid" == 0 ]] || ! systemctl is-active --quiet redline-sales.service ||
     [[ "$(systemctl show -p MainPID --value redline-sales.service)" != "$started_pid" ]]; then
    echo "Service did not stay active. Backup: $backup"
    restore_code
    exit 1
  fi
else
  echo 'Service was stopped before upgrade; use redline-sales start when ready.'
fi
echo "[OK] RedLineSales v0.2.4 installed. Existing configuration and database preserved."
echo "Full backup: $backup"
echo "Web address: redline-sales info"
