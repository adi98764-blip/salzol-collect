#!/usr/bin/env bash
# סל זול - sets up the Israeli server as a small private proxy for the nightly and hourly price collection.
# Run once, as root, on a fresh Ubuntu 24.04 server located in Israel:
#   curl -fsSL https://raw.githubusercontent.com/adi98764-blip/salzol-collect/main/server/install.sh | sudo bash
# It prints one line, IL_PROXY=http://..., to save as a secret in GitHub (salzol-collect > Settings > Secrets).
# The heavy work stays on GitHub's free runners; this server only passes the chains' files through an Israeli address.
set -euo pipefail
PORT=${PORT:-$(shuf -i 20000-60000 -n 1)}
USER_NAME=salzol
PASS=$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 28)

timedatectl set-timezone Asia/Jerusalem || true
apt-get update -q
DEBIAN_FRONTEND=noninteractive apt-get install -y -q tinyproxy ufw unattended-upgrades curl

# Only the portals of the 7 chains that block addresses abroad (and file storage they may redirect to) can be
# reached through this proxy, so a leaked password cannot turn it into an open proxy. If a chain fails with
# "Filtered" in /var/log/tinyproxy/tinyproxy.log, add its file host here and run: systemctl restart tinyproxy
cat > /etc/tinyproxy/filter <<'F'
(^|\.)carrefour\.co\.il$
(^|\.)super-pharm\.co\.il$
(^|\.)hazi-hinam\.co\.il$
(^|\.)laibcatalog\.co\.il$
^141\.226\.203\.152$
(^|\.)blob\.core\.windows\.net$
(^|\.)amazonaws\.com$
F

cat > /etc/tinyproxy/tinyproxy.conf <<C
User tinyproxy
Group tinyproxy
Port $PORT
Timeout 600
DefaultErrorFile "/usr/share/tinyproxy/default.html"
LogFile "/var/log/tinyproxy/tinyproxy.log"
LogLevel Connect
PidFile "/run/tinyproxy/tinyproxy.pid"
MaxClients 40
BasicAuth $USER_NAME $PASS
DisableViaHeader Yes
Filter "/etc/tinyproxy/filter"
FilterType ere
FilterDefaultDeny Yes
FilterURLs Off
ConnectPort 443
C
systemctl enable --now tinyproxy
systemctl restart tinyproxy

ufw allow OpenSSH
ufw allow "$PORT"/tcp
ufw --force enable

# security updates install themselves; the server restarts at 03:30 when an update needs it (no collection then)
echo 'Unattended-Upgrade::Automatic-Reboot "true"; Unattended-Upgrade::Automatic-Reboot-Time "03:30";' > /etc/apt/apt.conf.d/52salzol-reboot

IP=$(curl -fsS https://api.ipify.org || hostname -I | awk '{print $1}')
echo
echo "Done. Save this line as the GitHub secret IL_PROXY in adi98764-blip/salzol-collect:"
echo "http://$USER_NAME:$PASS@$IP:$PORT"
