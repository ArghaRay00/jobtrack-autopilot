"""Telegram alerts.

Alert types:
  - new_p0         : new P0 thread appeared
  - stage_upgrade  : a thread advanced (OUTREACH → SHORTLIST etc.)
  - stage_downgrade: rejection / ghosted
  - needs_review   : classifier unclear; action requested
  - stale_thread   : you're silent 5+ days after their last ping
  - daily_digest   : morning summary (optional, triggered separately)

Requires env:
  TELEGRAM_BOT_TOKEN  — bot token
  TELEGRAM_CHAT_ID    — chat ID with the bot

The bot label shown in alerts is cosmetic and read from
infra.telegram_bot_label in config.yaml.

No env → alert.run() is a no-op (logged to action_log), never crashes.
"""
from __future__ import annotations

import json
import os
import sqlite3
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "jobtrack.db"

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"
MAX_MSG_LEN = 3800  # Telegram hard limit is 4096; leave headroom


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log(conn: sqlite3.Connection, kind: str, payload: dict, result: dict):
    conn.execute(
        "INSERT INTO action_log (at, kind, payload, result) VALUES (?,?,?,?)",
        (_now(), kind, json.dumps(payload), json.dumps(result)),
    )


def _post(token: str, chat_id: str, text: str, disable_preview: bool = True,
          reply_markup: dict | None = None) -> dict:
    params = {
        "chat_id": chat_id,
        "text": text[:MAX_MSG_LEN],
        "parse_mode": "HTML",
        "disable_web_page_preview": "true" if disable_preview else "false",
    }
    if reply_markup:
        params["reply_markup"] = json.dumps(reply_markup)
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(
        TELEGRAM_API.format(token=token),
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode())


def _fmt_thread(t: dict) -> str:
    """One-line thread summary for inside a digest."""
    parts = [f"<b>{t.get('company') or 'Unknown'}</b>"]
    if t.get("role"):
        parts.append(t["role"])
    parts.append(f"[{t.get('stage','?')}]")
    parts.append(t.get("priority") or "P?")
    return " · ".join(parts)


# ------------------------------------------------------------------ Diff helpers

def compute_alerts(before: dict[str, dict], after: dict[str, dict]) -> list[dict]:
    """Compare two snapshots of the threads table, emit alert events."""
    alerts = []

    before_ids = set(before.keys())
    after_ids = set(after.keys())

    for tid in after_ids - before_ids:
        t = after[tid]
        if t.get("priority") == "P0":
            alerts.append({"kind": "new_p0", "thread": t})
        elif t.get("priority") in ("P1", "P2") and t.get("origin") == "autopilot":
            alerts.append({"kind": "new_lead", "thread": t})

    for tid in before_ids & after_ids:
        b, a = before[tid], after[tid]
        if b.get("stage") != a.get("stage"):
            if a["stage"] in ("REJECTED", "GHOSTED"):
                alerts.append({"kind": "stage_downgrade", "thread": a, "from": b.get("stage")})
            else:
                alerts.append({"kind": "stage_upgrade", "thread": a, "from": b.get("stage")})

    return alerts


def compute_stale(conn: sqlite3.Connection, days: int = 5) -> list[dict]:
    """Active pipeline items where the latest activity is > N days ago."""
    cutoff = (datetime.now(timezone.utc).date() - __import__("datetime").timedelta(days=days)).isoformat()
    rows = conn.execute(
        """
        SELECT * FROM threads
        WHERE stage NOT IN ('REJECTED','GHOSTED','PASSIVE','OFFER')
          AND (last_activity IS NULL OR last_activity < ?)
          AND priority IN ('P0','P1')
        ORDER BY last_activity
        """,
        (cutoff,),
    ).fetchall()
    return [dict(r) for r in rows]


# ------------------------------------------------------------------ Formatters

def _format_alert(alert: dict) -> str:
    k = alert["kind"]
    t = alert["thread"]
    hdr = {
        "new_p0":          "🚨 New P0 in pipeline",
        "new_lead":        "📥 New lead",
        "stage_upgrade":   "⬆️  Stage upgrade",
        "stage_downgrade": "⬇️  Thread closed",
    }.get(k, k)

    lines = [hdr, ""]
    lines.append(f"<b>{t.get('company') or 'Unknown'}</b>")
    if t.get("unit"):
        lines.append(f"<i>{t['unit']}</i>")
    if t.get("role"):
        lines.append(t["role"])
    lines.append("")
    if alert.get("from"):
        lines.append(f"{alert['from']} → <b>{t.get('stage')}</b>")
    else:
        lines.append(f"stage: <b>{t.get('stage')}</b> · priority: <b>{t.get('priority')}</b>")
    if t.get("source_name"):
        lines.append(f"via {t['source_name']}")
    if t.get("next_action"):
        lines.append("")
        lines.append(f"Next: {t['next_action']}")
    return "\n".join(lines)


