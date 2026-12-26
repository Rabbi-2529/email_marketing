#!/usr/bin/env bash
# Puts a new version live. Run as root, from a fresh copy of the project:  sudo bash deploy/update.sh
set -euo pipefail
HOME_DIR=/srv/email-marketing
APP=$HOME_DIR/app
SOURCE=$(cd "$(dirname "$0")/.." && pwd)
run() { runuser -u emailapp -- env -C $APP HOME=$HOME_DIR DJANGO_SETTINGS_MODULE=config.settings.prod "$@"; }

bash $APP/deploy/backup.sh          # a way back, before anything changes
if [[ $SOURCE != "$APP" ]]; then
  rsync -a --delete --exclude .env --exclude venv --exclude media --exclude private \
    --exclude staticfiles --exclude .queue --exclude '*.sqlite3*' "$SOURCE/" $APP/
  chown -R emailapp:emailapp $APP
fi
run $HOME_DIR/venv/bin/pip install -q -r requirements/prod.txt
run $HOME_DIR/venv/bin/python manage.py check --deploy --fail-level ERROR
systemctl stop email-worker email-quick email-beat   # a campaign goes on where it stopped
run $HOME_DIR/venv/bin/python manage.py migrate --noinput
run $HOME_DIR/venv/bin/python manage.py collectstatic --noinput -v 0
cp $APP/deploy/systemd/* /etc/systemd/system/
systemctl daemon-reload
systemctl restart email-web
systemctl start email-worker email-quick email-beat
for _ in $(seq 1 20); do
  curl -fsS -o /dev/null http://127.0.0.1:8100/healthz && { echo "The new version is live."; exit 0; }
  sleep 1
done
echo "The website does not answer. Look at: journalctl -u email-web -n 50"
exit 1
