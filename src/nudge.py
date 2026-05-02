"""Ghost detector + nudge draft generator.

Finds threads where:
  - Stage is active (not REJECTED/GHOSTED/PASSIVE/OFFER)
  - Priority P0 or P1
  - Last activity > GHOST_DAYS ago
  - nudge_count < MAX_NUDGES (don't spam)

For each ghost thread:
  1. Drafts a short nudge email to Gmail Drafts
  2. Fires a Telegram alert: "MUFG silent 8 days — nudge drafted, check Gmail"

Call via sync (auto, daily) or directly:
    .venv/bin/python -m src.nudge [--dry-run]
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import anthropic

from .auth import get_service
from .config import cfg
from . import alert as _alert

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "jobtrack.db"

GHOST_DAYS = 7
MAX_NUDGES = 2   # stop nudging after this many (avoid harassment)

NUDGE_PROMPT = """Write a very short, polite follow-up email to a recruiter.

Context:
- Company: {company}
- Role: {role}
- Last contact was ~{days} days ago
- Stage: {stage}
- Original thread subject: {subject}

Voice:
{voice}
Additional rules for nudges:
- 1-2 lines max. Genuinely brief.
- "Just following up on the below" is the floor.
- No desperation, no over-apologising.

Return ONLY the body text.
"""


def _compute_ghost_threads(conn: sqlite3.Connection) -> list[dict]:
    cutoff = (date.today() - timedelta(days=GHOST_DAYS)).isoformat()
    rows = conn.execute(
        """
        SELECT * FROM threads
        WHERE stage NOT IN ('REJECTED','GHOSTED','PASSIVE','OFFER')
          AND priority IN ('P0','P1','P2')
          AND (last_activity IS NULL OR last_activity < ?)
          AND (nudge_count IS NULL OR nudge_count < ?)
        ORDER BY last_activity
        """,
        (cutoff, MAX_NUDGES),
    ).fetchall()
    return [dict(r) for r in rows]


def run(dry_run: bool = False) -> dict:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return {"error": "ANTHROPIC_API_KEY not set"}
    client = anthropic.Anthropic(api_key=key)
    from . import migrate as _migrate
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    _migrate.apply(conn)

    ghosts = _compute_ghost_threads(conn)
    if not ghosts:
        conn.close()
        return {"ghosts": 0, "drafted": 0}

    svc = None if dry_run else get_service()
    drafted = 0
    alerts = []

    from .draft import _create_draft, _existing_draft_for

    for t in ghosts:
        last = t.get("last_activity") or ""
        days_silent = (date.today() - date.fromisoformat(last)).days if last else GHOST_DAYS

        # Get raw thread for subject
        link = conn.execute("SELECT gmail_id FROM links WHERE thread_id = ?", (t["id"],)).fetchone()
        subject = f"Re: {t.get('role') or t.get('company') or 'position'}"
        gmail_id = None
        who_last = None
        if link:
            raw = conn.execute(
                "SELECT gmail_thread_id, subject, who_replied_last FROM raw_threads WHERE gmail_thread_id = ?",
                (link["gmail_id"],),
            ).fetchone()
            if raw:
                gmail_id = raw["gmail_thread_id"]
                who_last = raw["who_replied_last"]
                if raw["subject"]:
                    subject = raw["subject"] if raw["subject"].lower().startswith("re:") else f"Re: {raw['subject']}"

        # Don't nudge a recruiter when we were the last to speak — they're not ghosting yet
        if who_last == "candidate":
            continue

        # Idempotency: if a draft already exists on this thread, skip
        if not dry_run and svc and gmail_id and _existing_draft_for(svc, gmail_id):
            continue

        prompt = NUDGE_PROMPT.format(
            company=t.get("company") or "the company",
            role=t.get("role") or "the role",
            days=days_silent,
            stage=t.get("stage") or "pending",
            subject=subject,
            voice=cfg.voice.get("email_style") or "",
        )

        try:
            msg = client.messages.create(
                model="claude-haiku-4-5-20251001",
                max_tokens=200,
                temperature=0.2,
                messages=[{"role": "user", "content": prompt}],
            )
            body = "".join(b.text for b in msg.content if hasattr(b, "text")).strip()
        except Exception:
            continue

        if dry_run:
            print(f"[DRY RUN] Nudge for {t.get('company')} ({days_silent}d silent):\n{body}\n")
            drafted += 1
            continue

        if svc and gmail_id:
            # Increment counter BEFORE the Gmail call so a partial-failure (draft created
            # but commit lost) doesn't lead to a second nudge on the next run.
            conn.execute(
                "UPDATE threads SET nudge_count = COALESCE(nudge_count, 0) + 1 WHERE id = ?",
                (t["id"],),
            )
            conn.commit()
            try:
                _create_draft(svc, gmail_id, body)
            except Exception:
                continue
            drafted += 1
            alerts.append({
                "company": t.get("company"),
                "days": days_silent,
                "stage": t.get("stage"),
                "preview": body[:120],
            })

    conn.commit()
    conn.close()

    # Fire Telegram alerts
    if alerts:
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        chat_id = os.environ.get("TELEGRAM_CHAT_ID")
        if token and chat_id:
            for a in alerts:
                text = (
                    f"👻 <b>Ghost detected: {a['company']}</b>\n"
                    f"Silent {a['days']} days · {a['stage']}\n\n"
                    f"Nudge drafted in Gmail:\n<i>{a['preview']}…</i>"
                )
                try:
                    _alert._post(token, chat_id, text)
                except Exception:
                    pass

    return {"ghosts": len(ghosts), "drafted": drafted}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    print(json.dumps(run(dry_run=args.dry_run), indent=2))
