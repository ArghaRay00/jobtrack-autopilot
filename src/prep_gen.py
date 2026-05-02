"""Auto-generate prep docs when a new INTERVIEW_SCHEDULED or ASSESSMENT lands.

For each active thread at those stages that doesn't already have a prep_file:
  1. Pull JD / email body for context
  2. Haiku writes a tight prep doc: company brief, stack to revise, likely interview topics,
     STAR stories to reuse, red flags
  3. Save to prep/{company_slug}_prep.md
  4. Attach prep_file to the thread + rebuild

Voice constraints (config-driven):
  - Honest about gaps
  - Uses the candidate's real projects from work_history config
  - Never fabricates; if unsure, says so

Call:
    .venv/bin/python -m src.prep_gen [--thread <id>]
"""
from __future__ import annotations

import argparse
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
PREP = ROOT / "prep"


def _slug(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s[:40] or "unknown"


def _existing_prep(company_slug: str) -> Path | None:
    for ext in (".md", ".html"):
        p = PREP / f"{company_slug}_auto_prep{ext}"
        if p.exists():
            return p
    return None


def _gather_thread_context(conn: sqlite3.Connection, thread: dict) -> str:
    """Pull raw thread body(ies) linked to this thread for JD context."""
    link_rows = conn.execute("SELECT gmail_id FROM links WHERE thread_id = ?", (thread["id"],)).fetchall()
    if not link_rows:
        return thread.get("notes") or ""
    bodies = []
    for r in link_rows:
        raw = conn.execute(
            "SELECT subject, plaintext_body FROM raw_threads WHERE gmail_thread_id = ?",
            (r["gmail_id"],),
        ).fetchone()
        if raw:
            bodies.append(f"Subject: {raw['subject']}\n\n{raw['plaintext_body'] or ''}")
    return "\n\n---\n\n".join(bodies)[:8000]


def _generate_prep(client: anthropic.Anthropic, thread: dict, context_blob: str) -> str:
    voice = cfg.voice.get("prep_doc_style") or ""
    sys = f"{voice}\n\n{cfg.background_blob()}\n"
    prompt = f"""\
Generate a prep doc for this upcoming interview/assessment.

Company: {thread.get('company')}
Unit: {thread.get('unit') or '-'}
Role: {thread.get('role') or '-'}
Stage: {thread.get('stage')}
Source: {thread.get('source_name') or '-'}
Existing notes: {thread.get('notes') or '-'}

Context from email thread (JD, recruiter notes):
{context_blob}

Return a full markdown document starting with '# {thread.get('company')} — prep'.
"""
    msg = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=2500,
        temperature=0.3,
        system=sys,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(b.text for b in msg.content if hasattr(b, "text")).strip()


def run(thread_id: str | None = None, overwrite: bool = False) -> dict:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return {"error": "ANTHROPIC_API_KEY not set"}
    client = anthropic.Anthropic(api_key=key)

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    if thread_id:
        rows = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM threads WHERE stage IN ('INTERVIEW_SCHEDULED','ASSESSMENT') "
            "AND (prep_file IS NULL OR prep_file = '' OR prep_file LIKE '%_auto_prep%')"
        ).fetchall()

    results = []
    for t in rows:
        t = dict(t)
        company_slug = _slug(t.get("company") or "")
        existing = _existing_prep(company_slug)
        if existing and not overwrite:
            results.append({"thread": t["id"], "skipped": True, "existing": str(existing)})
            continue
        ctx = _gather_thread_context(conn, t)
        try:
            body = _generate_prep(client, t, ctx)
        except Exception as e:
            results.append({"thread": t["id"], "error": str(e)})
            continue
        path = PREP / f"{company_slug}_auto_prep.md"
        path.write_text(body)
        # wire prep_file on thread (points to rendered html)
        conn.execute(
            "UPDATE threads SET prep_file = ? WHERE id = ?",
            (f"prep/{company_slug}_auto_prep.html", t["id"]),
        )
        conn.execute(
            "INSERT INTO action_log (at, kind, thread_id, payload, result) VALUES (?,?,?,?,?)",
            (datetime.now(timezone.utc).isoformat(), "prep_gen", t["id"],
             json.dumps({"company": t.get("company")}),
             json.dumps({"path": str(path), "chars": len(body)})),
        )
        results.append({"thread": t["id"], "generated": str(path)})

    conn.commit()
    conn.close()
    return {"generated": sum(1 for r in results if r.get("generated")),
            "skipped": sum(1 for r in results if r.get("skipped")),
            "errors": [r for r in results if r.get("error")],
            "results": results}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--thread", help="Specific thread id to regenerate")
    ap.add_argument("--overwrite", action="store_true")
    args = ap.parse_args()
    print(json.dumps(run(args.thread, args.overwrite), indent=2))
