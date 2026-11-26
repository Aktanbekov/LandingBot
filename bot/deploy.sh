#!/usr/bin/env bash
# Обновить бота на сервере: забрать код из GitHub, пересобрать и перезапустить.
# Запуск на VM:  ~/LandingBot/bot/deploy.sh
# Заявки лежат в /opt/alto-bot-data и при обновлении не трогаются.
set -euo pipefail
cd "$(dirname "$0")"

if ! grep -q '^DB_PATH=/data/' .env; then
  echo "В bot/.env должно быть DB_PATH=/data/leads.db, иначе база пропадёт при обновлении." >&2
  exit 1
fi

# Пользователь в группе docker — sudo не нужен; иначе используем sudo.
if docker info >/dev/null 2>&1; then DOCKER=docker; else DOCKER="sudo docker"; fi

git pull --ff-only
$DOCKER build -q -t alto-bot .
$DOCKER rm -f alto-bot >/dev/null 2>&1 || true
$DOCKER run -d --name alto-bot --restart unless-stopped \
  --env-file .env -v /opt/alto-bot-data:/data alto-bot >/dev/null

# Подождать запуска и показать последние строки лога
for _ in $(seq 1 15); do
  $DOCKER logs alto-bot 2>&1 | grep -q "Run polling" && break
  sleep 1
done
$DOCKER logs --tail 5 alto-bot
echo "Commit: $(git log -1 --format='%h %s')"
