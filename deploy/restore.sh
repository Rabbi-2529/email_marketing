#!/usr/bin/env bash
# Puts a backup back in place of what is there now:  sudo bash deploy/restore.sh BACKUP_FOLDER
# What is there now is kept: the database as emailapp_before_DATE, the files as /srv/email-marketing/media.before_DATE.
set -euo pipefail
HOME_DIR=/srv/email-marketing
APP=$HOME_DIR/app
backup=${1:?"usage: restore.sh BACKUP_FOLDER"}
[[ $EUID -eq 0 ]] || { echo "Run this with sudo."; exit 1; }
(cd "$backup" && sha256sum --quiet -c SHA256SUMS)
if [[ ${2:-} != --yes ]]; then
  read -rp "Replace everything with $backup? Type yes: " answer
  [[ $answer == yes ]] || exit 1
fi
now=$(date +%Y%m%d_%H%M%S)
url=$(grep -E '^DATABASE_URL=' $APP/.env | tail -1 | cut -d= -f2-)
PGPORT=$(sed -E 's|.*:([0-9]+)/.*|\1|' <<<"$url"); export PGPORT
psql_root() { runuser -u postgres -- psql -v ON_ERROR_STOP=1 -q "$@"; }

systemctl stop email-web email-worker email-quick email-beat
psql_root -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='emailapp'" >/dev/null
psql_root -c "ALTER DATABASE emailapp RENAME TO emailapp_before_$now" \
  -c "CREATE DATABASE emailapp OWNER emailapp"
runuser -u emailapp -- pg_restore --exit-on-error --no-owner --dbname="$url" < "$backup/database.dump"
for folder in media private; do
  if [[ -e $APP/$folder ]]; then mv "$APP/$folder" "$HOME_DIR/$folder.before_$now"; fi
done
tar -C $APP -xzf "$backup/files.tar.gz"
chown -R emailapp:emailapp $APP/media $APP/private
runuser -u emailapp -- env -C $APP DJANGO_SETTINGS_MODULE=config.settings.prod \
  $HOME_DIR/venv/bin/python manage.py migrate --noinput

cat <<END
Restored. Before you start sending again: campaigns that were on their way when the backup was made
think they still are, and could send a second time to people who got them since. Start the website
first, look under Campaign, and stop those that are finished:
  systemctl start email-web
Then: systemctl start email-worker email-quick email-beat
END
