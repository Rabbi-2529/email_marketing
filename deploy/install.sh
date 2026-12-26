#!/usr/bin/env bash
# Sets up everything on an Ubuntu 24.04 server. Run as root, from a copy of the project:
#   sudo bash deploy/install.sh mail.example.com you@example.com
# Safe to run again: it keeps the settings file, the database and the files.
#
# Other projects on the same server stay as they are. It adds a user, a folder, a database, a Redis
# of its own, services named email-*, and one Nginx site. Programs that are there already are
# neither upgraded nor restarted; Nginx only reads its settings again, after they passed its test.
set -euo pipefail

DOMAIN=${1:?"usage: install.sh DOMAIN YOUR_EMAIL"}
OWNER=${2:?"usage: install.sh DOMAIN YOUR_EMAIL"}
[[ $DOMAIN =~ ^[a-z0-9.-]+$ ]] || { echo "Not a domain: $DOMAIN"; exit 1; }
[[ $EUID -eq 0 ]] || { echo "Run this with sudo."; exit 1; }

HOME_DIR=/srv/email-marketing
APP=$HOME_DIR/app
SOURCE=$(cd "$(dirname "$0")/.." && pwd)

WEB_PORT=8140
REDIS_PORT=6390

echo "== 0. Is there room for us?"
stop() { echo "STOPPED, nothing was changed: $*"; exit 1; }
holder() { ss -ltnpH "sport = :$1" | grep -oP 'users:\(\("\K[^"]+' | sort -u | paste -sd, || true; }
busy() { [[ -n $(ss -ltnH "sport = :$1") ]]; }
if [[ ! -f $APP/.env ]]; then       # the first time
  [[ ! -e $HOME_DIR ]] || stop "$HOME_DIR exists already."
  for port in $WEB_PORT $REDIS_PORT; do
    if busy $port; then stop "port $port is used by $(holder $port)."; fi
  done
  for unit in "$SOURCE"/deploy/systemd/*; do
    [[ ! -e /etc/systemd/system/$(basename "$unit") ]] || stop "there is a $(basename "$unit") already."
  done
fi
if busy 80 && [[ $(holder 80) != nginx ]]; then
  stop "port 80 is used by $(holder 80), not by Nginx."
fi
if [[ -d /etc/nginx ]]; then
  nginx -t 2>/dev/null || stop "the Nginx settings that are there have a mistake. See: nginx -t"
  if grep -rlE "server_name[^;#]*[[:space:]]$DOMAIN[[:space:];]" /etc/nginx --include='*' 2>/dev/null \
    | grep -v email-marketing; then stop "the files above already serve $DOMAIN."; fi
fi

echo "== 1. Programs"
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1   # no restarts of other services
missing=()
need() { dpkg -s "$1" >/dev/null 2>&1 || missing+=("$1"); }
for package in python3-venv python3-dev build-essential git rsync curl openssl redis-tools \
  fonts-noto-core; do need $package; done
had_nginx=yes; command -v nginx >/dev/null || { had_nginx=; need nginx; }
command -v pg_lsclusters >/dev/null || need postgresql
if ! command -v certbot >/dev/null; then need certbot; need python3-certbot-nginx; fi
if ((${#missing[@]})); then
  echo "Adding: ${missing[*]}"
  apt-get update -q
  apt-get install -yq --no-upgrade "${missing[@]}"
fi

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
if [[ -z $(pg_lsclusters -h | awk '$4 ~ /online/') ]]; then service postgresql start; sleep 2; fi
PGPORT=$(pg_lsclusters -h | awk '$4 ~ /online/ {print $3; exit}')
[[ -n $PGPORT ]] || { echo "PostgreSQL does not run. See: pg_lsclusters"; exit 1; }
export PGPORT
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
  queue=$(openssl rand -hex 24)
  as_postgres -c "ALTER ROLE emailapp PASSWORD '$password'"
  (umask 077; cat > $APP/.env <<END
SECRET_KEY=$(secret)
ENCRYPTION_KEYS=$key
PRODUCT_NAME=Email Marketing
SITE_URL=https://$DOMAIN
ALLOWED_HOSTS=$DOMAIN,127.0.0.1
CSRF_TRUSTED_ORIGINS=https://$DOMAIN
DATABASE_URL=postgres://emailapp:$password@127.0.0.1:$PGPORT/emailapp
REDIS_URL=redis://:$queue@127.0.0.1:$REDIS_PORT/0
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
# A Redis of our own. Waiting jobs survive a restart, and nobody else's settings change.
mkdir -p $HOME_DIR/redis
queue=$(grep -oP '^REDIS_URL=redis://:\K[^@]+' $APP/.env)
(umask 077; cat > $HOME_DIR/redis/redis.conf <<END
bind 127.0.0.1
port $REDIS_PORT
requirepass $queue
dir $HOME_DIR/redis
appendonly yes
maxmemory-policy noeviction
END
)
# redis-tools has the whole program under another name; it goes by the name it is called with.
ln -sf /usr/bin/redis-check-rdb $HOME_DIR/redis/redis-server
chown -R -h emailapp:emailapp $HOME_DIR/redis

echo "== 7. Tables and static files"
run $HOME_DIR/venv/bin/python manage.py migrate --noinput
run $HOME_DIR/venv/bin/python manage.py collectstatic --noinput -v 0

echo "== 8. Services"
cp $APP/deploy/systemd/* /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now email-redis
systemctl enable --now email-web email-worker email-quick email-beat
systemctl restart email-web email-worker email-quick email-beat
systemctl enable --now email-backup.timer email-restore-test.timer

echo "== 9. Website"
# Its name puts it last, so requests for unknown names go where they went before.
if grep -qE '^\s*include\s+/etc/nginx/sites-enabled/' /etc/nginx/nginx.conf; then
  site=/etc/nginx/sites-available/email-marketing link=/etc/nginx/sites-enabled/z-email-marketing
else
  site=/etc/nginx/conf.d/email-marketing.conf link=
fi
if [[ ! -f $site ]]; then  # certbot adds to it, so it is written only once
  sed "s/DOMAIN/$DOMAIN/g" $APP/deploy/nginx.conf > $site
  [[ -z $link ]] || ln -sf $site $link
fi
if ! nginx -t; then
  rm -f "$site" ${link:+"$link"}
  echo "Nginx does not accept our site, so it was taken away again. The other sites go on."
  exit 1
fi
if [[ $had_nginx ]]; then nginx -s reload; else service nginx start; nginx -s reload; fi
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
