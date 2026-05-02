# jobtrack — one-time setup

## 1. Clone & install

```bash
git clone <repo-url> jobtrack
cd jobtrack
python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## 2. Personal config

```bash
cp config.yaml.example secrets/config.yaml
# edit secrets/config.yaml — fill in candidate, profile, voice, leave blocks, infra paths
```

`secrets/` is gitignored. Never commit your real config.

## 3. Pipeline seed (optional)

If you want to hand-curate threads (rather than relying entirely on Gmail
classification), copy the example and fill it in:

```bash
cp seed/threads.example.yaml seed/threads.yaml
# edit seed/threads.yaml with your real pipeline
```

`seed/threads.yaml` is gitignored.

## 4. Gmail OAuth

### a. Create an OAuth client at Google Cloud Console

1. <https://console.cloud.google.com/apis/credentials>
2. Create a project (e.g. `jobtrack`), then **Create Credentials → OAuth client ID**.
   - Application type: **Desktop app**
3. Download the JSON; save as `secrets/credentials.json`.

### b. Enable the Gmail API

1. <https://console.cloud.google.com/apis/library/gmail.googleapis.com>
2. Click **Enable**.

### c. Run the OAuth flow

```bash
.venv/bin/python src/auth.py
```

A browser window opens. Log in with the Gmail account from
`candidate.email` in your config and approve the scopes
(`gmail.readonly` + `gmail.modify` — modify is needed for Drafts; the
system never auto-sends). `secrets/token.json` is written.

> **Note:** while the OAuth client is in **Testing** mode, refresh tokens
> expire every ~7 days. Push to **In Production** to remove the limit.

## 5. Anthropic API key

```bash
export ANTHROPIC_API_KEY='sk-ant-...'
```

Add to `~/.zshrc` (or your shell rc) so it persists. The classifier and
draft generator use `claude-haiku-4-5-20251001` (~$0.001 per thread).

## 6. First sync

```bash
.venv/bin/python -m src.sync --since 90d
```

This will:
1. Fetch ~100 Gmail threads matching recruiter patterns (90 days back)
2. Filter noise (80% dropped before any LLM call)
3. Classify survivors with rules + Haiku
4. Merge with `seed/threads.yaml` into the `threads` table
5. Score JD fit, ghost-detect, draft replies, export pipeline.md
6. Rebuild `dist/index.html`

## 7. View the dashboard

```bash
.venv/bin/python -m http.server 8765 --directory dist
```

Open <http://localhost:8765/>.

## Commands

| What | How |
|---|---|
| Full sync | `.venv/bin/python -m src.sync` |
| Just ingest | `.venv/bin/python -m src.ingest --since 30d` |
| Just classify pending | `.venv/bin/python -m src.classify` |
| Re-classify everything | `.venv/bin/python -m src.classify --reclassify` |
| Rebuild dashboard only | `.venv/bin/python -c 'from src import build; build.render()'` |
| Generate drafts (max 5) | `.venv/bin/python -m src.draft` |
| Score new threads | `.venv/bin/python -m src.score` |
| Ghost-detect + nudge | `.venv/bin/python -m src.nudge` |
| Inspect DB | `sqlite3 jobtrack.db` |
| Latest actions | `sqlite3 jobtrack.db 'SELECT at, kind, result FROM action_log ORDER BY id DESC LIMIT 20'` |

## Layout

```
jobtrack/
├── src/
│   ├── auth.py         Gmail OAuth bootstrap
│   ├── ingest.py       Gmail → raw_threads
│   ├── classify.py     rules + Haiku → classification JSON + salary
│   ├── score.py        JD fit (1-10) vs candidate profile
│   ├── nudge.py        ghost detector + auto-nudge drafts
│   ├── slots.py        leave-aware interview slot generator
│   ├── draft.py        Haiku → Gmail Drafts (never auto-sends)
│   ├── prep_gen.py     auto-generated prep docs for upcoming interviews
│   ├── alert.py        Telegram alerts + briefs
│   ├── helix_sync.py   optional knowledge-base export (config-toggled)
│   ├── sync.py         orchestrator
│   ├── build.py        render dashboard HTML
│   ├── config.py       loads secrets/config.yaml
│   ├── migrate.py      schema migrations
│   ├── noise.py        sender/subject blocklist
│   ├── schema.sql      tables
│   └── templates/      Jinja2
├── seed/
│   ├── threads.example.yaml   schema reference (committed)
│   └── threads.yaml           your pipeline (gitignored)
├── prep/
│   ├── _example/              public examples (committed)
│   └── *.md                   your prep docs (gitignored)
├── deploy/                    VPS cron + CF Pages deploy hooks
├── secrets/                   OAuth creds + config.yaml (gitignored)
├── config.yaml.example
├── requirements.txt
└── SETUP.md
```
