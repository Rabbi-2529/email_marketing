#!/usr/bin/env bash
# Sets up everything on a new Ubuntu 24.04 server. Run as root, from a copy of the project:
#   sudo bash deploy/install.sh mail.example.com you@example.com
# Safe to run again: it keeps the settings file, the database and the files.
set -euo pipefail

DOMAIN=${1:?"usage: install.sh DOMAIN YOUR_EMAIL"}
OWNER=${2:?"usage: install.sh DOMAIN YOUR_EMAIL"}
[[ $DOMAIN =~ ^[a-z0-9.-]+$ ]] || { echo "Not a domain: $DOMAIN"; exit 1; }
[[ $EUID -eq 0 ]] || { echo "Run this with sudo."; exit 1; }

HOME_DIR=/srv/email-marketing
APP=$HOME_DIR/app
SOURCE=$(cd "$(dirname "$0")/.." && pwd)

echo "== 1. Programs"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -yq python3-venv python3-dev build-essential git rsync curl \
  postgresql redis-server nginx certbot python3-certbot-nginx fonts-noto-core

echo "== 2. The user and its folders"
id emailapp >/dev/null 2>&1 || useradd --system --home $HOME_DIR --shell /usr/sbin/nologin emailapp
mkdir -p $APP $HOME_DIR/backups
if [[ $SOURCE != "$APP" ]]; then
  rsync -a --delete --exclude .env --exclude venv --exclude media --exclude private \
    --exclude staticfiles --exclude .queue --exclude '*.sqlite3*' "$SOURCE/" $APP/
fi
mkdir -p $APP/media $APP/private $APP/staticfiles
chown -R emailapp:emailapp $HOME_DIR
chmod 755 $HOME_DIR $APP
chmod 700 $APP/private $HOME_DIR/backups

echo "== 3. The database"
service postgresql start
as_postgres() { runuser -u postgres -- psql -v ON_ERROR_STOP=1 -qtA "$@"; }
if [[ -z $(as_postgres -c "SELECT 1 FROM pg_roles WHERE rolname='emailapp'") ]]; then
  as_postgres -c "CREATE ROLE emailapp LOGIN"
fi
if [[ -z $(as_postgres -c "SELECT 1 FROM pg_database WHERE datname='emailapp'") ]]; then
  as_postgres -c "CREATE DATABASE emailapp OWNER emailapp"
fi

echo "== 4. Python"
run() { runuser -u emailapp -- env -C $APP HOME=$HOME_DIR DJANGO_SETTINGS_MODULE=config.settings.prod "$@"; }
[[ -d $HOME_DIR/venv ]] || run python3 -m venv $HOME_DIR/venv
run $HOME_DIR/venv/bin/pip install -q --upgrade pip
run $HOME_DIR/venv/bin/pip install -q -r requirements/prod.txt

echo "== 5. Settings"
if [[ ! -f $APP/.env ]]; then
  secret() { $HOME_DIR/venv/bin/python -c "import secrets; print(secrets.token_urlsafe(60))"; }
  key=$($HOME_DIR/venv/bin/python -c \
    "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
  password=$(openssl rand -hex 24)
  as_postgres -c "ALTER ROLE emailapp PASSWORD '$password'"
  (umask 077; cat > $APP/.env <<END
SECRET_KEY=$(secret)
ENCRYPTION_KEYS=$key
PRODUCT_NAME=Email Marketing
SITE_URL=https://$DOMAIN
ALLOWED_HOSTS=$DOMAIN,127.0.0.1
CSRF_TRUSTED_ORIGINS=https://$DOMAIN
DATABASE_URL=postgres://emailapp:$password@127.0.0.1:5432/emailapp
REDIS_URL=redis://127.0.0.1:6379/0
MAIL_HOSTNAME=$DOMAIN
DEFAULT_FROM_EMAIL=no-reply@$DOMAIN
ADMIN_EMAILS=$OWNER
# Your mail server for invitations, sign-ups and password links. Until you fill it in, these
# emails only appear in the log: journalctl -u email-web
EMAIL_URL=consolemail://
# EMAIL_URL=smtp+tls://USER:PASSWORD@smtp.example.com:587
END
  )
  chown emailapp:emailapp $APP/.env
fi

echo "== 6. Queue"
# Waiting jobs survive a restart of the queue.
sed -i 's/^appendonly no/appendonly yes/' /etc/redis/redis.conf
service redis-server restart

echo "== 7. Tables and static files"
run $HOME_DIR/venv/bin/python manage.py migrate --noinput
run $HOME_DIR/venv/bin/python manage.py collectstatic --noinput -v 0

echo "== 8. Services"
cp $APP/deploy/systemd/* /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now email-web email-worker email-quick email-beat
systemctl restart email-web email-worker email-quick email-beat
systemctl enable --now email-backup.timer email-restore-test.timer

echo "== 9. Website"
site=/etc/nginx/sites-available/email-marketing
if [[ ! -f $site ]]; then  # certbot adds to it, so it is written only once
  sed "s/DOMAIN/$DOMAIN/g" $APP/deploy/nginx.conf > $site
  ln -sf $site /etc/nginx/sites-enabled/email-marketing
  rm -f /etc/nginx/sites-enabled/default
fi
nginx -t
service nginx restart
if [[ -z ${SKIP_HTTPS:-} ]]; then
  certbot --nginx -d "$DOMAIN" -m "$OWNER" --agree-tos --no-eff-email --redirect --non-interactive
fi

cat <<END

Done. What is left for you:
  1. Make your root account:
       cd $APP && sudo -u emailapp DJANGO_SETTINGS_MODULE=config.settings.prod \\
         $HOME_DIR/venv/bin/python manage.py createsuperuser
  2. Put your mail server in $APP/.env (EMAIL_URL), then: systemctl restart email-web email-worker
  3. Copy $APP/.env somewhere safe, away from this server. Without ENCRYPTION_KEYS, a backup
     cannot open the saved passwords and signing keys.
  4. Set BACKUP_REMOTE in $APP/.env, so backups also leave this server. See docs/SERVER.md.
END
