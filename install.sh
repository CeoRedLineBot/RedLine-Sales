#!/usr/bin/env bash
set -euo pipefail
red=$'\033[1;31m'; green=$'\033[1;32m'; cyan=$'\033[1;36m'; reset=$'\033[0m'
[[ $EUID -eq 0 ]] || { echo 'Run as root.'; exit 1; }
HERE=$(cd -- "$(dirname -- "$0")" && pwd)
printf '%s\n' "${red}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${reset}" "${red}     R E D L I N E   S A L E S${reset}" "${cyan}  v0.2.4 • Reseller storefront • Bot • Web Admin${reset}" '  Telegram: https://t.me/RedLinePanel' "${red}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${reset}"
command -v systemctl >/dev/null
command -v openssl >/dev/null || { apt-get update && apt-get install -y openssl; }
if ! /usr/bin/python3 -c 'import bs4' 2>/dev/null; then
  printf '%s\n' "${cyan}[01] Installing Python dependencies${reset}"
  apt-get update && apt-get install -y python3 python3-bs4
fi
/usr/bin/python3 -c 'import sys; assert sys.version_info >= (3,9)'
if systemctl is-active --quiet redline-sales.service; then echo 'Stop redline-sales before reinstalling: redline-sales stop'; exit 1; fi
id redline-sales-bot >/dev/null 2>&1 || useradd --system --user-group --home-dir /var/lib/redline-sales --shell /usr/sbin/nologin redline-sales-bot
install -d -m 755 /opt/redline-sales/static
install -m 644 "$HERE/app.py" "$HERE/panel_adapter.py" "$HERE/web_access.py" "$HERE/catalog.py" "$HERE/catalog_web.py" "$HERE/sales_plus.py" "$HERE/receipt_plus.py" "$HERE/plus_web.py" "$HERE/store_tools.py" "$HERE/tools_web.py" /opt/redline-sales/
install -m 644 "$HERE/static/logo.svg" "$HERE/static/style.css" /opt/redline-sales/static/
install -d -m 700 -o redline-sales-bot -g redline-sales-bot /var/lib/redline-sales
cat > /etc/systemd/system/redline-sales.service <<'UNIT'
[Unit]
Description=RedLine Sales - Telegram reseller storefront and web admin
After=network-online.target
Wants=network-online.target
[Service]
User=redline-sales-bot
Group=redline-sales-bot
WorkingDirectory=/opt/redline-sales
ExecStart=/usr/bin/python3 /opt/redline-sales/app.py run
Restart=on-failure
RestartSec=5
UMask=0077
Environment=PYTHONDONTWRITEBYTECODE=1
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/redline-sales
[Install]
WantedBy=multi-user.target
UNIT
install -m 755 "$HERE/redline-sales" /usr/local/bin/redline-sales
systemctl daemon-reload
printf '%s\n' "${green}[OK] Installed standalone sales project. Original panel unchanged.${reset}" "${cyan}Next: redline-sales configure${reset}" 'Then: redline-sales authorize; redline-sales check; redline-sales start' 'Web: redline-sales info'
