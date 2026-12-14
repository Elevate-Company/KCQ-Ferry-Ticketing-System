# Deploying KCQ Express

One Ubuntu server runs all three apps:

| App | Domain | Served by |
|---|---|---|
| Backend + admin | `api.kcq-express.co` | gunicorn (`kcq` service) behind Nginx, PostgreSQL |
| Passenger website | `kcq-express.co` | Nginx, static files in `/var/www/kcq-website` |
| Staff app | `staff.kcq-express.co` | Nginx, static files in `/var/www/kcq-staff` |

## First time

1. Point the DNS of all 4 names (`api.`, `staff.`, the bare domain and `www.`) to the server's IP.
2. On the server, as `ubuntu`, clone the repos side by side in `/home/ubuntu`:
   ```
   cd ~
   git clone -b master  https://github.com/Elevate-Company/KCQ-Ferry-Ticketing-System.git KCQ-Ferry-Ticketing-System
   git clone -b develop https://github.com/Elevate-Company/KCQ-Frontend.git KCQ-Frontend
   git clone -b main    https://github.com/Elevate-Company/kcq-website.git kcq-website
   ```
3. Create the settings file and fill in every value:
   ```
   cp ~/KCQ-Ferry-Ticketing-System/config/env.production.example ~/KCQ-Ferry-Ticketing-System/.env
   nano ~/KCQ-Ferry-Ticketing-System/.env
   ```
4. Set up the server: `bash ~/KCQ-Ferry-Ticketing-System/config/server-setup.sh`
5. Deploy: `bash ~/KCQ-Ferry-Ticketing-System/config/deploy.sh`
6. Create the first admin login:
   ```
   cd ~/KCQ-Ferry-Ticketing-System && venv/bin/python manage.py createsuperuser
   ```
7. In the PayMongo dashboard, add a webhook for `checkout_session.payment.paid` pointing to
   `https://api.kcq-express.co/api/public/payments/paymongo/webhook/` and put its secret in `.env`
   (`PAYMONGO_WEBHOOK_SECRET`), then run `deploy.sh` again.

## Every update after that

Push your code to the branches above, then on the server:
```
bash ~/KCQ-Ferry-Ticketing-System/config/deploy.sh
```

## If something is wrong

- Backend logs: `sudo journalctl -u kcq -n 100`
- Nginx errors: `sudo tail -n 50 /var/log/nginx/error.log`
- Restart backend: `sudo systemctl restart kcq`
