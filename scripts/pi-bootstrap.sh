#!/usr/bin/env bash
# One-shot PiVault setup, run directly on the Pi (the no-Ansible path; deploy/SETUP.md).
# Puts everything on the microSD card (sdcard mode); scripts/migrate-to-pool.sh moves the data
# to the SSDs later.
#
# Usage (as the user you created in Raspberry Pi Imager; Raspberry Pi OS Lite 64-bit, Trixie or
# Bookworm):
#   sudo apt-get install -y git
#   sudo git clone https://github.com/<you>/pivault.git /opt/pivault
#   sudo /opt/pivault/scripts/pi-bootstrap.sh
#
# Safe to run again: every step checks first and skips what is already done. Existing secrets
# in deploy/.env are never replaced.
#
# What it does:
#   1. apt: Docker Engine + Compose plugin (Docker's repo), Tailscale (Tailscale's repo),
#      git, smartmontools, rsync, jq, openssl, python3-venv, ufw; enables the memory cgroup
#   2. group `pivault` (gid 1500), /opt/pivault owned by root (it holds scripts root runs; a
#      token in the clone URL is moved to root's git credential store), data dirs under
#      /srv/pivault
#   3. deploy/.env: random POSTGRES_PASSWORD and PIVAULT_JWT_SECRET (openssl), asks for the
#      admin email and password
#   4. pi-agent: root-owned venv, systemd unit + drop-in (PIVAULT_AGENT_SOCKET_GID), started
#   5. nightly backup timer (scripts/backup.sh; only a database dump until restic is set up)
#   6. `tailscale up` (prints a login link the first time), PIVAULT_HOST from MagicDNS,
#      PIVAULT_BIND_ADDR = the Pi's Tailscale IPv4 (port 443 stays off the LAN; Docker-published
#      ports bypass ufw), net.ipv4.ip_nonlocal_bind=1 so Caddy starts even before tailscaled
#      has its address after a reboot
#   7. ufw: SSH and mDNS from the LAN, everything on tailscale0, deny other incoming
#   8. docker compose up -d --build, waits for health, prints https://<host>.<tailnet>.ts.net
#
# Environment (all optional, for unattended runs):
#   PIVAULT_ADMIN_EMAIL, PIVAULT_ADMIN_PASSWORD   skip the questions
#   TS_AUTHKEY             Tailscale auth key instead of the interactive login link
#   PIVAULT_TAILSCALE_SSH  1 = also enable Tailscale SSH (needed by the release deploy job)
#   PIVAULT_REPO_URL       clone from here when the script is not already in /opt/pivault
#   PIVAULT_LAN_CIDR       network allowed to SSH in (default: the network of the default route)
#   PIVAULT_UFW            0 = leave the firewall alone
#   HEALTH_TIMEOUT         seconds to wait for the stack (default 900: the first build is slow)
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source-path=SCRIPTDIR source=lib.sh
. "$SCRIPT_DIR/lib.sh"

PIVAULT_DIR=/opt/pivault
SD_ROOT=/srv/pivault
AGENT_GID=1500
APP_UID=1000 # the `pivault` user inside the backend image
HEALTH_TIMEOUT=${HEALTH_TIMEOUT:-900}
REBOOT_NEEDED=0

step() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
note() { printf '    %s\n' "$*"; }

[ "${1:-}" != "-h" ] && [ "${1:-}" != "--help" ] || { sed -n '2,43p' "$0" | sed 's/^# \{0,1\}//'; exit 0; }
need_root
LOGIN_USER=${SUDO_USER:-}
[ -n "$LOGIN_USER" ] && [ "$LOGIN_USER" != root ] ||
  die "run this with sudo from your normal user (the one you created in Raspberry Pi Imager)"
. /etc/os-release
CODENAME=${VERSION_CODENAME:-bookworm}
ARCH=$(dpkg --print-architecture)
# Docker's and Tailscale's Debian repositories both carry bookworm (12) and trixie (13).
case "$CODENAME" in
  bookworm | trixie) ;;
  *) note "WARNING: untested release '$CODENAME' (expected trixie or bookworm); continuing" ;;
esac
[ "$ARCH" = arm64 ] || note "WARNING: architecture $ARCH; PiVault is built for 64-bit (arm64)"
export DEBIAN_FRONTEND=noninteractive

