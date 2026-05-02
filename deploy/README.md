# jobtrack — VPS + Cloudflare deploy

Replace placeholders with your own values:

| Placeholder | Example | Where it comes from |
|---|---|---|
| `<VPS_USER>` | `ubuntu` | `infra.vps_user` in `config.yaml` |
| `<VPS_HOST>` | your VPS hostname or SSH alias | — |
| `<APP_PATH>` | `/home/ubuntu/infra/apps/jobtrack` | `infra.vps_app_path` |
| `<DASHBOARD_DOMAIN>` | `jobs.example.com` | `infra.dashboard_domain` |
| `<ALLOWED_EMAIL>` | the Gmail address jobtrack monitors | `candidate.email` |

## One-time VPS setup

```bash
ssh <VPS_USER>@<VPS_HOST>
cd ~/infra/apps
git clone <repo-url> jobtrack
cd jobtrack
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp deploy/.env.example .env
# fill in ANTHROPIC_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, CLOUDFLARE_*
cp config.yaml.example secrets/config.yaml
# edit secrets/config.yaml with your values
```

Copy `secrets/credentials.json` + `secrets/token.json` from your local box
(or run `src/auth.py` directly on the VPS in headless mode):

```bash
scp -r secrets <VPS_USER>@<VPS_HOST>:<APP_PATH>/
```

Install wrangler (for CF Pages):
```bash
npm install -g wrangler
```

## Crontab

```bash
crontab -e
```

```cron
# jobtrack — ingest + classify + rebuild every 30 min (flock prevents concurrent runs)
*/30 * * * * <APP_PATH>/deploy/vps-cron.sh sync >> <APP_PATH>/logs/cron.log 2>&1

# Mon-Fri 7:30am IST morning brief (2:00 AM UTC)
0 2 * * 1-5 <APP_PATH>/deploy/vps-cron.sh brief >> <APP_PATH>/logs/cron.log 2>&1

# Daily 9am IST digest (3:30 AM UTC)
30 3 * * * <APP_PATH>/deploy/vps-cron.sh digest >> <APP_PATH>/logs/cron.log 2>&1

# Mon-Fri 6pm IST ghost-detection sweep (12:30 PM UTC)
30 12 * * 1-5 <APP_PATH>/deploy/vps-cron.sh ghost >> <APP_PATH>/logs/cron.log 2>&1

# Hourly pre-interview brief (fires when an interview is today/tomorrow)
0 * * * * <APP_PATH>/deploy/vps-cron.sh interview-check >> <APP_PATH>/logs/cron.log 2>&1
```

Logrotate (`/etc/logrotate.d/jobtrack`):

```
<APP_PATH>/logs/cron.log {
    daily
    rotate 7
    missingok
    notifempty
    su <VPS_USER> <VPS_USER>
    copytruncate
}
```

## Cloudflare Pages project (one-time)

1. Create CF Pages project: connect to your repo (or use direct-upload via wrangler).
2. Build command: blank (cron runs wrangler deploy from VPS).
3. Output dir: `dist`

## Cloudflare Access (lock down the dashboard)

1. CF dashboard → Zero Trust → Access → Applications → Add application
2. Type: Self-hosted. Domain: `<DASHBOARD_DOMAIN>`
3. Identity provider: Google (OAuth) or one-time-pin via email
4. Policy: **Allow only** `<ALLOWED_EMAIL>`
5. Session duration: 30 days

## Verify

```bash
# Trigger sync manually
./deploy/vps-cron.sh sync

# Send a test digest
./deploy/vps-cron.sh digest

# Tail log
tail -f <APP_PATH>/logs/cron.log
```

## Rollback

- `git log` → pick previous commit → `git checkout <sha>` → re-run cron script once to redeploy prior build.
- CF Pages keeps deployment history at dash.cloudflare.com → Pages → <project> → Deployments.