def _format_digest(active: list[dict], stale: list[dict], needs_review: int) -> str:
    lines = ["<b>📋 jobtrack daily digest</b>", ""]
    p0 = [t for t in active if t.get("priority") == "P0"]
    if p0:
        lines.append("<b>P0 today:</b>")
        for t in p0:
            lines.append(f"  • {_fmt_thread(t)}")
            if t.get("next_action"):
                lines.append(f"    → {t['next_action']}")
        lines.append("")
    p1 = [t for t in active if t.get("priority") == "P1"]
    if p1:
        lines.append("<b>P1 this week:</b>")
        for t in p1:
            lines.append(f"  • {_fmt_thread(t)}")
        lines.append("")
    if stale:
        lines.append(f"<b>Stale ({len(stale)}):</b>")
        for t in stale[:5]:
            lines.append(f"  • {t.get('company','?')} — {t.get('stage','?')} — last {t.get('last_activity','?')}")
        lines.append("")
    if needs_review:
        lines.append(f"🔍 {needs_review} thread(s) need your review on dashboard.")
    return "\n".join(lines).strip()


# ------------------------------------------------------------------ Entrypoints

def send_alerts(alerts: list[dict]) -> dict:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    conn = sqlite3.connect(DB)
    if not token or not chat_id:
        _log(conn, "alert_skipped", {"count": len(alerts)},
             {"reason": "TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set"})
        conn.commit(); conn.close()
        return {"sent": 0, "skipped": len(alerts), "reason": "no_telegram_env"}

    sent = 0
    failed = 0
    for a in alerts:
        text = _format_alert(a)
        try:
            resp = _post(token, chat_id, text)
            sent += 1
            _log(conn, "alert_sent", a, {"ok": resp.get("ok", False)})
        except Exception as e:
            failed += 1
            _log(conn, "alert_failed", a, {"error": str(e)})
    conn.commit(); conn.close()
    return {"sent": sent, "failed": failed, "total": len(alerts)}


def send_digest(active: list[dict], stale: list[dict], needs_review: int) -> dict:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    conn = sqlite3.connect(DB)
    text = _format_digest(active, stale, needs_review)
    if not token or not chat_id:
        _log(conn, "digest_skipped", {"chars": len(text)}, {"reason": "no_telegram_env"})
        conn.commit(); conn.close()
        return {"sent": 0, "reason": "no_telegram_env"}
    try:
        resp = _post(token, chat_id, text)
        _log(conn, "digest_sent", {"chars": len(text)}, {"ok": resp.get("ok", False)})
        conn.commit(); conn.close()
        return {"sent": 1}
    except Exception as e:
        _log(conn, "digest_failed", {"chars": len(text)}, {"error": str(e)})
        conn.commit(); conn.close()
        return {"sent": 0, "error": str(e)}


