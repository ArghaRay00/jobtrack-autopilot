# jobtrack

Personal job-search autopilot. Gmail in, classified pipeline out, Telegram in your pocket. Designed to run unattended on a small VPS.

## What it does

| Module | What |
|---|---|
| **Ingest** | Gmail OAuth → pulls recruiter threads every 30 min |
| **Classify** | ATS/staffing domain rules → Haiku 4.5 → company/role/stage/priority + salary extraction |
| **JD Fit Score** | Haiku scores each new lead 1-10 against the candidate profile + flags gaps; weak fits auto-downgrade P1 → P2 |
| **Dashboard** | Static HTML behind a Cloudflare Tunnel + Access policy |
| **Draft** | Haiku writes reply bodies in the candidate's configured voice → Gmail Drafts (never auto-sends); leave-aware slots injected |
| **Draft Alert** | Telegram preview the moment a draft is created — inline approve/reject buttons |
| **Morning Brief** | 7:30am IST Mon-Fri — P0 actions, stale threads, upcoming interviews, comp signals → Telegram |
| **Ghost Detector** | Threads silent 7+ days → nudge draft auto-created in Gmail + Telegram alert; max 2 nudges/thread, idempotent |
| **Pre-interview Brief** | 30 min before any INTERVIEW_SCHEDULED → company brief, STAR stories, fit gaps, watch-fors → Telegram |
| **Knowledge sync** | Optional: exports `pipeline.md` / `stale.md` / `closed.md` to a configured directory + git push (off by default) |
| **Prep auto-gen** | On new INTERVIEW/ASSESSMENT, Haiku generates a company-specific prep doc |
| **Digest** | Daily 9am — full pipeline summary with stale count and needs-review |

## Guardrails

- Never auto-sends email — drafts only, human approves in Gmail or via Telegram inline buttons
- Never modifies calendar (Phase 8 will add read-only Calendar OAuth)
- Never proposes any date inside `leave_blocks` or `travel_days` from `config.yaml`
- Ghost nudges capped at 2 per thread, idempotent (no double-drafts on partial failure)
- Drafts skipped on threads where the candidate spoke last (`who_replied_last == "candidate"`)
- All actions logged to the `action_log` table
- No AI attribution in any output

## Configuration

Personal facts live in `config.yaml` (gitignored copy at `secrets/config.yaml`).
The example template at `config.yaml.example` shows every field.

| Section | What |
|---|---|
| `candidate` | Email (the Gmail account jobtrack monitors), name, optional contact details |
| `profile` | Years, stack, target roles, comp expectation — fed to the JD-fit scorer |
| `voice` | Email style rules + sample replies for the draft generator |
| `work_history`, `side_projects` | Grounding for the prep-doc generator |
| `leave_blocks`, `travel_days` | Date windows the system must never propose |
| `infra` | Dashboard domain, VPS paths, optional knowledge-sync target |

Setup walkthrough: [`SETUP.md`](SETUP.md). Deployment notes: [`deploy/README.md`](deploy/README.md).

## Layout

```
src/
  auth.py         Gmail OAuth bootstrap
  ingest.py       Gmail → raw_threads
  classify.py     rules + Haiku → classification JSON + salary extraction
  score.py        JD fit scoring (1-10) against candidate profile
  nudge.py        Ghost detector + auto-nudge draft generator (idempotent)
  slots.py        Leave-aware interview slot generator (calendar-aware in Phase 8)
  sync.py         Orchestrator: ingest → classify → populate → score → nudge → knowledge-sync → alerts
  build.py        SQLite → static HTML dashboard (read-only — never wipes DB)
  draft.py        Haiku drafts → Gmail Drafts (with smart slots + Telegram preview)
  prep_gen.py     Auto-generate prep docs for upcoming interviews
  helix_sync.py   Optional: export pipeline.md/stale.md/closed.md to a knowledge dir
  alert.py        Telegram — stage alerts, morning brief, pre-interview brief, draft notifications
  config.py       Loads secrets/config.yaml
  migrate.py      DB column migrations; re-applied on every connection open
  noise.py        Sender domain blocklist
  schema.sql      tables: threads, raw_threads, links, stage_history, action_log
  templates/      Jinja2 HTML
seed/
  threads.example.yaml  Hand-curated pipeline schema (always wins over autopilot)
  threads.yaml          Your real pipeline (gitignored)
prep/
  _example/             Public examples (committed)
  *.md                  Your prep docs (gitignored)
deploy/                 VPS cron script + CF Pages deploy hooks
secrets/                OAuth creds, token, config.yaml (gitignored)
config.yaml.example     Personal-config template
```

## Cron schedule (VPS)

| When | Mode | What |
|---|---|---|
| Every 30 min | `sync` | Ingest → classify → score → ghost-check → knowledge-sync → alerts (flocked against concurrent runs) |
| Mon-Fri 7:30am IST | `brief` | Morning brief to Telegram |
| Daily 9am IST | `digest` | Pipeline summary digest |
| Hourly | `interview-check` | Pre-interview brief if interview is today/tomorrow |
| Mon-Fri 6pm IST | `ghost` | Ghost detection sweep |
| On demand | `drafts` | Generate up to 5 Gmail drafts |
| On demand | `score` | Score unscored autopilot threads |
| On demand | `full` | Full 180-day reclassify sweep |

## Schema — `threads` (20 columns)

| Column | Type | What |
|---|---|---|
| id, company, unit, role | TEXT | Identity |
| priority | P0–P3 | Urgency |
| stage | TEXT | Pipeline stage |
| source_name, source_email, source_type | TEXT | Recruiter info |
| first_contact, last_activity | DATE | Timeline |
| next_action, next_due | TEXT | What's pending |
| fit_score | INTEGER | 1–10 JD fit vs candidate profile |
| fit_gaps | TEXT JSON | What's missing for this role |
| salary_mentioned | TEXT | Extracted comp from email |
| nudge_count | INTEGER | Nudges sent (cap 2) |
| origin | TEXT | `seed` or `autopilot` |

`raw_threads` carries `who_replied_last` so drafters skip threads where the candidate spoke last.

## OAuth

While the Gmail OAuth client is in **Testing** mode, refresh tokens expire every ~7 days. Re-auth ritual:

```
.venv/bin/python src/auth.py
scp secrets/token.json <vps>:<APP_PATH>/secrets/
```

Long-term fix: push the OAuth client to **In Production** (requires Google verification of the `gmail.modify` scope — multi-week process).

## Phases

- **1–5**  ingest, classify, dashboard, Telegram, drafts, knowledge-sync, prep-gen, VPS deploy
- **6**    JD fit scoring, salary extraction, ghost detection, morning brief, smart slots, draft preview alerts, pre-interview brief, `migrate.py`
- **7**    Telegram inline draft approve/reject (no need to open Gmail)
- **8**    Google Calendar OAuth (read busy/free, block on confirm, conflict detection)
- **9**    Job-board scraper (Naukri / LinkedIn) for proactive lead discovery
- **10**   Voice learning loop (diff sent vs drafted, retune voice model)
- **Backlog** Per-thread pre-interview brief via Haiku (currently hardcoded generic prep)
