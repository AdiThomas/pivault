# Set up PiVault on the Raspberry Pi (today, SD card only)

You need: the Pi 5 with its power supply, the 120 GB microSD card, an Ethernet cable (Wi-Fi
also works), your Windows PC, your iPhone, and a Tailscale account.

Today everything (photos, database) lives on the microSD card. When the SSDs arrive you move
it with one script, see [When the drives arrive](#when-the-drives-arrive).

Commands in `PowerShell` blocks run on Windows. `bash` blocks run on the Pi (over SSH) unless
the block says WSL.

---

## 1. Make an SSH key on Windows (once)

```powershell
ssh-keygen -t ed25519            # press Enter three times (default file, no passphrase is OK)
Get-Content $env:USERPROFILE\.ssh\id_ed25519.pub   # copy this line, you paste it in step 2
```

## 2. Flash the SD card with Raspberry Pi Imager

1. Install Raspberry Pi Imager: <https://www.raspberrypi.com/software/> (or `winget install RaspberryPiFoundation.RaspberryPiImager`).
2. **Device:** Raspberry Pi 5. **OS:** Raspberry Pi OS (other) → **Raspberry Pi OS Lite (64-bit)**.
   **Storage:** the microSD card.
3. When asked "Use OS customisation?" choose **Edit settings**:
   - General: hostname **`pivault`**, username (e.g. `ad`) and a password, time zone
     `America/Toronto`, keyboard `us`. Wi-Fi: optional (Ethernet is faster and more reliable).
   - Services: **Enable SSH** → **Allow public-key authentication only** → paste the key from step 1.
4. Save, Yes, write. Put the card in the Pi, plug in Ethernet, then power.

## 3. SSH in and update

Give it two minutes to boot, then:

```powershell
ssh ad@pivault.local
```

If `pivault.local` is not found, look up the Pi's IP address in your router's device list and
use `ssh ad@<ip>`. Then on the Pi:

```bash
sudo apt update && sudo apt full-upgrade -y && sudo reboot
```

SSH in again after the reboot. Now pick **one** of the two ways below. Option A is the
simplest; option B is the reproducible one.

---

## 4A. One script on the Pi (simplest)

```bash
sudo apt-get install -y git
sudo git clone https://github.com/AdiThomas/pivault.git /opt/pivault
sudo /opt/pivault/scripts/pi-bootstrap.sh
```

Private repository? Create a fine-grained token on GitHub (Settings → Developer settings →
Fine-grained tokens, this repo only, *Contents: Read-only*) and clone with
`sudo git clone https://x-access-token:<TOKEN>@github.com/AdiThomas/pivault.git /opt/pivault`.
The token is then stored in `/opt/pivault/.git/config`.

The script installs Docker, Tailscale, smartmontools and git, creates the `pivault` group
(gid 1500), writes `deploy/.env` with random database password and JWT secret, asks for the
admin email and password you will log in with, installs the pi-agent service and the nightly
backup timer, starts Tailscale, builds and starts the stack, and prints your URL. You can
re-run it at any time; it skips what is already done.

During `tailscale up` it prints a login link: open it on your PC and sign in.

**Then, in the Tailscale admin console** (<https://login.tailscale.com/admin/dns>):

1. **MagicDNS**: Enable.
2. **HTTPS Certificates**: Enable.

Without both, Caddy cannot get a certificate for `pivault.<tailnet>.ts.net`. If you enable
them after the script ran: `cd /opt/pivault/deploy && docker compose restart caddy`.

If the script ends with "Reboot once so the container memory limits take effect", run
`sudo reboot`. Everything starts by itself again.

Go to [step 5](#5-check-that-it-works).

## 4B. Ansible from Windows (WSL)

Ansible does not run on Windows itself; it runs in WSL (Ubuntu inside Windows).

```powershell
wsl --install -d Ubuntu          # in an admin PowerShell; reboot when asked, then pick a user
```

In the Ubuntu (WSL) window:

```bash
# WSL
sudo apt update && sudo apt install -y git pipx openssl
pipx install --include-deps ansible && pipx ensurepath && exec bash
# Reuse the Windows SSH key (replace <you> with your Windows user name)
mkdir -p ~/.ssh && cp /mnt/c/Users/<you>/.ssh/id_ed25519* ~/.ssh/ && chmod 600 ~/.ssh/id_ed25519
# Clone inside the WSL home, NOT under /mnt/c (Ansible ignores ansible.cfg in world-writable folders)
git clone https://github.com/AdiThomas/pivault.git ~/pivault
cd ~/pivault/infra/ansible
ansible-galaxy collection install -r requirements.yml
cp inventory.example.ini inventory.ini
cp group_vars/vault.example.yml group_vars/vault.yml
```

Edit the files (`nano <file>`):

- `inventory.ini`: `ansible_user` = your Pi user; `ansible_host` = the Pi's IP address
  (`pivault.local` often does not resolve inside WSL).
- `group_vars/vault.yml`: `vault_postgres_password` = output of `openssl rand -hex 24`,
  `vault_jwt_secret` = output of `openssl rand -hex 32`, `vault_admin_password` = the app
  password (8+ characters, no single quote), `vault_tailscale_authkey` = a one-off auth key
  from <https://login.tailscale.com/admin/settings/keys> (or leave it empty and run
  `sudo tailscale up` on the Pi once first).
- `group_vars/all.yml`: `pivault_admin_email`, `pivault_repo_url` if it differs, and keep
  `pivault_storage_mode: sdcard`.

```bash
# WSL, in ~/pivault/infra/ansible
ansible-vault encrypt group_vars/vault.yml          # choose a vault password and keep it
ssh ad@<pi-ip> true                                 # accept the host key once
ansible-playbook site.yml --ask-vault-pass
```

The `docker` role reboots the Pi once (memory cgroup); the playbook waits and continues.
Enable **MagicDNS** and **HTTPS Certificates** in the Tailscale admin console as in 4A.
Private repository: put an `x-access-token` URL in `pivault_repo_url` as in 4A.

---

## 5. Check that it works

On the Pi:

```bash
cd /opt/pivault/deploy
docker compose ps                  # every service "Up (healthy)"
tailscale status --self            # shows pivault.<tailnet>.ts.net
```

On the PC (with Tailscale running), open `https://pivault.<tailnet>.ts.net/api/health`. You
should see `{"status":"ok"}`. Any other path, including `/metrics`, answers 404 on purpose.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Browser: certificate error, `ERR_SSL_PROTOCOL_ERROR`, or Caddy logs `tls.obtain ... tailscale` / `no certificate available` | HTTPS Certificates or MagicDNS are not enabled in the Tailscale admin console (DNS page). Enable both, then `docker compose restart caddy`. The first certificate can take a minute. |
| Caddy logs `connect: no such file or directory` for `tailscaled.sock` | Tailscale is not running on the Pi: `sudo systemctl status tailscaled`, `sudo tailscale up`. |
| `PIVAULT_HOST` is wrong (renamed machine or tailnet) | Re-run `sudo /opt/pivault/scripts/pi-bootstrap.sh` (it updates it), then `docker compose up -d`. |
| api stays `starting` / `unhealthy` | `docker compose logs --tail 100 api`. Usual causes: weak `PIVAULT_JWT_SECRET` (needs 32+ chars), database password changed after the first start. |
| `set STORAGE_PATH in .env` | `deploy/.env` is missing lines; compare with `deploy/.env.example`. |
| Pi tab in the app shows no data | `systemctl status pivault-agent`, `journalctl -u pivault-agent -n 50`, `ls -l /run/pivault-agent/` (socket must be `root pivault`). |
| `permission denied ... docker.sock` | Log out and in again (you were just added to the `docker` group), or use `sudo`. |

Useful commands, from `/opt/pivault/deploy`:

```bash
docker compose ps                        # state + health of each service
docker compose logs -f --tail 100 api    # follow one service (api, worker, caddy, postgres)
docker compose up -d                     # start / apply .env changes
docker compose restart caddy
sudo systemctl list-timers 'pivault*'    # next backup
sudo /opt/pivault/scripts/backup.sh      # run a backup now (log: /var/log/pivault-backup.log)
```

---

## Run the iPhone app today (Expo Go, from the Windows PC)

No Mac and no Apple Developer account needed for this.

1. On the iPhone: install **Tailscale** (log in to the same tailnet) and **Expo Go** from the App Store.
2. On Windows: install Node.js 22 LTS and Git (`winget install OpenJS.NodeJS.LTS Git.Git`),
   open a new PowerShell:

   ```powershell
   git clone https://github.com/AdiThomas/pivault.git
   cd pivault\mobile
   npm ci
   npx expo start            # phone and PC on the same Wi-Fi
   npx expo start --tunnel   # phone and PC on different networks (accept installing @expo/ngrok)
   ```

   Allow Node through Windows Firewall when asked (Private networks).
3. Scan the QR code with the iPhone Camera app; it opens in Expo Go.
4. In the app: server `https://pivault.<tailnet>.ts.net`, then the admin email and password.

Notes: Expo Go from the App Store only runs the newest Expo SDK; if it says the project is
incompatible, update `expo` in `mobile/`. Background backup is limited in Expo Go; a real
build needs the Apple Developer Program (README, "Installing the app on your iPhone").

## Optional: backend on the PC

With Docker Desktop on Windows:

```powershell
cd pivault\deploy
copy .env.example .env      # fill in POSTGRES_PASSWORD, PIVAULT_JWT_SECRET, admin email/password
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build
```

API on <http://localhost:8000/docs>; the Pi tab shows fake data (`PIVAULT_AGENT_FAKE=true`).

---

## When the drives arrive

Final layout: three 500 GB SSDs on the powered hub. `/mnt/parity1` (SnapRAID parity),
`/mnt/disk1` + `/mnt/disk2` (data), pooled with mergerfs at `/mnt/storage` (1 TB usable).
Postgres moves to `/mnt/disk1/postgres` (outside the pool, excluded from SnapRAID).

### a. Identify the disks

Plug the hub and the three enclosures in, then:

```bash
lsblk -o NAME,SIZE,MODEL,SERIAL,FSTYPE,LABEL,UUID,MOUNTPOINT
```

Find the three ~465G disks (e.g. `sda`, `sdb`, `sdc`). Write down which serial number gets
which role; label the enclosures.

### b. Format them (DESTRUCTIVE, manual on purpose)

This erases the disks. Triple-check each `/dev/sdX`: `mmcblk0` is the SD card, never touch it.

```bash
# replace sdX / sdY / sdZ with the real names from lsblk
for d in sdX sdY sdZ; do sudo wipefs -a /dev/$d; sudo parted -s /dev/$d mklabel gpt mkpart primary ext4 0% 100%; done
sudo mkfs.ext4 -L disk1   -m 1                /dev/sdX1
sudo mkfs.ext4 -L disk2   -m 1                /dev/sdY1
sudo mkfs.ext4 -L parity1 -m 0 -T largefile4  /dev/sdZ1
lsblk -f                                       # note the three UUIDs
```

### c. Mount them

**With Ansible (4B):** put the UUIDs in `group_vars/all.yml` (`pivault_data_disks`,
`pivault_parity_disk`) and mount the disks without touching the running app yet:

```bash
# WSL, in ~/pivault/infra/ansible
ansible-playbook site.yml --ask-vault-pass --tags disks,snapraid -e pivault_storage_mode=pool
```

**Without Ansible (4A):**

```bash
sudo apt-get install -y mergerfs snapraid
sudo mkdir -p /mnt/disk1 /mnt/disk2 /mnt/parity1 /mnt/storage
sudo tee -a /etc/fstab <<'EOF'
UUID=<uuid-of-disk1>   /mnt/disk1   ext4 defaults,noatime,nofail,x-systemd.device-timeout=15s 0 2
UUID=<uuid-of-disk2>   /mnt/disk2   ext4 defaults,noatime,nofail,x-systemd.device-timeout=15s 0 2
UUID=<uuid-of-parity1> /mnt/parity1 ext4 defaults,noatime,nofail,x-systemd.device-timeout=15s 0 2
/mnt/disk1:/mnt/disk2  /mnt/storage fuse.mergerfs allow_other,use_ino,cache.files=off,dropcacheonclose=true,category.create=mfs,moveonenospc=true,minfreespace=10G,fsname=mergerfs,nofail,x-systemd.requires-mounts-for=/mnt/disk1,x-systemd.requires-mounts-for=/mnt/disk2 0 0
EOF
sudo systemctl daemon-reload && sudo mount -a && findmnt /mnt/storage
sudo mkdir -p /var/snapraid
sudo tee /etc/snapraid.conf <<'EOF'
parity /mnt/parity1/snapraid.parity
content /var/snapraid/snapraid.content
content /mnt/disk1/snapraid.content
content /mnt/disk2/snapraid.content
data d1 /mnt/disk1/
data d2 /mnt/disk2/
exclude *.unrecoverable
exclude /lost+found/
exclude /postgres/
exclude /monitoring/
exclude /pivault/tmp/
exclude *.partial
autosave 100
EOF
```

### d. Move the data

```bash
sudo /opt/pivault/scripts/migrate-to-pool.sh --dry-run   # shows what will be copied
sudo /opt/pivault/scripts/migrate-to-pool.sh             # stops the app, copies, verifies, restarts
sudo snapraid sync                                       # first parity build
```

The script stops the stack, copies the photos and the database with rsync checksums,
verifies the copy, switches `deploy/.env` to pool mode, starts the stack and checks health.
If anything fails it puts the old `.env` back and restarts on the SD-card data. It can be
re-run safely. The SD-card copy is kept until you delete it (the script prints the command).

**With Ansible:** now set `pivault_storage_mode: pool` in `group_vars/all.yml` and run the
full playbook once (`ansible-playbook site.yml --ask-vault-pass`). Skipping this would make
the next playbook run point the app back at the SD card.

From now on the nightly backup also runs `snapraid sync` (guarded by `snapraid diff`), and in
Ansible setups a weekly scrub timer runs `scripts/snapraid-scrub.sh`.