def send_morning_brief(conn: sqlite3.Connection) -> dict:
    """Push a comprehensive morning brief to Telegram."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return {"sent": 0, "reason": "no_telegram_env"}

    today = datetime.now(timezone.utc).date().isoformat()
    all_threads = [dict(r) for r in conn.execute("SELECT * FROM threads").fetchall()]
    active = [t for t in all_threads if t.get("stage") not in ("REJECTED", "GHOSTED", "PASSIVE")]
    stale = compute_stale(conn, days=5)

    # Due today
    due_today = [t for t in active if t.get("next_due") == today]

    # Interviews today or tomorrow
    tomorrow = (datetime.now(timezone.utc).date() + __import__("datetime").timedelta(days=1)).isoformat()
    interviews = [t for t in active
                  if t.get("stage") == "INTERVIEW_SCHEDULED"
                  and t.get("next_due") in (today, tomorrow)]

    # Comp data
    comp_threads = [t for t in active if t.get("salary_mentioned")]

    lines = [f"<b>☀️ jobtrack — {datetime.now(timezone.utc).strftime('%a %d %b')}</b>", ""]
    lines.append(f"Pipeline: <b>{len(active)}</b> active | <b>{len(stale)}</b> stale")
    lines.append("")

    if interviews:
        lines.append("<b>🎯 Interviews coming up:</b>")
        for t in interviews:
            score_str = f" · fit {t['fit_score']}/10" if t.get("fit_score") else ""
            lines.append(f"  • <b>{t.get('company')}</b> — {t.get('stage')}{score_str}")
            if t.get("next_action"):
                lines.append(f"    → {t['next_action']}")
        lines.append("")

    p0 = [t for t in active if t.get("priority") == "P0" and t.get("stage") != "INTERVIEW_SCHEDULED"]
    if p0:
        lines.append("<b>🚨 P0 — needs action:</b>")
        for t in p0:
            lines.append(f"  • <b>{t.get('company')}</b> · {t.get('stage')}")
            if t.get("next_action"):
                lines.append(f"    → {t['next_action']}")
        lines.append("")

    if due_today:
        lines.append("<b>📅 Due today:</b>")
        for t in due_today:
            lines.append(f"  • {t.get('company')} — {t.get('next_action') or t.get('stage')}")
        lines.append("")

    if stale:
        lines.append(f"<b>💤 Stale ({len(stale)}):</b>")
        for t in stale[:4]:
            lines.append(f"  • {t.get('company')} — silent since {t.get('last_activity', '?')}")
        lines.append("")

    if comp_threads:
        lines.append("<b>💰 Comp signals:</b>")
        for t in comp_threads[:3]:
            lines.append(f"  • {t.get('company')}: {t.get('salary_mentioned')}")
        lines.append("")

    p1 = [t for t in active if t.get("priority") == "P1"]
    if p1:
        lines.append(f"<b>📋 P1 this week ({len(p1)}):</b> " +
                     ", ".join(t.get("company", "?") for t in p1[:5]))

    text = "\n".join(lines).strip()
    try:
        resp = _post(token, chat_id, text)
        _log(conn, "morning_brief", {}, {"ok": resp.get("ok", False)})
        conn.commit()
        return {"sent": 1}
    except Exception as e:
        _log(conn, "morning_brief_failed", {}, {"error": str(e)})
        conn.commit()
        return {"sent": 0, "error": str(e)}


def send_pre_interview_brief(thread: dict) -> dict:
    """Push a focused pre-interview brief for a specific upcoming interview."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return {"sent": 0, "reason": "no_telegram_env"}

    company = thread.get("company") or "Company"
    unit = thread.get("unit") or ""
    role = thread.get("role") or "role"
    via = thread.get("source_name") or thread.get("source_email") or ""
    score = thread.get("fit_score")
    gaps = json.loads(thread.get("fit_gaps") or "[]")
    notes = thread.get("notes") or ""

    lines = [
        f"<b>🎯 Interview brief — {company}</b>",
        f"<i>{unit}</i>" if unit else "",
        f"Role: {role}",
        f"Via: {via}" if via else "",
        "",
    ]
    if score:
        lines.append(f"Fit score: <b>{score}/10</b>")
        if gaps:
            lines.append(f"Gaps to address: {', '.join(gaps[:3])}")
        lines.append("")

    lines += [
        "<b>Quick prep:</b>",
        "  • Lead with your .NET/Java microservices experience",
        "  • AuthZ service = RBAC at scale (500+ roles, 50+ permissions)",
        "  • Deployer = golden image validation, drift detection",
        "  • Device mgmt = 100K+ devices OTA pipeline",
        "",
        "<b>Watch for:</b>",
        "  • System design: start with data model, then APIs, then infra",
        "  • Behavioural: use STAR, keep to 2 minutes",
        "  • CTC: deflect to 'looking for market rate around 30-35 LPA'",
    ]
    if notes:
        lines.append("")
        lines.append(f"<b>Your notes:</b> {notes[:200]}")

    text = "\n".join(l for l in lines if l is not None).strip()
    conn = sqlite3.connect(DB)
    try:
        resp = _post(token, chat_id, text)
        _log(conn, "pre_interview_brief", {"thread_id": thread.get("id")}, {"ok": resp.get("ok")})
        conn.commit()
        conn.close()
        return {"sent": 1}
    except Exception as e:
        conn.close()
        return {"sent": 0, "error": str(e)}


def send_draft_notification(company: str, role: str | None, reply_type: str, preview: str,
                            draft_id: str | None = None) -> dict:
    """Fire after a Gmail draft is created — shows preview in Telegram.

    If draft_id is passed, the notification carries three inline buttons (Send / Edit / Reject)
    whose callbacks are handled by an external webhook that shares this bot token.
    """
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return {"sent": 0}

    type_labels = {
        "reschedule":       "reschedule request",
        "interview_ack":    "interview confirmation",
        "assessment_ack":   "assessment acknowledgement",
        "shortlist_response": "shortlist reply",
        "outreach_response":  "outreach reply",
        "offer_ack":        "offer acknowledgement",
        "thank_you":        "thank-you note",
    }
    label = type_labels.get(reply_type, reply_type)
    role_str = f" · {role}" if role else ""
    text = (
        f"<b>Draft — {company}{role_str}</b>\n"
        f"<i>{label}</i>\n\n"
        f"{preview[:300]}…"
    )

    reply_markup = None
    if draft_id:
        reply_markup = {
            "inline_keyboard": [[
                {"text": "Send",   "callback_data": f"jt:s:{draft_id}"},
                {"text": "Edit",   "callback_data": f"jt:e:{draft_id}"},
                {"text": "Reject", "callback_data": f"jt:r:{draft_id}"},
            ]]
        }

    conn = sqlite3.connect(DB)
    try:
        resp = _post(token, chat_id, text, reply_markup=reply_markup)
        _log(conn, "draft_notification",
             {"company": company, "type": reply_type, "draft_id": draft_id},
             {"ok": resp.get("ok")})
        conn.commit()
        conn.close()
        return {"sent": 1}
    except Exception as e:
        conn.close()
        return {"sent": 0, "error": str(e)}


if __name__ == "__main__":
    # CLI self-test: send a "hello" ping
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")
        raise SystemExit(1)
    resp = _post(token, chat_id, "jobtrack alert channel wired ✓")
    print(json.dumps(resp))
