#!/bin/bash
# Deploy samsung-local-8888 to a remote Linux host (Unraid, etc.)
# Configure SSH_HOST, REMOTE_DIR, APPDATA_DIR in your .env
set -e

SSH_HOST="${SSH_HOST:-user@your-server}"
REMOTE_DIR="${REMOTE_DIR:-/opt/samsung-local-8888}"
APPDATA_DIR="${APPDATA_DIR:-/opt/samsung-local-8888}"

echo "→ Uploading to $SSH_HOST:$REMOTE_DIR"
ssh "$SSH_HOST" "mkdir -p $REMOTE_DIR"
rsync -av --exclude='.git' --exclude='__pycache__' --exclude='*.pem' --exclude='*.key' --exclude='.env' . "$SSH_HOST:$REMOTE_DIR/"

echo "→ Copying cert (from CERT_PATH in .env)"
CERT_SRC=$(grep CERT_PATH .env | cut -d= -f2 | tr -d ' ')
echo "  cert source: $CERT_SRC"
scp "$CERT_SRC" "$SSH_HOST:$APPDATA_DIR/"

echo "→ Copying .env"
scp .env "$SSH_HOST:$REMOTE_DIR/.env"
ssh "$SSH_HOST" "chmod 600 $REMOTE_DIR/.env"

echo "→ Building and starting container"
ssh "$SSH_HOST" "cd $REMOTE_DIR && docker compose up -d --build"

echo "→ Done. Logs:"
ssh "$SSH_HOST" "docker logs -f samsung-local-8888"
