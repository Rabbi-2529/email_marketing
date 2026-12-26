#!/usr/bin/env bash
# One backup: the database, the uploaded pictures and files, and a list to check them by.
# email-backup.timer runs it every night.
set -euo pipefail
umask 077
HOME_DIR=/srv/email-marketing
APP=$HOME_DIR/app
BACKUPS=$HOME_DIR/backups
KEEP_DAYS=${KEEP_DAYS:-14}
setting() { grep -E "^$1=" $APP/.env | tail -1 | cut -d= -f2- || true; }

name=$(date +%Y-%m-%d_%H%M%S)
work=$BACKUPS/.$name
mkdir -p "$work"
trap 'rm -rf "$work"' EXIT

pg_dump --format=custom --no-owner --file="$work/database.dump" "$(setting DATABASE_URL)"
tar -C $APP -czf "$work/files.tar.gz" media private
(cd "$work" && sha256sum database.dump files.tar.gz > SHA256SUMS)
mv "$work" "$BACKUPS/$name"         # it gets its real name only when it is complete
if [[ $EUID -eq 0 ]]; then chown -R emailapp:emailapp "$BACKUPS/$name"; fi

# Somewhere else too, such as BACKUP_REMOTE=mybucket:email-backups (set up with: rclone config)
remote=$(setting BACKUP_REMOTE)
if [[ -n $remote ]]; then rclone copy "$BACKUPS/$name" "$remote/$name"; fi

find $BACKUPS -mindepth 1 -maxdepth 1 -type d -name '20*' -mtime +"$KEEP_DAYS" -exec rm -rf {} +
echo "Backup $name: $(du -sh "$BACKUPS/$name" | cut -f1)"
