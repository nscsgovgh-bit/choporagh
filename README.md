# Chopora - food ordering site (Flask)

Delivery-only ordering for Kumasi. Customers pay by MTN MoMo; **you confirm each payment by hand**
in the admin page after seeing the MoMo SMS.

## Run on your computer
```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # then set SECRET_KEY and ADMIN_PATH
flask --app wsgi create-admin yourname   # password + scan QR with an authenticator app
flask --app wsgi run
```
1. Open `http://127.0.0.1:5000/<ADMIN_PATH>/login`, log in (password + 6-digit code).
2. **Settings**: enter the MoMo number, the name on the account, delivery fee, then save.
   Customers cannot order until the MoMo number and name are set.
3. **Menu**: set real prices; add options (e.g. Chicken +GH₵20) so totals are right.

Tests: `pip install pytest && pytest -q tests`

## Go live checklist (Ubuntu)
- Postgres: `DATABASE_URL=postgresql+psycopg2://...` (and `pip install psycopg2-binary`)
- Redis for rate limits with several workers: `RATELIMIT_STORAGE_URI=redis://localhost:6379` (`pip install redis`)
- `.env`: `FORCE_HTTPS=1`, `BEHIND_PROXY=1`, long random `SECRET_KEY`, unguessable `ADMIN_PATH`; `chmod 600 .env`
- Nginx + Let's Encrypt: `deploy/nginx.conf`; run app with systemd: `deploy/chopora.service`
- Firewall: `ufw allow OpenSSH && ufw allow 80,443/tcp && ufw enable`; `apt install fail2ban unattended-upgrades`
- SSH keys only, root login off; database not exposed publicly; daily `pg_dump` backups kept off the server
- Keep dependencies updated (`pip list --outdated`)

## Daily payment check (how verification works)
Order shows "Check payment" -> compare amount + Transaction ID + sender number with your MoMo SMS/statement
(never a screenshot) -> tick the box -> Confirm. A transaction ID can only be used once.

## Not included yet
SMS/OTP phone check, automatic MoMo confirmation (needs a registered business + MTN MoMo API or an
aggregator), SMS alerts to you (the admin page beeps while open), multiple staff roles.