# ---- 1. packages ---------------------------------------------------------------------------
step "Installing packages"
apt-get update -qq
apt-get install -y -qq ca-certificates curl git gnupg jq openssl python3-venv rsync smartmontools ufw >/dev/null
install -d -m 0755 /etc/apt/keyrings

if ! command -v docker >/dev/null 2>&1; then
  note "adding Docker's apt repository"
  curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  chmod 0644 /etc/apt/keyrings/docker.asc
  echo "deb [arch=$ARCH signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $CODENAME stable" \
    >/etc/apt/sources.list.d/docker.list
  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin >/dev/null
fi
systemctl enable --now docker >/dev/null 2>&1
if ! id -nG "$LOGIN_USER" | tr ' ' '\n' | grep -qx docker; then
  usermod -aG docker "$LOGIN_USER"
  note "added $LOGIN_USER to the docker group (log out and back in to use docker without sudo)"
fi
note "$(docker --version)"

if ! command -v tailscale >/dev/null 2>&1; then
  note "adding Tailscale's apt repository"
  curl -fsSL "https://pkgs.tailscale.com/stable/debian/$CODENAME.noarmor.gpg" \
    -o /usr/share/keyrings/tailscale-archive-keyring.gpg
  echo "deb [signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg] https://pkgs.tailscale.com/stable/debian $CODENAME main" \
    >/etc/apt/sources.list.d/tailscale.list
  apt-get update -qq
  apt-get install -y -qq tailscale >/dev/null
fi
systemctl enable --now tailscaled >/dev/null 2>&1
note "tailscale $(tailscale version | head -n 1)"

# Raspberry Pi OS boots with the memory cgroup off, which silently disables the memory limits
# in docker-compose.yml. cmdline.txt is one line.
CMDLINE=/boot/firmware/cmdline.txt
if [ -f "$CMDLINE" ] && ! grep -qw 'cgroup_enable=memory' "$CMDLINE"; then
  sed -i '1 s/$/ cgroup_enable=memory cgroup_memory=1/' "$CMDLINE"
  REBOOT_NEEDED=1
  note "enabled the memory cgroup in $CMDLINE (takes effect after a reboot)"
fi

# ---- 2. group, checkout, directories --------------------------------------------------------
step "Group, checkout and data directories"
if getent group pivault >/dev/null; then
  [ "$(getent group pivault | cut -d: -f3)" = "$AGENT_GID" ] ||
    die "group pivault exists with a gid other than $AGENT_GID; fix it (groupmod -g $AGENT_GID pivault) and re-run"
elif getent group "$AGENT_GID" >/dev/null; then
  die "gid $AGENT_GID is already used by group $(getent group "$AGENT_GID" | cut -d: -f1)"
else
  groupadd --system --gid "$AGENT_GID" pivault
  note "created group pivault (gid $AGENT_GID)"
fi

if [ ! -d "$PIVAULT_DIR/.git" ]; then
  repo_url=${PIVAULT_REPO_URL:-$(git -C "$SCRIPT_DIR/.." config --get remote.origin.url 2>/dev/null || true)}
  [ -n "$repo_url" ] || die "set PIVAULT_REPO_URL to your repository URL"
  note "cloning ${repo_url/\/\/*@/\/\/***@} to $PIVAULT_DIR"
  git clone --quiet "$repo_url" "$PIVAULT_DIR"
fi
GIT=(git -c "safe.directory=$PIVAULT_DIR" -C "$PIVAULT_DIR")

