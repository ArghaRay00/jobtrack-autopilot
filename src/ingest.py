"""Ingest new Gmail threads → raw_threads table.

Strategy:
  - Search Gmail with a broad query (excludes noise senders at API level to save quota)
  - For each thread, fetch full content, parse headers + plaintext
  - Upsert into raw_threads; leave `classified_at` NULL so classify.py picks it up
  - Never delete raw_threads; this is append-only history

Call via src.sync, or directly:
    .venv/bin/python -m src.ingest --since 90d
"""
from __future__ import annotations

import argparse
import base64
import json
import sqlite3
from datetime import datetime, timezone
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path

from googleapiclient.errors import HttpError

from .auth import get_service
from .config import cfg
from .noise import is_noise

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "jobtrack.db"

USER_EMAIL = cfg.candidate.email

# Exclude obvious noise at the Gmail query level so we don't pay for fetching junk
GMAIL_EXCLUDE = (
    "-from:naukri.com -from:linkedin.com -from:indeed.com -from:glassdoor.com "
    "-from:ambitionbox.com -from:substack.com -from:marketing.goindigo.in "
    "-from:axis.bank.in -from:axisbank.in -from:axisbankmail.bank.in "
    "-from:icicibank.com -from:hdfcfund.com -from:nipponindia.email "
    "-from:academia-mail.com -from:apple.com -from:id.apple.com -from:email.apple.com "
    "-from:insideapple.apple.com -from:no-reply@accounts.google.com "
    "-from:sc-noreply@google.com -from:googleplay-noreply@google.com "
    "-from:discord.com -from:quora.com -from:beehiiv.com "
    "-from:content.goibibo.com -from:mailers.zomato.com -from:noreply@zomato.com "
    "-from:wakefit.co -from:uber.com -from:urbancompany.com "
    "-from:bookmyshow.com -from:abpweddings.com -from:shaadi.com "
    "-from:canva.com -from:traya.health -from:unstop.news "
    "-from:mail.claude.com -from:email.claude.com -from:email.openai.com "
    "-from:mail.anthropic.com -from:replicate.email -from:replicate.com "
    "-from:warp.dev -from:oracle-mail.com -from:list.maven.com "
    "-from:notify.cloudflare.com -from:em1.cloudflare.com "
    "-from:postman.com -from:tataplayfiber.co.in -from:fnp.com "
    "-from:the-ken.com -from:airtel.com -from:tataneu.com "
    "-from:happyfares.in -from:scapiacards -from:federalbank.co.in "
    "-from:bobcard.co.in -from:wb.gov.in -from:amazonpay.in "
    "-from:instagram.com -from:x.com -from:outlier.ai -from:wispr.ai "
    "-from:porkbun.com -from:brave.com -from:expo.dev -from:etrade.com "
    "-from:topcoder.com -from:jobalertshub.com -from:dare2compete.news "
    "-from:minis.naukri.com -from:uxcel.com -from:educative.io "
    "-from:topmate.io -from:bytebytego -from:hackerearth.com "
    "-from:spicejet.com -from:goibibo.com -from:airindiaexpress.com "
    "-from:niyo-sales.freshdesk.com -from:eazydiner.com "
    "-from:indiahikes.com -from:total-environment.com"
)

DEFAULT_QUERY = f"to:{USER_EMAIL} {GMAIL_EXCLUDE}"


# ------------------------------------------------------------------ DB helpers

def _connect() -> sqlite3.Connection:
    from . import migrate as _migrate
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.executescript((ROOT / "src" / "schema.sql").read_text())
    _migrate.apply(conn)
    return conn


# ------------------------------------------------------------------ Gmail helpers

def _decode_body(payload: dict) -> str:
    """Walk MIME parts, concatenate any text/plain bodies."""
    parts = []
    def walk(node):
        mime = node.get("mimeType", "")
        body = node.get("body", {})
        data = body.get("data")
        if mime == "text/plain" and data:
            try:
                parts.append(base64.urlsafe_b64decode(data).decode("utf-8", errors="replace"))
            except Exception:
                pass
        for p in node.get("parts") or []:
            walk(p)
    walk(payload)
    return "\n\n---\n\n".join(parts).strip()


def _header(headers: list[dict], name: str) -> str | None:
    lname = name.lower()
    for h in headers:
        if h.get("name", "").lower() == lname:
            return h.get("value")
    return None


