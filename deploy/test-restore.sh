#!/usr/bin/env bash
# Restores the last backup beside the real thing, checks it, and removes it again.
# email-restore-test.timer runs it every week. A backup nobody restored is only a hope.
set -euo pipefail
HOME_DIR=/srv/email-marketing
APP=$HOME_DIR/app
CHECK=emailapp_restore_test
[[ $EUID -eq 0 ]] || { echo "Run this with sudo."; exit 1; }
backup=${1:-$(find $HOME_DIR/backups -mindepth 1 -maxdepth 1 -type d -name '20*' | sort | tail -1)}
[[ -n $backup && -f $backup/SHA256SUMS ]] || { echo "There is no backup."; exit 1; }
echo "Testing $backup"
(cd "$backup" && sha256sum --quiet -c SHA256SUMS)

files=$(mktemp -d)
url=$(grep -E '^DATABASE_URL=' $APP/.env | tail -1 | cut -d= -f2-)
PGPORT=$(sed -E 's|.*:([0-9]+)/.*|\1|' <<<"$url"); export PGPORT
psql_root() { runuser -u postgres -- psql -v ON_ERROR_STOP=1 -q "$@"; }
clean() { psql_root -c "DROP DATABASE IF EXISTS $CHECK"; rm -rf "$files"; }
trap clean EXIT
psql_root -c "DROP DATABASE IF EXISTS $CHECK" -c "CREATE DATABASE $CHECK OWNER emailapp"

url=${url%/*}/$CHECK
runuser -u emailapp -- pg_restore --exit-on-error --no-owner --dbname="$url" "$backup/database.dump"
tar -C "$files" -xzf "$backup/files.tar.gz"
chown -R emailapp:emailapp "$files"
manage() {
  runuser -u emailapp -- env -C $APP DJANGO_SETTINGS_MODULE=config.settings.prod DATABASE_URL="$url" \
    $HOME_DIR/venv/bin/python manage.py "$@"
}
manage migrate --noinput -v 0       # as restore.sh does: the backup may be older than the last update
manage check_restore --media "$files/media"
