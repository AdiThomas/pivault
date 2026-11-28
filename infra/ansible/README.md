# Ansible provisioning

One command rebuilds the Pi from a fresh Raspberry Pi OS Lite (64-bit) SD card. Step-by-step
for Windows (WSL): [deploy/SETUP.md](../../deploy/SETUP.md), option 4B. The no-Ansible
equivalent is `scripts/pi-bootstrap.sh`; keep the two in step.

```bash
ansible-galaxy collection install -r requirements.yml
cp inventory.example.ini inventory.ini                  # Pi address + user
cp group_vars/vault.example.yml group_vars/vault.yml    # secrets, then: ansible-vault encrypt
ansible-playbook site.yml --ask-vault-pass
```

`pivault_storage_mode` in `group_vars/all.yml`:

- `sdcard` (default): data in `/srv/pivault/storage`, Postgres in `/srv/pivault/postgres`;
  the `disks` and `snapraid` roles are skipped.
- `pool`: SSDs mounted by UUID, mergerfs at `/mnt/storage`, SnapRAID parity on `/mnt/parity1`,
  Postgres in `/mnt/disk1/postgres`. Move existing data with `scripts/migrate-to-pool.sh`
  first (SETUP.md, "When the drives arrive"). Formatting is never automated.

Roles, in order:

| Role | Does |
| --- | --- |
| `base` | apt upgrade, base packages, timezone, unattended upgrades (no auto-reboot), journald cap, ufw (SSH from the LAN, everything on tailscale0) |
| `disks` | pool mode: mounts by UUID, mergerfs pool |
| `snapraid` | pool mode: `snapraid.conf`, weekly scrub timer (the nightly sync is in `scripts/backup.sh`) |
| `docker` | Docker Engine + Compose, log caps, memory cgroup (reboots once), pool mode: Docker waits for the mounts |
| `tailscale` | install, log in (auth key from the vault), reminds about HTTPS certificates |
| `monitoring` | optional (`pivault_monitoring_enabled`): data dirs, Grafana on `https://<host>:8443` via `tailscale serve` |
| `pivault` | checkout to `/opt/pivault`, data dirs, `deploy/.env`, `/etc/pivault/backup.env`, nightly backup timer, `docker compose up --wait` |
| `pi_agent` | group `pivault` (gid 1500), root-owned venv, systemd unit + `gid.conf` drop-in, `/run/pivault-agent` via tmpfiles.d |

Run one role: `ansible-playbook site.yml --ask-vault-pass --tags pivault`.
