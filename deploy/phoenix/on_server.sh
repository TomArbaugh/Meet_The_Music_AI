#!/usr/bin/env bash
# Runs on the Phoenix server, as root (setup.sh sends it there). Safe to run again.
set -euo pipefail
NEW="${1:?folder with the new files}"

if [[ ! -f /swapfile ]]; then   # Phoenix sits at about half of the 1 GB; this is for its busy moments
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  echo "/swapfile none swap sw 0 0" >> /etc/fstab
fi
if ! docker compose version >/dev/null 2>&1; then
  cloud-init status --wait >/dev/null || true
  export DEBIAN_FRONTEND=noninteractive
  apt-get -o DPkg::Lock::Timeout=300 update -q >/dev/null
  apt-get -o DPkg::Lock::Timeout=300 install -y -q docker.io docker-buildx docker-compose-v2 unattended-upgrades >/dev/null
fi
install -d -m 700 /opt/phoenix /opt/phoenix/private
(cd "$NEW" && install -m 644 compose.yaml Caddyfile Dockerfile add_button.py button.html demo.db /opt/phoenix/ && install -m 644 private/* /opt/phoenix/private/)
install -m 600 "$NEW/env" /opt/phoenix/.env
printf ".env\n" > /opt/phoenix/.dockerignore
cd /opt/phoenix
docker compose pull -q caddy
docker compose build -q
docker compose up -d --remove-orphans
docker compose restart caddy >/dev/null   # read the Caddyfile again
docker image prune -f >/dev/null
