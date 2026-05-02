#!/usr/bin/env python3
"""jobtrack: YAML seed → SQLite → static HTML dashboard."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import markdown
import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import cfg

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "seed" / "threads.yaml"
DB = ROOT / "jobtrack.db"
SCHEMA = ROOT / "src" / "schema.sql"
TEMPLATES = ROOT / "src" / "templates"
PREP = ROOT / "prep"
DIST = ROOT / "dist"
GMAIL_THREAD_URL = "https://mail.google.com/mail/u/0/#inbox/{tid}"


def load_seed() -> dict:
    with SEED.open() as f:
        return yaml.safe_load(f)


def rebuild_db(data: dict) -> None:
    """DEPRECATED — destroys live DB. Phase 1 leftover. sync.populate_threads is
    the only sanctioned writer now. Kept here only so any caller hits the guard."""
    raise RuntimeError(
        "build.rebuild_db() is destructive (drops jobtrack.db). "
        "Use src.sync.run() — it calls build.render() internally."
    )
    if DB.exists():  # noqa: unreachable
        DB.unlink()
    conn = sqlite3.connect(DB)
    conn.executescript(SCHEMA.read_text())
    for t in data["threads"]:
        row = {k: t.get(k) for k in (
            "id","company","unit","role","priority","stage","source_name","source_email",
            "source_type","first_contact","last_activity","next_action","next_due","prep_file","notes"
        )}
        for k, v in row.items():
            if hasattr(v, "isoformat"):
                row[k] = v.isoformat()
        conn.execute(
            """INSERT INTO threads
               (id, company, unit, role, priority, stage, source_name, source_email,
                source_type, first_contact, last_activity, next_action, next_due, prep_file, notes)
               VALUES (:id,:company,:unit,:role,:priority,:stage,:source_name,:source_email,
                       :source_type,:first_contact,:last_activity,:next_action,:next_due,:prep_file,:notes)""",
            row,
        )
        for link in t.get("links") or []:
            conn.execute(
                "INSERT INTO links(thread_id, label, gmail_id) VALUES (?,?,?)",
                (t["id"], link["label"], link["gmail_id"]),
            )
    conn.commit()
    conn.close()


def fetch_threads() -> list[dict]:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute("SELECT * FROM threads")]
    for r in rows:
        links = conn.execute(
            "SELECT label, gmail_id FROM links WHERE thread_id = ?", (r["id"],)
        ).fetchall()
        r["links"] = [
            {"label": lab, "gmail_id": gid, "url": GMAIL_THREAD_URL.format(tid=gid)}
            for lab, gid in links
        ]
    conn.close()
    return rows


def fetch_pending_drafts() -> list[dict]:
    """Draft-created actions in the last 72h — surface so user remembers to approve."""
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT al.at, al.gmail_thread_id, al.payload, al.result,
               rt.subject, rt.senders
        FROM action_log al
        LEFT JOIN raw_threads rt ON rt.gmail_thread_id = al.gmail_thread_id
        WHERE al.kind = 'draft_created'
          AND al.at >= datetime('now','-3 days')
        ORDER BY al.at DESC
        """
    ).fetchall()
    out = []
    for r in rows:
        try:
            senders = json.loads(r["senders"] or "[]") if r["senders"] else []
        except Exception:
            senders = []
        out.append({
            "at": r["at"],
            "gmail_thread_id": r["gmail_thread_id"],
            "subject": r["subject"] or "(no subject)",
            "sender": senders[0] if senders else "",
            "url": GMAIL_THREAD_URL.format(tid=r["gmail_thread_id"]) if r["gmail_thread_id"] else "",
        })
    conn.close()
    return out