def _parse_thread(svc, thread_id: str) -> dict:
    t = svc.users().threads().get(userId="me", id=thread_id, format="full").execute()
    messages = t.get("messages") or []
    senders, recipients = [], []
    bodies, labels = [], set()
    msg_meta: list[tuple[str, str]] = []   # (date_iso, sender_email) per message, in arrival order
    subject = None

    for msg in messages:
        payload = msg.get("payload", {}) or {}
        headers = payload.get("headers") or []
        if not subject:
            subject = _header(headers, "Subject") or ""
        msg_sender = ""
        s = _header(headers, "From")
        if s:
            for _, addr in getaddresses([s]):
                if addr:
                    senders.append(addr.lower())
                    if not msg_sender:
                        msg_sender = addr.lower()
        r = _header(headers, "To")
        if r:
            for _, addr in getaddresses([r]):
                if addr:
                    recipients.append(addr.lower())
        msg_date = ""
        d = _header(headers, "Date")
        if d:
            try:
                msg_date = parsedate_to_datetime(d).astimezone(timezone.utc).isoformat()
            except Exception:
                pass
        if msg_sender or msg_date:
            msg_meta.append((msg_date, msg_sender))
        for lab in msg.get("labelIds") or []:
            labels.add(lab)
        body = _decode_body(payload)
        if body:
            bodies.append(body)

    dates = [d for d, _ in msg_meta if d]
    last_sender = ""
    if msg_meta:
        # Pick the sender of the chronologically latest message; fall back to insertion order
        latest = max(msg_meta, key=lambda m: m[0] or "")
        last_sender = latest[1] or msg_meta[-1][1]
    who_replied_last = "candidate" if last_sender == USER_EMAIL else ("recruiter" if last_sender else None)

    return {
        "gmail_thread_id": thread_id,
        "subject": subject or "",
        "senders": list(dict.fromkeys(senders)),       # preserve order, dedupe
        "recipients": list(dict.fromkeys(recipients)),
        "first_message_at": min(dates) if dates else None,
        "last_message_at": max(dates) if dates else None,
        "message_count": len(messages),
        "labels": sorted(labels),
        "snippet": (messages[0].get("snippet") if messages else "") or "",
        "plaintext_body": "\n\n===\n\n".join(bodies),
        "who_replied_last": who_replied_last,
    }


# ------------------------------------------------------------------ Upsert

def _upsert(conn: sqlite3.Connection, t: dict) -> bool:
    now = datetime.now(timezone.utc).isoformat()
    existing = conn.execute(
        "SELECT last_message_at FROM raw_threads WHERE gmail_thread_id = ?",
        (t["gmail_thread_id"],),
    ).fetchone()
    if existing and existing["last_message_at"] == t["last_message_at"]:
        return False  # unchanged, skip
    conn.execute(
        """
        INSERT INTO raw_threads (
            gmail_thread_id, subject, senders, recipients,
            first_seen, first_message_at, last_message_at, message_count,
            labels, snippet, plaintext_body, classified_at, classification,
            who_replied_last
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,?)
        ON CONFLICT(gmail_thread_id) DO UPDATE SET
            subject           = excluded.subject,
            senders           = excluded.senders,
            recipients        = excluded.recipients,
            first_message_at  = excluded.first_message_at,
            last_message_at   = excluded.last_message_at,
            message_count     = excluded.message_count,
            labels            = excluded.labels,
            snippet           = excluded.snippet,
            plaintext_body    = excluded.plaintext_body,
            classified_at     = NULL,
            classification    = NULL,
            who_replied_last  = excluded.who_replied_last
        """,
        (
            t["gmail_thread_id"], t["subject"],
            json.dumps(t["senders"]), json.dumps(t["recipients"]),
            now, t["first_message_at"], t["last_message_at"], t["message_count"],
            json.dumps(t["labels"]), t["snippet"], t["plaintext_body"],
            t.get("who_replied_last"),
        ),
    )
    return True


def _log(conn: sqlite3.Connection, kind: str, thread_id: str | None, payload: dict, result: dict, duration_ms: int = 0):
    conn.execute(
        "INSERT INTO action_log (at, kind, gmail_thread_id, payload, result, duration_ms) VALUES (?,?,?,?,?,?)",
        (
            datetime.now(timezone.utc).isoformat(),
            kind,
            thread_id,
            json.dumps(payload),
            json.dumps(result),
            duration_ms,
        ),
    )


# ------------------------------------------------------------------ Entrypoint

def run(since: str = "90d", max_threads: int = 300) -> dict:
    svc = get_service()
    query = f"{DEFAULT_QUERY} newer_than:{since}"
    conn = _connect()

    fetched = 0
    inserted = 0
    noise = 0
    updated = 0
    page_token = None

    while fetched < max_threads:
        try:
            resp = svc.users().threads().list(
                userId="me", q=query, maxResults=min(100, max_threads - fetched), pageToken=page_token
            ).execute()
        except HttpError as e:
            _log(conn, "ingest", None, {"query": query}, {"error": str(e)})
            conn.commit()
            raise

        for ref in resp.get("threads") or []:
            tid = ref["id"]
            t = _parse_thread(svc, tid)
            fetched += 1
            primary_sender = t["senders"][0] if t["senders"] else ""
            noise_flag, reason = is_noise(primary_sender, t["subject"], t["senders"])
            if noise_flag:
                noise += 1
                _log(conn, "ingest_noise", tid, {"sender": primary_sender, "subject": t["subject"]}, {"reason": reason})
                continue
            changed = _upsert(conn, t)
            if changed:
                # distinguish insert vs update by checking if classified_at was cleared
                inserted += 1  # counts insert+update together; refine if needed
        conn.commit()
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    summary = {"fetched": fetched, "new_or_updated": inserted, "noise_filtered": noise}
    _log(conn, "ingest", None, {"query": query, "max_threads": max_threads}, summary)
    conn.commit()
    conn.close()
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="90d")
    ap.add_argument("--max", type=int, default=300)
    args = ap.parse_args()
    print(json.dumps(run(args.since, args.max), indent=2))
