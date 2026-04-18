#!/bin/bash
# Kill any existing cloudflared
pkill -f cloudflared 2>/dev/null
sleep 2

# Start cloudflared and capture URL
cloudflared tunnel --url http://localhost:5678 --no-autoupdate > /tmp/cloudflared.log 2>&1 &
CF_PID=0

# Wait for URL to appear
for i in {1..30}; do
    URL=
    if [ -n "$URL" ]; then
        echo "Got URL: $URL"
        # Update n8n env
        sed -i "s|^N8N_HOST=.*|N8N_HOST=${URL#https://}|" /opt/n8n/.env
        sed -i "s|^WEBHOOK_URL=.*|WEBHOOK_URL=$URL/|" /opt/n8n/.env
        # Restart n8n to pick up new URL
        cd /opt/n8n && docker compose up -d n8n
        echo "n8n restarted with new URL: $URL"
        exit 0
    fi
    sleep 2
done
echo 'ERROR: cloudflared URL not found after 60s'
exit 1
