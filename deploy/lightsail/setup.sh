#!/usr/bin/env bash
# One-time setup of a fresh Lightsail Ubuntu 24.04 instance for the Sentra viewer web app (#215).
# Run as root:  sudo bash setup.sh   (see docs/aws-hosting.md for the steps before and after)
set -euo pipefail

REPO_URL=${REPO_URL:-https://github.com/han33-dotcom/Sentra.git}
REPO_DIR=/opt/sentra
CONFIG_DIR=/etc/sentra-web

apt-get update -q
apt-get install -y -q docker.io docker-compose-v2 git unattended-upgrades
systemctl enable --now docker

# 1 GB swap so a build on a small instance cannot run out of memory.
if [ ! -f /swapfile ]; then
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

[ -d "$REPO_DIR/.git" ] || git clone --quiet --branch main "$REPO_URL" "$REPO_DIR"

install -d -m 700 "$CONFIG_DIR"
for file in web.env viewer.toml; do
  [ -f "$CONFIG_DIR/$file" ] || { echo "Add $CONFIG_DIR/$file (see docs/aws-hosting.md), then run this script again."; exit 1; }
  chmod 600 "$CONFIG_DIR/$file"
done
# The app container runs as uid 10001 and reads viewer.toml through a read-only mount;
# web.env is read by Docker itself (root) and stays root-only.
chown 10001:10001 "$CONFIG_DIR/viewer.toml"
# Hashed passwords for email sign-in (#250); empty until the team sets one with passwords.py.
install -d -m 700 -o 10001 -g 10001 "$CONFIG_DIR/passwords"

install -m 755 "$REPO_DIR/deploy/lightsail/deploy.sh" /usr/local/bin/sentra-web-deploy
install -m 644 "$REPO_DIR/deploy/lightsail/sentra-web-deploy.service" /etc/systemd/system/
install -m 644 "$REPO_DIR/deploy/lightsail/sentra-web-deploy.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now sentra-web-deploy.timer
/usr/local/bin/sentra-web-deploy --force
echo "Sentra viewer web app is running. Deploys follow main every 5 minutes."
