#!/usr/bin/env bash
# Оновити бота до останньої версії з GitHub і перезапустити.
# Запуск від root:  bash /opt/voltbot/deploy/update.sh
set -euo pipefail

APP_DIR=/opt/voltbot
cd "$APP_DIR"
git config --global --add safe.directory "$APP_DIR" 2>/dev/null || true
git pull
venv/bin/pip install -r requirements.txt -q
chown -R voltbot:voltbot "$APP_DIR"
systemctl restart voltbot
sleep 2
systemctl --no-pager status voltbot | head -5