# A token in the clone URL (private repo) would sit in .git/config, readable by every local
# user. Move it to root's credential store (/root/.git-credentials, mode 0600) instead; later
# `sudo git -C /opt/pivault pull` runs find it there.
origin=$("${GIT[@]}" config --get remote.origin.url 2>/dev/null || true)
if [[ $origin =~ ^(https?)://([^/@]+)@([^/]+)(/.*)$ ]]; then
  scheme=${BASH_REMATCH[1]} userinfo=${BASH_REMATCH[2]} host=${BASH_REMATCH[3]} path=${BASH_REMATCH[4]}
  if [[ $userinfo == *:* ]]; then
    cred_user=${userinfo%%:*} cred_pass=${userinfo#*:}
  else # https://TOKEN@github.com/...
    cred_user=x-access-token cred_pass=$userinfo
  fi
  "${GIT[@]}" config credential.helper 'store --file=/root/.git-credentials'
  printf 'protocol=%s\nhost=%s\nusername=%s\npassword=%s\n\n' \
    "$scheme" "$host" "$cred_user" "$cred_pass" | "${GIT[@]}" credential approve
  "${GIT[@]}" remote set-url origin "$scheme://$host$path"
  chmod 0600 /root/.git-credentials
  note "moved the token out of .git/config into /root/.git-credentials (root only)"
  unset origin userinfo cred_user cred_pass
fi

# Root owns the checkout: the pi-agent (root), the backup timer (root) and this script run code
# from it, so the login user must not be able to change it. Update it with
#   sudo git -C /opt/pivault pull
# deploy/.env is the only file in it the stack reads at run time: root:docker 0640, so
# `docker compose` works for members of the docker group (who are root-equivalent anyway).
chown -R root:root "$PIVAULT_DIR"
chmod -R go-w "$PIVAULT_DIR"
note "checkout: $("${GIT[@]}" log -1 --format='%h %s') (owned by root)"

for d in pivault pivault/originals pivault/thumbs pivault/files pivault/tmp pivault/db-dumps; do
  install -d -m 0750 -o "$APP_UID" -g "$APP_UID" "$SD_ROOT/storage/$d"
done
install -d -m 0700 "$SD_ROOT/postgres" # the postgres image chowns it on first start
install -d -m 0755 /var/lib/pivault
install -d -m 0750 /etc/pivault
for f in /var/log/pivault-backup.log /var/log/pivault-snapraid.log; do
  [ -e "$f" ] || install -m 0640 /dev/null "$f"
done
note "data: $SD_ROOT/storage   database: $SD_ROOT/postgres"

# ---- 3. deploy/.env ------------------------------------------------------------------------
step "deploy/.env"
ENV_FILE="$PIVAULT_DIR/deploy/.env"
if [ ! -f "$ENV_FILE" ]; then
  install -m 0640 -o root -g docker "$PIVAULT_DIR/deploy/.env.example" "$ENV_FILE"
  note "created $ENV_FILE from .env.example"
fi
# Secrets: root writes it, the docker group (needed for `docker compose`) can read it.
chown root:docker "$ENV_FILE"
chmod 0640 "$ENV_FILE"

# set_if_empty KEY VALUE : only fills keys that are empty, missing or still the example value.
set_if_empty() {
  local current
  current=$(env_get "$ENV_FILE" "$1")
  case "$current" in
    '' | you@example.com | pivault.your-tailnet.ts.net) env_set "$ENV_FILE" "$1" "$2"; return 0 ;;
  esac
  return 1
}
set_if_empty POSTGRES_PASSWORD "$(openssl rand -hex 24)" && note "generated POSTGRES_PASSWORD"
set_if_empty PIVAULT_JWT_SECRET "$(openssl rand -hex 32)" && note "generated PIVAULT_JWT_SECRET"
# Storage paths: sdcard mode unless the file already says otherwise (e.g. after migrating).
set_if_empty PIVAULT_STORAGE_MODE sdcard || true
set_if_empty STORAGE_PATH "$SD_ROOT/storage" || true
set_if_empty POSTGRES_PATH "$SD_ROOT/postgres" || true
set_if_empty MONITORING_PATH "$SD_ROOT/monitoring" || true
set_if_empty PIVAULT_AGENT_GID "$AGENT_GID" || true

email=$(env_get "$ENV_FILE" PIVAULT_ADMIN_EMAIL)
if [ -z "$email" ] || [ "$email" = you@example.com ]; then
  email=${PIVAULT_ADMIN_EMAIL:-}
  while [[ ! $email =~ ^[^[:space:]@]+@[^[:space:]@]+$ ]]; do
    read -r -p "    Admin email for the PiVault app: " email
  done
  env_set "$ENV_FILE" PIVAULT_ADMIN_EMAIL "$email"
fi
if [ -z "$(env_get "$ENV_FILE" PIVAULT_ADMIN_PASSWORD)" ]; then
  password=${PIVAULT_ADMIN_PASSWORD:-}
  while :; do
    if [ -z "$password" ]; then
      read -r -s -p "    Admin password (8+ characters, no single quote): " password; echo
      read -r -s -p "    Same password again: " again; echo
      [ "$password" = "$again" ] || { note "the passwords differ"; password=""; continue; }
    fi
    if [ ${#password} -ge 8 ] && [[ $password != *"'"* ]]; then break; fi
    note "8+ characters and no single quote, please"
    password=""
  done
  # Single quotes: Compose would otherwise expand $ in the value.
  env_set "$ENV_FILE" PIVAULT_ADMIN_PASSWORD "'$password'"
  unset password again
fi
note "admin account: $(env_get "$ENV_FILE" PIVAULT_ADMIN_EMAIL)"

# ---- 4. pi-agent ---------------------------------------------------------------------------
step "pi-agent (host service for the Pi tab in the app)"
VENV="$PIVAULT_DIR/pi-agent/.venv"
want_rev=$("${GIT[@]}" rev-parse HEAD:pi-agent)
have_rev=$(cat "$VENV/.installed-rev" 2>/dev/null || true)
if [ "$want_rev" != "$have_rev" ]; then
  [ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"
  "$VENV/bin/pip" install --quiet --upgrade "$PIVAULT_DIR/pi-agent"
  printf '%s\n' "$want_rev" >"$VENV/.installed-rev"
  chown -R root:root "$VENV"
  agent_changed=1
  note "installed pi-agent into $VENV"
else
  agent_changed=0
  note "pi-agent is up to date"
fi

# /run/pivault-agent is created at boot and never removed, so the api container's bind mount
# keeps pointing at the live directory across agent restarts.
printf '# Written by scripts/pi-bootstrap.sh\nd /run/pivault-agent 0755 root pivault -\n' \
  >/etc/tmpfiles.d/pivault-agent.conf
systemd-tmpfiles --create /etc/tmpfiles.d/pivault-agent.conf

unit_new=$(mktemp)
if [ -f "$PIVAULT_DIR/pi-agent/deploy/pivault-agent.service" ]; then
  cp "$PIVAULT_DIR/pi-agent/deploy/pivault-agent.service" "$unit_new"
else
  # Fallback until pi-agent ships its own unit (same as the Ansible pi_agent role).
  cat >"$unit_new" <<EOF
[Unit]
Description=PiVault host agent (allowlisted actions over a Unix socket)
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
ExecStart=$VENV/bin/pivault-agent
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
fi
dropin_new=$(mktemp)
cat >"$dropin_new" <<EOF
# Written by scripts/pi-bootstrap.sh (same as the Ansible pi_agent role).
[Service]
# The socket is chowned to this group; the api container joins it via group_add.
Environment=PIVAULT_AGENT_SOCKET_GID=$AGENT_GID
# Never delete /run/pivault-agent on stop: the api container bind-mounts that directory.
RuntimeDirectoryPreserve=yes
EOF
install -d -m 0755 /etc/systemd/system/pivault-agent.service.d
for pair in "$unit_new:/etc/systemd/system/pivault-agent.service" \
  "$dropin_new:/etc/systemd/system/pivault-agent.service.d/gid.conf"; do
  src=${pair%%:*} dst=${pair#*:}
  if ! cmp -s "$src" "$dst"; then
    install -m 0644 "$src" "$dst"
    agent_changed=1
  fi
done
rm -f "$unit_new" "$dropin_new"
systemctl daemon-reload
systemctl enable pivault-agent.service >/dev/null 2>&1
if [ "$agent_changed" -eq 1 ]; then
  systemctl restart pivault-agent.service
else
  systemctl start pivault-agent.service
fi
sleep 2
if systemctl is-active --quiet pivault-agent.service; then
  note "pivault-agent is running"
else
  note "WARNING: pivault-agent is not running: journalctl -u pivault-agent -n 50"
fi

# ---- 5. backup timer ----------------------------------------------------------------------
step "Nightly backup timer"
if [ ! -f /etc/pivault/backup.env ]; then
  install -m 0600 /dev/null /etc/pivault/backup.env
  cat >/etc/pivault/backup.env <<'EOF'
# Read by scripts/backup.sh and scripts/restore-test.sh (shell syntax).
# Until RESTIC_REPOS is set the nightly job only dumps the database.
#RESTIC_REPOS="b2:my-bucket:pivault /mnt/usb-backup/restic"
#RESTIC_PASSWORD='a long random password; losing it loses the backups'
#B2_ACCOUNT_ID=
#B2_ACCOUNT_KEY=
EOF
fi
cat >/etc/systemd/system/pivault-backup.service <<EOF
# Written by scripts/pi-bootstrap.sh (Ansible: role pivault).
[Unit]
Description=PiVault nightly backup
ConditionPathExists=$PIVAULT_DIR/scripts/backup.sh
After=docker.service
Wants=docker.service

[Service]
Type=oneshot
ExecStart=$PIVAULT_DIR/scripts/backup.sh
SuccessExitStatus=75
Nice=10
EOF
cat >/etc/systemd/system/pivault-backup.timer <<'EOF'
# Written by scripts/pi-bootstrap.sh (Ansible: role pivault).
[Unit]
Description=Run the PiVault backup every night

[Timer]
OnCalendar=*-*-* 02:30:00
RandomizedDelaySec=10m
Persistent=true

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now pivault-backup.timer >/dev/null 2>&1
note "pivault-backup.timer enabled (02:30)"

# ---- 6. Tailscale --------------------------------------------------------------------------
step "Tailscale"
ts_state() { tailscale status --json 2>/dev/null | jq -r '.BackendState // ""' || true; }
if [ "$(ts_state)" != Running ]; then
  up_args=(--hostname="$(hostname)")
  [ "${PIVAULT_TAILSCALE_SSH:-0}" != 1 ] || up_args+=(--ssh)
  [ -z "${TS_AUTHKEY:-}" ] || up_args+=(--auth-key="$TS_AUTHKEY")
  note "open the login link below in a browser and sign in to your tailnet"
  tailscale up "${up_args[@]}"
fi
ts_json=$(tailscale status --json)
TS_HOST=$(jq -r '.Self.DNSName // ""' <<<"$ts_json" | sed 's/\.$//')
[ -n "$TS_HOST" ] || die "Tailscale has no MagicDNS name for this Pi: enable MagicDNS in the admin console, then re-run"
current_host=$(env_get "$ENV_FILE" PIVAULT_HOST)
if [ "$current_host" != "$TS_HOST" ]; then
  env_set "$ENV_FILE" PIVAULT_HOST "$TS_HOST"
  note "PIVAULT_HOST=$TS_HOST"
fi
if [ "$(jq -r '.CertDomains // [] | length' <<<"$ts_json")" -eq 0 ]; then
  cat <<'EOF'

    ************************************************************************************
    *  HTTPS certificates are OFF for your tailnet. Caddy cannot get a certificate      *
    *  until you turn them on:                                                          *
    *    https://login.tailscale.com/admin/dns  ->  enable MagicDNS                     *
    *                                           ->  HTTPS Certificates: Enable          *
    *  Then: cd /opt/pivault/deploy && docker compose restart caddy                     *
    ************************************************************************************
EOF
fi

# Publish 443 on the Tailscale address only. Docker-published ports bypass ufw, so with
# 0.0.0.0 the login page would also answer on the LAN. An existing non-Tailscale value (for
# example an explicit 0.0.0.0) is left alone.
TS_IP=$(tailscale ip -4 2>/dev/null | head -n 1 || true)
bind_addr=$(env_get "$ENV_FILE" PIVAULT_BIND_ADDR)
if [ -n "$TS_IP" ] && { [ -z "$bind_addr" ] || [[ $bind_addr == 100.* && $bind_addr != "$TS_IP" ]]; }; then
  env_set "$ENV_FILE" PIVAULT_BIND_ADDR "$TS_IP"
  note "PIVAULT_BIND_ADDR=$TS_IP (port 443 only on the tailnet)"
elif [ -n "$bind_addr" ] && [ "$bind_addr" != "$TS_IP" ]; then
  note "PIVAULT_BIND_ADDR=$bind_addr kept as set in deploy/.env"
fi
# After a reboot Docker may start Caddy before tailscaled has put its address on tailscale0.
# Binding a not-yet-present address then fails and Docker does not retry; this sysctl lets the
# bind succeed, and traffic flows as soon as the address appears.
SYSCTL_CONF=/etc/sysctl.d/60-pivault-nonlocal-bind.conf
if [ ! -f "$SYSCTL_CONF" ]; then
  printf '# Written by scripts/pi-bootstrap.sh: Caddy publishes 443 on the Tailscale IP, which\n# may not exist yet when Docker starts.\nnet.ipv4.ip_nonlocal_bind = 1\n' \
    >"$SYSCTL_CONF"
fi
sysctl -q -p "$SYSCTL_CONF" >/dev/null

# ---- 7. firewall ---------------------------------------------------------------------------
step "Firewall (ufw)"
if [ "${PIVAULT_UFW:-1}" = 0 ]; then
  note "PIVAULT_UFW=0: leaving ufw alone"
else
  lan_cidr=${PIVAULT_LAN_CIDR:-}
  if [ -z "$lan_cidr" ]; then
    lan_dev=$(ip -o -4 route show default 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "dev") { print $(i + 1); exit }}')
    lan_addr=$(ip -o -4 addr show dev "${lan_dev:-none}" 2>/dev/null | awk '{print $4; exit}')
    [ -z "$lan_addr" ] ||
      lan_cidr=$(python3 -c 'import ipaddress, sys; print(ipaddress.ip_interface(sys.argv[1]).network)' "$lan_addr")
  fi
  if [ -z "$lan_cidr" ]; then
    note "WARNING: could not work out the LAN network; ufw NOT enabled (set PIVAULT_LAN_CIDR and re-run)"
  else
    # Allow rules first, so enabling the firewall never cuts off this SSH session.
    ufw allow proto tcp from "$lan_cidr" to any port 22 comment 'SSH from the LAN' >/dev/null
    ufw allow proto udp from "$lan_cidr" to any port 5353 comment 'mDNS (pivault.local)' >/dev/null
    ufw allow in on tailscale0 comment 'Tailscale' >/dev/null
    ufw default deny incoming >/dev/null
    ufw default allow outgoing >/dev/null
    ufw --force enable >/dev/null
    note "ufw on: SSH + mDNS from $lan_cidr, everything over tailscale0, other incoming denied"
    note "(Docker-published ports skip ufw: 443 is safe because it is bound to $TS_IP only)"
  fi
fi

# ---- 8. start ------------------------------------------------------------------------------
step "Starting PiVault (the first build on the Pi takes several minutes)"
cd "$PIVAULT_DIR/deploy"
compose_args=(up -d --remove-orphans)
[ -n "$(env_get "$ENV_FILE" PIVAULT_IMAGE)" ] || compose_args+=(--build)
docker compose "${compose_args[@]}"
note "waiting up to ${HEALTH_TIMEOUT}s for postgres, redis, api, worker and caddy"
if ! wait_healthy "$HEALTH_TIMEOUT" postgres redis api worker caddy; then
  docker compose ps
  docker compose logs --tail 30 api caddy || true
  die "the stack did not become healthy; see deploy/SETUP.md, Troubleshooting"
fi
docker compose ps

url="https://$TS_HOST"
if curl -fsS --max-time 20 "$url/api/health" >/dev/null 2>&1; then
  health="reachable over HTTPS"
else
  health="not reachable over HTTPS yet (certificate still being issued? see Troubleshooting)"
fi

cat <<EOF

  PiVault is up.  $url  ($health)

  In the iPhone app (Tailscale running on the phone): server $url
  Log in with $(env_get "$ENV_FILE" PIVAULT_ADMIN_EMAIL) and the password you chose.

  Data lives on the SD card for now ($SD_ROOT). When the SSDs arrive: deploy/SETUP.md,
  "When the drives arrive". Uploads are refused (HTTP 507) once they would leave less than
  10 GiB free (PIVAULT_MIN_FREE_BYTES).

  !! Until restic is configured (/etc/pivault/backup.env: offsite or an external drive), your
  !! photos exist ONLY on this SD card. Keep iCloud Photos on.
EOF
if [ "$REBOOT_NEEDED" -eq 1 ]; then
  printf '\n  Reboot once so the container memory limits take effect:  sudo reboot\n'
fi
