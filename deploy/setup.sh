#!/bin/bash
# Second Brain Bot — one-time server setup
set -e

echo "=== Creating folders ==="
mkdir -p /opt/vault/users /opt/vault/notes /opt/vault/private /opt/vault/web /opt/vault/docs
mkdir -p /opt/n8n /opt/flowise

echo "=== Copying vault files ==="
cp vault/server.py /opt/vault/server.py
cp vault/indexer.py /opt/vault/indexer.py
cp vault/Dockerfile /opt/vault/Dockerfile

echo "=== Copying compose files ==="
cp deploy/flowise-docker-compose.yml /opt/flowise/docker-compose.yml
cp n8n/docker-compose.yml /opt/n8n/docker-compose.yml
cp deploy/start-cloudflared.sh /opt/n8n/start-cloudflared.sh
chmod +x /opt/n8n/start-cloudflared.sh

echo "=== Copy .env files ==="
echo "Copy .env.example to /opt/flowise/.env and /opt/n8n/.env and fill in secrets"

echo "=== Build vault-api ==="
cd /opt/flowise && docker compose build vault-api --no-cache && docker compose up -d

echo "=== Start n8n ==="
cd /opt/n8n && docker compose up -d

echo "=== Install cloudflared ==="
curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -o /usr/local/bin/cloudflared
chmod +x /usr/local/bin/cloudflared

echo "=== Setup cloudflared systemd ==="
cp deploy/cloudflared-n8n.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now cloudflared-n8n.service

echo "=== Import n8n workflows ==="
echo "Import n8n/*.json via n8n UI or API after n8n starts"

echo "Done! Check logs: docker logs vault-api && docker logs n8n"
