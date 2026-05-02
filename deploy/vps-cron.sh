#!/usr/bin/env bash
# See deploy/README.md for the full crontab. Set APP_DIR via environment or
# edit the default below to match your VPS layout.

set -euo pipefail

APP_DIR="${JOBTRACK_APP_DIR:-/home/ubuntu/infra/apps/jobtrack}"
cd "$APP_DIR"

# shellcheck disable=SC1091
source .venv/bin/activate

# shellcheck disable=SC1091
source "$APP_DIR/.env"

MODE="${1:-sync}"

echo "---"
echo "$(date -Iseconds) mode=$MODE"

case "$MODE" in
  sync)
    # sync.run() calls build.render() internally — do NOT also invoke
    # src/build.py here. Its main() rebuilds the DB from seed only and would
    # silently delete every autopilot row + Phase 6 column.
    # flock: serialize concurrent sync runs; if a sync is already in flight,
    # this one exits immediately rather than fighting the SQLite write lock.
    flock -n /tmp/jobtrack-sync.lock python -m src.sync --since 30d --max 200 || {
      echo "$(date -Iseconds) sync skipped: another run holds the lock"
      exit 0
    }
    ;;
  full)
    python -m src.sync --since 180d --max 500 --reclassify
    ;;
  brief)
    python -c "
import sqlite3
from src import alert, migrate
migrate.run()
conn = sqlite3.connect('jobtrack.db'); conn.row_factory = sqlite3.Row
print(alert.send_morning_brief(conn))
conn.close()
"
    ;;
  digest)
    python -c "
import sqlite3
from src import alert
conn = sqlite3.connect('jobtrack.db'); conn.row_factory = sqlite3.Row
active = [dict(r) for r in conn.execute(\"SELECT * FROM threads WHERE stage NOT IN ('REJECTED','GHOSTED','PASSIVE')\")]
stale = alert.compute_stale(conn, days=5)
nr = conn.execute(\"SELECT COUNT(*) FROM raw_threads WHERE classification IS NOT NULL\").fetchone()[0]
conn.close()
print(alert.send_digest(active, stale, nr))
"
    ;;
  interview-check)
    python -c "
import sqlite3
from src import alert, migrate
migrate.run()
conn = sqlite3.connect('jobtrack.db'); conn.row_factory = sqlite3.Row
from datetime import date, timedelta
today = date.today().isoformat()
tomorrow = (date.today() + timedelta(days=1)).isoformat()
interviews = [dict(r) for r in conn.execute(
    \"SELECT * FROM threads WHERE stage='INTERVIEW_SCHEDULED' AND next_due IN (?,?)\",
    (today, tomorrow)
).fetchall()]
for t in interviews:
    alert.send_pre_interview_brief(t)
conn.close()
print(f'checked {len(interviews)} interviews')
"
    ;;
  ghost)
    python -m src.nudge
    ;;
  drafts)
    python -m src.draft --max 5
    ;;
  score)
    python -m src.score
    ;;
  *)
    echo "unknown mode: $MODE"
    exit 1
    ;;
esac

# Deploy dashboard to Cloudflare Pages if creds are present
if [[ -n "${CLOUDFLARE_API_TOKEN:-}" && -n "${CLOUDFLARE_ACCOUNT_ID:-}" ]]; then
  cd "$APP_DIR/dist"
  wrangler pages deploy . --project-name="${CLOUDFLARE_PAGES_PROJECT:-jobtrack}" --branch=main --commit-dirty=true
fi

echo "$(date -Iseconds) done"
