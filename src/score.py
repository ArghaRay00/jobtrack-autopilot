"""JD fit scoring — rates each new autopilot thread against the candidate profile (1-10).

Haiku reads the JD/email and returns:
  score     : 1-10
  strengths : what matches well
  gaps      : what's missing or weak

Stored in threads.fit_score + threads.fit_gaps.
P0/P1 threads with score < 5 get priority downgraded to P2 automatically.

Call via sync (auto) or directly:
    .venv/bin/python -m src.score [--all]
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import anthropic

from .config import cfg

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "jobtrack.db"

SCORE_PROMPT = """You are a recruiter match scorer. Rate this job opportunity against the candidate profile.

=== CANDIDATE ===
{profile}

=== JOB (from email) ===
Subject: {subject}
Body:
{body}

Return ONLY a JSON object:
{{
  "score": <integer 1-10>,
  "strengths": ["<what matches>", ...],
  "gaps": ["<what's missing or weak>", ...],
  "verdict": "<one sentence: why this score>"
}}

Scoring guide:
9-10: Near-perfect match, candidate has all required skills
7-8:  Strong match, 1-2 minor gaps
5-6:  Moderate match, some key gaps but candidate can grow
3-4:  Weak match, significant skill mismatch
1-2:  Poor fit, fundamentally wrong stack or level

Return ONLY the JSON. No preamble.
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def score_thread(client: anthropic.Anthropic, conn: sqlite3.Connection, thread_id: str) -> dict | None:
    """Score a single thread. Returns result dict or None if skipped."""
    thread = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
    if not thread:
        return None
    if thread["fit_score"] is not None:
        return None  # already scored

    # Get the raw email body
    link = conn.execute("SELECT gmail_id FROM links WHERE thread_id = ?", (thread_id,)).fetchone()
    body = ""
    subject = thread["role"] or thread["company"] or ""
    if link:
        raw = conn.execute("SELECT subject, plaintext_body, snippet FROM raw_threads WHERE gmail_thread_id = ?",
                           (link["gmail_id"],)).fetchone()
        if raw:
            subject = raw["subject"] or subject
            body = (raw["plaintext_body"] or raw["snippet"] or "")[:6000]

    if not body and not subject:
        return None

    prompt = SCORE_PROMPT.format(
        profile=cfg.profile_blob(),
        subject=subject,
        body=body,
    )
    try:
        msg = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=400,
            temperature=0,
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(b.text for b in msg.content if hasattr(b, "text"))
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return None
        result = json.loads(m.group(0))
    except Exception as e:
        return {"error": str(e)}

    score = result.get("score")
    gaps = result.get("gaps") or []
    strengths = result.get("strengths") or []

    conn.execute(
        "UPDATE threads SET fit_score = ?, fit_gaps = ? WHERE id = ?",
        (score, json.dumps(gaps), thread_id),
    )

    # Auto-downgrade weak fits: P1 → P2 if score < 5
    if score and score < 5:
        current = dict(thread)
        if current.get("priority") == "P1" and current.get("origin") == "autopilot":
            conn.execute("UPDATE threads SET priority = 'P2' WHERE id = ?", (thread_id,))

    conn.execute(
        "INSERT INTO action_log (at, kind, thread_id, payload, result) VALUES (?,?,?,?,?)",
        (_now(), "fit_score", thread_id,
         json.dumps({"subject": subject[:100]}),
         json.dumps({"score": score, "strengths": strengths, "gaps": gaps})),
    )
    return result


def run(thread_ids: list[str] | None = None, score_all: bool = False) -> dict:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return {"error": "ANTHROPIC_API_KEY not set"}
    client = anthropic.Anthropic(api_key=key)
    from . import migrate as _migrate
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    _migrate.apply(conn)

    if thread_ids:
        targets = thread_ids
    elif score_all:
        targets = [r["id"] for r in conn.execute("SELECT id FROM threads WHERE origin='autopilot'").fetchall()]
    else:
        # Only unscored autopilot threads
        targets = [r["id"] for r in conn.execute(
            "SELECT id FROM threads WHERE origin='autopilot' AND fit_score IS NULL"
        ).fetchall()]

    scored = 0
    skipped = 0
    errors = 0
    for tid in targets:
        result = score_thread(client, conn, tid)
        if result is None:
            skipped += 1
        elif "error" in result:
            errors += 1
        else:
            scored += 1

    conn.commit()
    conn.close()
    return {"scored": scored, "skipped": skipped, "errors": errors}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="Re-score all autopilot threads")
    args = ap.parse_args()
    import json as _json
    print(_json.dumps(run(score_all=args.all), indent=2))
