#!/bin/bash
# Deploy samsung-local-8888 to Yoda
set -e

SSH_HOST="${SSH_HOST:-yoda}"
REMOTE_DIR="${REMOTE_DIR:-/mnt/user/appdata/samsung-local-8888}"
APPDATA_DIR="${APPDATA_DIR:-/mnt/user/appdata/samsung-local-8888}"

echo "→ Uploading to $SSH_HOST:$REMOTE_DIR"
ssh "$SSH_HOST" "mkdir -p $REMOTE_DIR"
rsync -av --exclude='.git' --exclude='__pycache__' . "$SSH_HOST:$REMOTE_DIR/"

echo "→ Copying cert"
scp ~/SmartThings-Local/certs/samsung_dryer_cert.pem "$SSH_HOST:$APPDATA_DIR/samsung_dryer_cert.pem"

echo "→ Building and starting container"
ssh "$SSH_HOST" "cd $REMOTE_DIR && docker compose up -d --build"

echo "→ Logs:"
ssh "$SSH_HOST" "docker logs -f samsung-local-8888"
