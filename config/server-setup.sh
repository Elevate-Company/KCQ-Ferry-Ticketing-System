#!/usr/bin/env bash
# ONE-TIME setup of a fresh Ubuntu server for KCQ Express. Run as the ubuntu user:
#
#   bash ~/KCQ-Ferry-Ticketing-System/config/server-setup.sh
#
# Needs first: the 3 repos cloned in /home/ubuntu, and ~/KCQ-Ferry-Ticketing-System/.env filled in
# (copy config/env.production.example). The domains' DNS must point to this server for HTTPS.
# Safe to run again; it skips what's already done. After this, run config/deploy.sh.

set -euo pipefail

HOME_DIR=/home/ubuntu
BACKEND="$HOME_DIR/KCQ-Ferry-Ticketing-System"
CONFIG="$BACKEND/config"
ENV_FILE="$BACKEND/.env"

say() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
env_get() { grep -E "^$1=" "$ENV_FILE" | tail -1 | cut -d= -f2-; }

[ -f "$ENV_FILE" ] || { echo "Missing $ENV_FILE. Copy config/env.production.example there and fill it in."; exit 1; }
for d in KCQ-Frontend kcq-website; do
  [ -d "$HOME_DIR/$d" ] || { echo "Missing $HOME_DIR/$d. Clone it first."; exit 1; }
done

API_DOMAIN=$(env_get API_DOMAIN)
WEBSITE_DOMAIN=$(env_get WEBSITE_DOMAIN)
STAFF_DOMAIN=$(env_get STAFF_DOMAIN)
CERTBOT_EMAIL=$(env_get CERTBOT_EMAIL)
DB_NAME=$(env_get DB_NAME); DB_USER=$(env_get DB_USER); DB_PASSWORD=$(env_get DB_PASSWORD)

say "Installing system packages (nginx, PostgreSQL, Python, certbot)"
sudo apt-get update -y
sudo apt-get install -y nginx postgresql python3-venv python3-dev libpq-dev build-essential \
  certbot python3-certbot-nginx rsync curl

# The passenger website (Vite 7) needs Node.js 20.19+; Ubuntu's own package is older.
if ! command -v node >/dev/null || [ "$(node -p 'process.versions.node.split(".")[0]')" -lt 22 ]; then
  say "Installing Node.js 22"
  curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
  sudo apt-get install -y nodejs
fi

say "Creating the PostgreSQL database"
sudo -u postgres psql -tc "SELECT 1 FROM pg_roles WHERE rolname='$DB_USER'" | grep -q 1 \
  || sudo -u postgres psql -c "CREATE USER \"$DB_USER\" WITH PASSWORD '$DB_PASSWORD';"
sudo -u postgres psql -tc "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'" | grep -q 1 \
  || sudo -u postgres psql -c "CREATE DATABASE \"$DB_NAME\" OWNER \"$DB_USER\";"

say "Creating web folders"
sudo mkdir -p /var/www/kcq/staticfiles /var/www/kcq/media /var/www/kcq-website /var/www/kcq-staff /var/www/certbot
sudo chown -R ubuntu:www-data /var/www/kcq /var/www/kcq-website /var/www/kcq-staff
sudo chmod -R 775 /var/www/kcq/media

say "Installing the backend service"
sudo cp "$CONFIG/kcq.service" /etc/systemd/system/kcq.service
sudo systemctl daemon-reload
sudo systemctl enable kcq

say "Installing Nginx sites"
install_site() {  # name placeholder value
  sed "s/$2/$3/g" "$CONFIG/$1" | sudo tee "/etc/nginx/sites-available/$1" >/dev/null
  sudo ln -sf "/etc/nginx/sites-available/$1" "/etc/nginx/sites-enabled/$1"
}
install_site kcq __API_DOMAIN__ "$API_DOMAIN"
install_site kcq-website __WEBSITE_DOMAIN__ "$WEBSITE_DOMAIN"
install_site kcq-staff __STAFF_DOMAIN__ "$STAFF_DOMAIN"
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx

say "Closing abandoned payment checkouts every minute (cron)"
CRON="* * * * * cd $BACKEND && venv/bin/python manage.py expire_website_checkouts >/dev/null 2>&1"
( crontab -l 2>/dev/null | grep -v expire_website_checkouts; echo "$CRON" ) | crontab -

say "Getting HTTPS certificates"
if sudo certbot --nginx --non-interactive --agree-tos --redirect -m "$CERTBOT_EMAIL" \
     -d "$API_DOMAIN" -d "$WEBSITE_DOMAIN" -d "www.$WEBSITE_DOMAIN" -d "$STAFF_DOMAIN"; then
  echo "HTTPS is on."
else
  echo "certbot failed. Check that all 4 domains point to this server's IP, then run this script again."
fi

say "Server ready. Next: bash $CONFIG/deploy.sh"