def fetch_stale() -> list[dict]:
    """Active pipeline threads silent for 5+ days."""
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT * FROM threads
        WHERE stage NOT IN ('REJECTED','GHOSTED','PASSIVE','OFFER')
          AND priority IN ('P0','P1')
          AND last_activity IS NOT NULL
          AND date(last_activity) <= date('now', '-5 days')
        ORDER BY last_activity
        """
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        links = conn.execute(
            "SELECT label, gmail_id FROM links WHERE thread_id = ?", (d["id"],)
        ).fetchall()
        d["links"] = [
            {"label": lab, "gmail_id": gid, "url": GMAIL_THREAD_URL.format(tid=gid)}
            for lab, gid in links
        ]
        out.append(d)
    conn.close()
    return out


def fetch_needs_review() -> list[dict]:
    """Raw threads the classifier flagged as unclear OR with no stage."""
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    out = []
    for r in conn.execute(
        "SELECT gmail_thread_id, subject, senders, last_message_at, snippet, classification "
        "FROM raw_threads WHERE classification IS NOT NULL"
    ).fetchall():
        try:
            cls = json.loads(r["classification"])
        except Exception:
            cls = {}
        if cls.get("confidence") == "unclear" or not cls.get("stage"):
            senders = json.loads(r["senders"] or "[]")
            out.append({
                "gmail_thread_id": r["gmail_thread_id"],
                "subject": r["subject"] or "(no subject)",
                "sender": senders[0] if senders else "",
                "last_message_at": (r["last_message_at"] or "")[:10],
                "snippet": (r["snippet"] or "")[:200],
                "rationale": cls.get("rationale", ""),
                "url": GMAIL_THREAD_URL.format(tid=r["gmail_thread_id"]),
            })
    conn.close()
    return sorted(out, key=lambda x: x["last_message_at"], reverse=True)


STAGE_ORDER = {
    "OFFER": 0, "INTERVIEW_SCHEDULED": 1, "INTERVIEW_DONE": 2,
    "ASSESSMENT": 3, "SHORTLIST": 4, "OUTREACH": 5,
    "PASSIVE": 6, "GHOSTED": 7, "REJECTED": 8,
}


def bucket(threads: list[dict]) -> dict:
    def sk(t):
        return (STAGE_ORDER.get(t["stage"], 99), t["last_activity"] or "")
    action = sorted([t for t in threads if t["priority"] == "P0"], key=sk)
    active = sorted(
        [t for t in threads if t["priority"] in ("P1", "P2") and t["stage"] not in ("REJECTED", "GHOSTED")],
        key=sk,
    )
    passive = sorted([t for t in threads if t["stage"] == "PASSIVE"], key=sk)
    closed = sorted([t for t in threads if t["stage"] in ("REJECTED", "GHOSTED")], key=sk)
    return {"action": action, "active": active, "passive": passive, "closed": closed}


def render() -> None:
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape())
    tmpl = env.get_template("dashboard.html.j2")
    threads = fetch_threads()
    buckets = bucket(threads)
    needs_review = fetch_needs_review()
    pending_drafts = fetch_pending_drafts()
    stale = fetch_stale()
    html = tmpl.render(
        buckets=buckets,
        needs_review=needs_review,
        pending_drafts=pending_drafts,
        stale=stale,
        total=len(threads),
        now=datetime.now(timezone.utc).astimezone().strftime("%a %d %b %Y, %H:%M %Z"),
        stages=STAGE_ORDER,
        candidate_name=cfg.candidate.get("name") or "candidate",
        candidate_email=cfg.candidate.get("email") or "",
    )
    DIST.mkdir(exist_ok=True)
    (DIST / "index.html").write_text(html)


def render_prep() -> None:
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape())
    tmpl = env.get_template("prep.html.j2")
    out_dir = DIST / "prep"
    out_dir.mkdir(parents=True, exist_ok=True)
    md = markdown.Markdown(extensions=["fenced_code", "tables", "toc"])
    for mdfile in PREP.glob("*.md"):
        body = md.convert(mdfile.read_text())
        md.reset()
        html = tmpl.render(title=mdfile.stem.replace("_", " "), body=body)
        (out_dir / f"{mdfile.stem}.html").write_text(html)


def main() -> None:
    """Render dashboard + prep pages from the live DB. Does NOT rebuild the DB."""
    render()
    render_prep()
    print(f"built {DIST / 'index.html'}")


if __name__ == "__main__":
    main()
