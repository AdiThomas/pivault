# Ansible provisioning (phase 3)

Goal: one command rebuilds the Pi from a fresh SD card.

```bash
ansible-playbook -i inventory.ini site.yml
```

Planned roles, in order:

1. `base`: apt updates, ufw (allow tailscale0 + LAN SSH), unattended upgrades
2. `disks`: mount /mnt/disk1, /mnt/disk2, /mnt/parity1 by UUID; mergerfs pool at /mnt/storage
3. `snapraid`: snapraid.conf, nightly sync and weekly scrub timers
4. `docker`: Docker Engine + compose plugin
5. `tailscale`: install, `tailscale up`, enable HTTPS certs
6. `pivault`: copy `deploy/`, render `.env` from Ansible Vault, `docker compose up -d`, install backup cron
