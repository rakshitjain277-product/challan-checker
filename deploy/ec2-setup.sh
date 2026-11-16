#!/usr/bin/env bash
# One-time setup on a fresh EC2 instance (Ubuntu 22.04/24.04 or Amazon Linux 2023).
# Installs Docker with the compose plugin and lets the login user run it.
set -euo pipefail

if command -v apt-get >/dev/null; then
  sudo apt-get update -y
  sudo apt-get install -y ca-certificates curl
  sudo install -m 0755 -d /etc/apt/keyrings
  sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
  sudo apt-get update -y
  sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
elif command -v dnf >/dev/null; then
  sudo dnf install -y docker
  sudo mkdir -p /usr/local/lib/docker/cli-plugins
  sudo curl -fsSL "https://github.com/docker/compose/releases/download/v2.29.7/docker-compose-linux-$(uname -m)" \
    -o /usr/local/lib/docker/cli-plugins/docker-compose
  sudo chmod +x /usr/local/lib/docker/cli-plugins/docker-compose
else
  echo "Unsupported OS: use Ubuntu or Amazon Linux 2023." >&2
  exit 1
fi

sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
echo "Docker installed. Log out and back in once so '$USER' can run docker without sudo."
