#!/usr/bin/env bash
# Deploy the latest code of all 3 KCQ Express apps. Run on the server as the ubuntu user,
# every time you want to update production:
#
#   bash ~/KCQ-Ferry-Ticketing-System/config/deploy.sh
#
# It pulls each repo, updates the backend (packages, database, static files), builds both
# frontends and restarts. Run config/server-setup.sh once before the first deploy.

set -euo pipefail

HOME_DIR=/home/ubuntu
BACKEND="$HOME_DIR/KCQ-Ferry-Ticketing-System"
STAFF="$HOME_DIR/KCQ-Frontend"
WEBSITE="$HOME_DIR/kcq-website"
ENV_FILE="$BACKEND/.env"

# Branches that hold the production code.
BACKEND_BRANCH=master
STAFF_BRANCH=develop
WEBSITE_BRANCH=main

say() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
env_get() { grep -E "^$1=" "$ENV_FILE" | tail -1 | cut -d= -f2-; }

[ -f "$ENV_FILE" ] || { echo "Missing $ENV_FILE"; exit 1; }
API_URL="https://$(env_get API_DOMAIN)"

pull() {  # folder branch
  say "Pulling $(basename "$1") ($2)"
  git -C "$1" fetch origin
  git -C "$1" checkout "$2"
  git -C "$1" pull --ff-only origin "$2"
}
pull "$BACKEND" "$BACKEND_BRANCH"
pull "$STAFF" "$STAFF_BRANCH"
pull "$WEBSITE" "$WEBSITE_BRANCH"

say "Updating the backend"
cd "$BACKEND"
[ -x venv/bin/python ] || python3 -m venv venv
venv/bin/pip install -q --upgrade pip
venv/bin/pip install -q -r requirements.txt
venv/bin/python manage.py migrate --noinput
venv/bin/python manage.py collectstatic --noinput
venv/bin/python manage.py seed_website   # adds FAQs/legal drafts only if missing (no demo data)
venv/bin/python manage.py check --deploy --fail-level ERROR

say "Building the staff app"
cd "$STAFF"
npm ci --no-audit --no-fund
REACT_APP_API_BASE_URL="$API_URL" npm run build
rsync -a --delete build/ /var/www/kcq-staff/

say "Building the passenger website"
cd "$WEBSITE"
npm ci --no-audit --no-fund
VITE_API_URL="$API_URL" npm run build
rsync -a --delete dist/ /var/www/kcq-website/

say "Restarting"
sudo systemctl restart kcq
sudo systemctl reload nginx
sleep 2
systemctl is-active --quiet kcq && echo "Backend is running." || { echo "Backend failed to start:"; sudo journalctl -u kcq -n 30 --no-pager; exit 1; }

say "Deployed. API $API_URL · website https://$(env_get WEBSITE_DOMAIN) · staff https://$(env_get STAFF_DOMAIN)"
