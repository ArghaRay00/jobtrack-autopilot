"""Reply-draft generator — writes to Gmail Drafts folder. NEVER auto-sends.

For each raw_thread that needs a reply:
  1. Decide the reply type from stage + last message direction
     (interview_scheduled → reschedule/accept; assessment → ack; behavioral → STAR;
      outreach → process_profile; shortlist → availability)
  2. Generate body via Haiku 4.5 in the candidate's voice (config-driven)
  3. Respect leave windows from config (never propose blocked dates)
  4. Use Gmail Drafts API to create draft on the same thread
  5. Send Telegram notification: "drafted reply to <company>; review via Gmail"

Triggered manually or via sync (Phase 3). Idempotent — checks for existing draft first.

Call:
    .venv/bin/python -m src.draft [--thread <gmail_thread_id>] [--dry-run]
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sqlite3
from datetime import date, datetime, timezone
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any

import anthropic

from .auth import get_service
from .config import cfg
from .slots import slots_text
from . import alert as _alert

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "jobtrack.db"


# ------------------------------------------------------------------ Voice

def _voice_notes() -> str:
    """Compose voice rules from config — style + employer-omit + reschedule reason + samples."""
    style = cfg.voice.get("email_style") or ""
    omit = cfg.voice.get("current_employer_to_omit") or ""
    reason = cfg.voice.get("generic_reschedule_reason") or "prior commitment"
    samples = cfg.voice.get("email_samples") or []
    blocks = cfg.block_summary()
    extra = []
    if omit:
        extra.append(f"- Never mentions current employer ({omit}) in body or in slot explanations.")
    extra.append(f"- Reason for rescheduling is always generic: \"{reason}\".")
    extra.append(f"- NEVER propose blocked dates: {blocks}.")
    sample_block = ""
    if samples:
        sample_block = "\n\nReference — existing sent mails to recruiters:\n" + "\n".join(
            f"  \"{s}\"" for s in samples
        )
    return f"{style}{chr(10)}{chr(10).join(extra)}{sample_block}"


# ------------------------------------------------------------------ Reply-type decisions

def _detect_reply_type(raw: sqlite3.Row, classification: dict) -> str | None:
    """Decide what kind of reply (if any) to draft. None = no draft needed."""
    senders = json.loads(raw["senders"] or "[]")
    if not senders:
        return None
    # ingest.py records the latest sender. If the candidate was last to speak the ball is on
    # the recruiter — drafting a reply now would just stack on top of an already-sent mail.
    try:
        if raw["who_replied_last"] == "candidate":
            return None
    except (IndexError, KeyError):
        pass  # column missing on legacy rows — proceed with classification heuristic
    stage = classification.get("stage")
    subject = (raw["subject"] or "").lower()

    if stage == "INTERVIEW_SCHEDULED":
        return "reschedule" if "reschedul" in subject else "interview_ack"
    if stage == "ASSESSMENT":
        return "assessment_ack"
    if stage == "SHORTLIST":
        return "shortlist_response"
    if stage == "OUTREACH":
        return "outreach_response"
    if stage in {"OFFER"}:
        return "offer_ack"
    return None


# ------------------------------------------------------------------ Prompt

PROMPT_TEMPLATES = {
    "reschedule": """\
