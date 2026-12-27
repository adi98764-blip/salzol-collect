#!/usr/bin/env bash
# סל זול - prepares a fresh Ubuntu 24.04 server in Israel to do the whole daily job by itself: collect the prices,
# build the site, push it to site-live. No GitHub Actions. Run once, as root (again after a change in server/):
#   curl -fsSL https://raw.githubusercontent.com/adi98764-blip/salzol-collect/main/server/install.sh -o install.sh && sudo bash install.sh
# It does NOT start anything: no chain is reached until someone runs "salzol on" (or "salzol run").
# The key to GitHub is made here and never leaves the server; only its public half is shown, to paste in GitHub.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
H=/srv/salzol; LIB=/usr/local/lib/salzol
COLLECT=https://github.com/adi98764-blip/salzol-collect.git
API=https://api.github.com/repos/adi98764-blip/salzol-collect
say() { echo; echo "== $*"; }

say "programs"
timedatectl set-timezone Asia/Jerusalem || true
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q git python3-venv nodejs curl openssh-client ufw unattended-upgrades

say "memory"   # the heaviest step needs about 1 GB
if [ ! -f /swapfile ] && [ "$(swapon --show --noheadings | wc -l)" = 0 ]; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap -q /swapfile && swapon /swapfile && echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

say "firewall: nothing on this server listens to the internet except SSH, and 'salzol on' closes that too"
ufw default deny incoming; ufw default allow outgoing
systemctl is-enabled -q salzol.timer 2>/dev/null || ufw limit OpenSSH
ufw --force enable
# security updates install themselves; a restart, when needed, is at 03:30 (no collection then)
echo 'Unattended-Upgrade::Automatic-Reboot "true"; Unattended-Upgrade::Automatic-Reboot-Time "03:30";' > /etc/apt/apt.conf.d/52salzol-reboot

say "two users: one collects and builds, the other holds the GitHub key and only pushes"
for u in salzol-work salzol-push; do id "$u" >/dev/null 2>&1 || useradd --system --no-create-home --home-dir "$H" --shell /usr/sbin/nologin "$u"; done
install -d -m 755 "$H" "$LIB"
install -d -m 755 -o salzol-work -g salzol-work "$H/work"
install -d -m 755 -o salzol-push -g salzol-push "$H/site"
install -d -m 700 -o salzol-push -g salzol-push "$H/push" "$H/push/.ssh"
work() { (cd "$H/work" && HOME="$H/work" runuser -u salzol-work -- "$@"); }

say "the collector's code"
if [ -d "$H/work/collect/.git" ]; then
  work git -C collect fetch -q --depth 1 origin main; work git -C collect reset -q --hard FETCH_HEAD
else
  work git clone -q --depth 1 "$COLLECT" collect
fi
# These run as root or next to the key: fixed copies, replaced only by running install.sh again. They come from a
# separate download that salzol-work cannot touch.
mine=$(mktemp -d); trap 'rm -rf "$mine"' EXIT
git clone -q --depth 1 "$COLLECT" "$mine/collect"
install -m 755 "$mine/collect/server/salzol" /usr/local/sbin/salzol
install -m 644 "$mine/collect/server/publish.py" "$LIB/publish.py"
[ -d "$H/venv" ] || python3 -m venv "$H/venv"
"$H/venv/bin/pip" install -q --require-hashes -r "$mine/collect/server/requirements.lock"

say "daily timer (off)"
# The collection gives way to everything else on the server, and cannot take all of its memory (1.8 GB is what the full run was tested with)
cat > /etc/systemd/system/salzol.slice <<'U'
[Unit]
Description=Salzol daily collection, behind every other service
[Slice]
CPUWeight=20
IOWeight=20
MemoryMax=1800M
U
cat > /etc/systemd/system/salzol.service <<'U'
[Unit]
Description=Salzol daily prices: collect, build, publish
Wants=network-online.target
After=network-online.target
[Service]
Type=oneshot
Slice=salzol.slice
ExecStart=/usr/local/sbin/salzol scheduled
TimeoutStartSec=8h
Nice=10
ProtectSystem=strict
ReadWritePaths=/srv/salzol /run
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
NoNewPrivileges=yes
RestrictSUIDSGID=yes
U
# Some chains (Osher Ad, Good Pharm) publish their full files only in the morning. 12:30 is a second chance: it stops
# at once when the morning's run already published.
cat > /etc/systemd/system/salzol.timer <<'U'
[Unit]
Description=Salzol daily prices, 07:47 Israel time
[Timer]
OnCalendar=*-*-* 07:47:00 Asia/Jerusalem
OnCalendar=*-*-* 12:30:00 Asia/Jerusalem
[Install]
WantedBy=timers.target
U
systemctl daemon-reload

say "GitHub key"
K=$H/push/.ssh/id_ed25519
[ -f "$K" ] || runuser -u salzol-push -- ssh-keygen -q -t ed25519 -N '' -C salzol-server -f "$K"
# GitHub's own server keys, over HTTPS, so the first connection cannot be intercepted
curl -fsS https://api.github.com/meta | python3 -c 'import json,sys; print("\n".join("github.com "+k for k in json.load(sys.stdin)["ssh_keys"]))' > "$H/push/.ssh/known_hosts"
while true; do
  rc=0; (cd "$H" && runuser -u salzol-push -- /usr/bin/python3 "$LIB/publish.py" fetch) || rc=$?
  [ "$rc" != 0 ] || break
  [ "$rc" != 3 ] || { echo "The key works. The branch named above has to be made in salzol-prices first; then run install.sh again."; exit 1; }
  echo
  echo "Paste this line in GitHub: https://github.com/adi98764-blip/salzol-prices/settings/keys/new"
  echo "Title: salzol-server. Tick 'Allow write access'. Then press Add key."
  echo
  cat "$K.pub"
  echo
  [ -r /dev/tty ] || { echo "then run install.sh again"; exit 1; }
  read -r -p "When it is saved in GitHub, press Enter here " _ < /dev/tty
done

DATA=$H/work/data
if [ ! -s "$DATA/salzol.db" ]; then
  say "the prices collected so far (from our own GitHub release, about 1 GB)"
  work mkdir -p "$DATA"; parts=$(mktemp)
  curl -fsS "$API/releases/tags/history" | python3 -c '
import json, re, sys
a = {x["name"]: x["browser_download_url"] for x in json.load(sys.stdin)["assets"]}
p = sorted(n for n in a if re.fullmatch(r"salzol-\d{8,12}\.db\.gz\.part-\d\d", n))
last = p[-1].split(".part-")[0]
print("\n".join(a[n] for n in p if n.startswith(last + ".part-")))' > "$parts"
  while read -r u; do curl -fsSL --retry 4 "$u"; done < "$parts" | gunzip | work tee "$DATA/salzol.db.new" > /dev/null
  work mv "$DATA/salzol.db.new" "$DATA/salzol.db"; rm -f "$parts"
fi

echo
echo "Ready, and OFF: nothing is collected or published yet."
echo "  salzol test   checks everything with the prices already here, publishes nothing"
echo "  salzol on     starts the daily collection"