Context: the recruiter has proposed an interview slot the candidate cannot make. Draft a polite reschedule request.
- Use reason: "{reschedule_reason}". Do not elaborate.
- Propose these specific slots (pre-checked against the candidate's calendar):
{slots}
- Never propose blocked dates: {blocks}.
- Subject handled by Gmail (reply on thread). Body only.

Thread subject: {subject}
Last message date: {last_date}
Thread excerpt (for context):
{body}

Return JUST the body text (no markdown, no headers).
""",
    "interview_ack": """\
Context: the recruiter sent an interview invite. Draft a brief acknowledgement confirming attendance.
Thread subject: {subject}
Last message date: {last_date}
Thread excerpt:
{body}

Return JUST the body text. 2-3 lines. Confirm attendance, ask for joining link if missing.
""",
    "assessment_ack": """\
Context: a testing platform or recruiter sent an assessment invite. Draft an acknowledgement.
- Do NOT commit to a specific date unless the recruiter asked for one.
- Blocked dates the candidate cannot test on: {blocks}. If the deadline falls inside a block, ask for a shift.

Thread subject: {subject}
Last message date: {last_date}
Thread excerpt:
{body}

Return JUST the body text. Short.
""",
    "shortlist_response": """\
Context: recruiter said the candidate's profile has been shortlisted. Draft a brief thanks + interest confirmation.
Ask for the next step (assessment link, interview slot, or full JD if not yet shared).
If asking for availability, suggest these slots:
{slots}

Thread subject: {subject}
Thread excerpt:
{body}

Return JUST the body text. 2-3 lines.
""",
    "thank_you": """\
Context: the candidate just had an interview. Write a brief, genuine thank-you note to the recruiter/interviewer.
- Confirm continued interest.
- One specific detail from the conversation would be ideal if inferable from the thread.
- 2-3 lines. Not effusive. No clichés.

Thread subject: {subject}
Thread excerpt:
{body}

Return JUST the body text.
""",
    "outreach_response": """\
Context: recruiter sent an outreach about a new role. Draft a confirming reply expressing interest.
- If the JD is clearly shared, confirm interest in 2 lines.
- If they asked for details (CV, CTC, notice, DOB etc.), acknowledge and say you'll share shortly (do NOT fabricate specifics).
- Signature will auto-attach — do not include contact details.

Thread subject: {subject}
Thread excerpt:
{body}

Return JUST the body text.
""",
    "offer_ack": """\
Context: an offer has been shared. Draft a neutral-positive acknowledgement.
- Say thanks, ask for the offer letter PDF if not yet attached, and indicate a review window of 2-3 business days.
- Do NOT accept or decline in this draft.

Thread subject: {subject}
Thread excerpt:
{body}

Return JUST the body text.
""",
}


def _haiku_draft(client: anthropic.Anthropic, template_key: str, raw: sqlite3.Row) -> str:
    template = PROMPT_TEMPLATES[template_key]
    blocks = cfg.block_summary()
    reason = cfg.voice.get("generic_reschedule_reason") or "prior commitment"
    body = template.format(
        subject=raw["subject"] or "",
        last_date=raw["last_message_at"] or "",
        body=(raw["plaintext_body"] or raw["snippet"] or "")[:6000],
        slots=slots_text(3),
        blocks=blocks,
        reschedule_reason=reason,
    )
    sys_prompt = f"{_voice_notes()}\n\nToday's date: {date.today().isoformat()}.\nBlocked dates: {blocks}. Never propose those dates."
    msg = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=600,
        temperature=0.3,
        system=sys_prompt,
        messages=[{"role": "user", "content": body}],
    )
    text = "".join(b.text for b in msg.content if hasattr(b, "text")).strip()
    # strip wrapper quotes / code fences if Haiku added them
    text = re.sub(r"^```.*\n", "", text)
    text = re.sub(r"\n```$", "", text)
    return text.strip()


# ------------------------------------------------------------------ Gmail Drafts

def _gmail_reply_headers(svc, thread_id: str) -> dict:
    """Pull Subject + Message-ID + References from the first message so our reply threads properly."""
    thread = svc.users().threads().get(userId="me", id=thread_id, format="metadata",
                                       metadataHeaders=["Subject", "Message-ID", "From"]).execute()
    msgs = thread.get("messages") or []
    if not msgs:
        return {}
    first = msgs[0]
    headers = {h["name"]: h["value"] for h in first.get("payload", {}).get("headers", [])}
    subject = headers.get("Subject", "")
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    last = msgs[-1]
    last_headers = {h["name"]: h["value"] for h in last.get("payload", {}).get("headers", [])}
    return {
        "subject": subject,
        "in_reply_to": last_headers.get("Message-ID", ""),
        "to": last_headers.get("From", ""),  # reply to the latest sender
    }


def _create_draft(svc, thread_id: str, body_text: str) -> dict:
    info = _gmail_reply_headers(svc, thread_id)
    if not info.get("to"):
        raise ValueError(f"could not find reply recipient on thread {thread_id}")
    mime = MIMEText(body_text, "plain", "utf-8")
    mime["To"] = info["to"]
    mime["Subject"] = info["subject"]
    if info.get("in_reply_to"):
        mime["In-Reply-To"] = info["in_reply_to"]
        mime["References"] = info["in_reply_to"]
    raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()
    return svc.users().drafts().create(
        userId="me",
        body={"message": {"raw": raw, "threadId": thread_id}},
    ).execute()


def _existing_draft_for(svc, thread_id: str) -> str | None:
    resp = svc.users().drafts().list(userId="me", q=f"thread:{thread_id}").execute()
    for d in resp.get("drafts") or []:
        # match by thread id
        msg_id = d.get("message", {}).get("id")
        if msg_id:
            msg = svc.users().messages().get(userId="me", id=msg_id, format="minimal").execute()
            if msg.get("threadId") == thread_id:
                return d["id"]
    return None


# ------------------------------------------------------------------ Entrypoint

def run(thread_id: str | None = None, dry_run: bool = False, max_drafts: int = 5) -> dict:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        conn.close()
        return {"error": "ANTHROPIC_API_KEY not set"}
    client = anthropic.Anthropic(api_key=key)

    if thread_id:
        rows = conn.execute("SELECT * FROM raw_threads WHERE gmail_thread_id = ?", (thread_id,)).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM raw_threads WHERE classification IS NOT NULL ORDER BY last_message_at DESC LIMIT ?",
            (max_drafts * 4,),   # look at more than we'll draft; filter below
        ).fetchall()

    svc = None if dry_run else get_service()
    drafts_made = 0
    skipped = 0
    errors: list[dict] = []
    results: list[dict] = []

    for raw in rows:
        if drafts_made >= max_drafts and not thread_id:
            break
        try:
            cls = json.loads(raw["classification"] or "{}")
        except Exception:
            continue
        reply_type = _detect_reply_type(raw, cls)
        if not reply_type:
            skipped += 1
            continue

        # Skip if we've already drafted on this thread
        if svc and not dry_run:
            existing = _existing_draft_for(svc, raw["gmail_thread_id"])
            if existing:
                skipped += 1
                continue

        try:
            body = _haiku_draft(client, reply_type, raw)
        except Exception as e:
            errors.append({"thread": raw["gmail_thread_id"], "error": str(e)})
            continue

        record = {
            "thread": raw["gmail_thread_id"],
            "subject": raw["subject"],
            "reply_type": reply_type,
            "body": body,
            "drafted": False,
        }

        if dry_run:
            results.append(record)
            continue

        try:
            resp = _create_draft(svc, raw["gmail_thread_id"], body)
            record["drafted"] = True
            record["draft_id"] = resp.get("id")
            drafts_made += 1
            conn.execute(
                "INSERT INTO action_log (at, kind, gmail_thread_id, payload, result) VALUES (?,?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), "draft_created",
                 raw["gmail_thread_id"], json.dumps({"type": reply_type}),
                 json.dumps({"draft_id": resp.get("id")})),
            )
            # Telegram notification with draft preview + inline approve buttons
            try:
                cls_data = json.loads(raw["classification"] or "{}")
                _alert.send_draft_notification(
                    company=cls_data.get("company") or raw.get("subject", "")[:40],
                    role=cls_data.get("role"),
                    reply_type=reply_type,
                    preview=body,
                    draft_id=resp.get("id"),
                )
            except Exception:
                pass
        except Exception as e:
            record["error"] = str(e)
            errors.append({"thread": raw["gmail_thread_id"], "error": str(e)})
        results.append(record)

    conn.commit()
    conn.close()
    return {
        "drafts_made": drafts_made,
        "skipped": skipped,
        "errors": errors,
        "results": results,
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--thread", help="single gmail_thread_id to draft for")
    ap.add_argument("--dry-run", action="store_true", help="generate body, do NOT write to Gmail Drafts")
    ap.add_argument("--max", type=int, default=5)
    args = ap.parse_args()
    out = run(thread_id=args.thread, dry_run=args.dry_run, max_drafts=args.max)
    print(json.dumps(out, indent=2, default=str))
