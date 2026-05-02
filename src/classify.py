"""Classify pending raw_threads → fill classification JSON + populate `threads`.

Strategy:
  1. Rules layer: check sender domain against ATS / staffing / corporate buckets.
     Extract company name from subject patterns where possible.
  2. LLM fallback (Haiku 4.5) for anything the rules can't nail.
  3. Everything lands with a confidence flag.
     confidence='unclear' → thread shows up in 'Needs review' bucket.

Call via src.sync, or directly:
    .venv/bin/python -m src.classify [--reclassify]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import anthropic

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "jobtrack.db"

VALID_STAGES = {
    "OUTREACH", "SHORTLIST", "ASSESSMENT",
    "INTERVIEW_SCHEDULED", "INTERVIEW_DONE",
    "OFFER", "REJECTED", "GHOSTED", "PASSIVE",
}
VALID_PRIORITIES = {"P0", "P1", "P2", "P3"}

# ---------------------------------------------------------------- Rule patterns

ATS_DOMAINS = {
    "hirepro.in":         "ats",
    "mercer.com":         "ats",         # Mettl
    "successfactors.com": "ats",
    "myworkday.com":      "ats",
    "workday.com":        "ats",
    "greenhouse.io":      "ats",
    "lever.co":           "ats",
    "workable.com":       "ats",
    "icims.com":          "ats",
    "taleo.net":          "ats",
    "smartrecruiters.com":"ats",
    "jobvite.com":        "ats",
    "avature.net":        "ats",
    "phenom.com":         "ats",
    "hackerearth.com":    "ats",         # can be community or hiring
    "hackerrank.com":     "ats",
    "codility.com":       "ats",
    "eightfold.ai":       "ats",
    "pyjamahr.com":       "ats",
}

STAFFING_DOMAINS = {
    "aloissolutions.com":    "ALOIS Solutions",
    "anlage.co.in":          "Anlage Infotech",
    "consultbae.com":        "ConsultBae",
    "consultbae.pyjamahr.com":"ConsultBae",
    "prometheusconsulting.in":"Prometheus Consulting",
    "talenttrack.net":       "TalentTrack",
    "talent500.co":          "Talent500",
    "ansr.com":              "ANSR",
    "randstad.com":          "Randstad",
    "kellyservices.com":     "Kelly",
    "teksystems.com":        "TEKsystems",
    "allegisgroup.com":      "Allegis Group",
    "manpower.com":          "Manpower",
    "adeccogroup.com":       "Adecco",
}

# Stage hints in subject / snippet / body
STAGE_RULES = [
    (re.compile(r"thank you for your (interest|time)|no longer (proceed|considered)|not moving forward|regret to inform|unable to (shortlist|process)|unfortunately", re.I), "REJECTED"),
    (re.compile(r"\boffer\s+(letter|of\s+employment)\b|joining\s+date|compensation\s+package", re.I), "OFFER"),
    (re.compile(r"interview\s+(invite|invitation|scheduled|confirmation)|video\s+interview|f2f\s+interview|face.?to.?face|panel\s+discussion", re.I), "INTERVIEW_SCHEDULED"),
    (re.compile(r"\b(assessment|coding\s+test|take.?home|mettl|hackerrank|hackerearth|codility)\b|invite(d|s)?\s+to\s+take\s+the\s+test|online\s+test", re.I), "ASSESSMENT"),
    (re.compile(r"\bshortlist(ed)?\b|selected\s+for|profile\s+(match|matches)", re.I), "SHORTLIST"),
    (re.compile(r"complete\s+(your|the)\s+application|apply\s+now|we\s+are\s+hiring", re.I), "OUTREACH"),
    (re.compile(r"(referral|candidate\s+database|added\s+to\s+.*pool)", re.I), "PASSIVE"),
]

# Salary/comp extraction patterns
SALARY_PATTERNS = [
    re.compile(r"(?:CTC|ctc|package|salary|compensation)[:\s]+(?:upto\s+|up\s+to\s+|of\s+)?(\d+(?:\.\d+)?\s*(?:LPA|lpa|L|lakh|lakhs|lac|lacs))", re.I),
    re.compile(r"(\d+(?:\.\d+)?\s*(?:LPA|lpa|L|lakh|lakhs))\s*(?:CTC|ctc|per\s+annum|p\.?a\.?)", re.I),
    re.compile(r"₹\s*(\d+(?:\.\d+)?)\s*(?:LPA|L|lakh)", re.I),
    re.compile(r"(\d+)\s*-\s*(\d+)\s*(?:LPA|lpa|L|lakh)", re.I),
]

# Company extraction patterns from subject (best-effort)
COMPANY_FROM_SUBJECT = re.compile(
    r"(?:at|for|in|with|role\s+at)\s+([A-Z][A-Za-z0-9&.\s]{2,40})(?:\s*-|\s*\||\s*$|,)"
)

# ---------------------------------------------------------------- DB helpers

def _connect() -> sqlite3.Connection:
    from . import migrate as _migrate
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.executescript((ROOT / "src" / "schema.sql").read_text())
    _migrate.apply(conn)
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log(conn: sqlite3.Connection, kind: str, thread_id: str | None, payload: dict, result: dict, duration_ms: int = 0):
    conn.execute(
        "INSERT INTO action_log (at, kind, gmail_thread_id, payload, result, duration_ms) VALUES (?,?,?,?,?,?)",
        (_now(), kind, thread_id, json.dumps(payload), json.dumps(result), duration_ms),
    )


# ---------------------------------------------------------------- Rules layer

def _sender_domain(sender: str) -> str:
    m = re.search(r"@([A-Za-z0-9.\-]+)", sender or "")
    return m.group(1).lower() if m else ""


def _source_type_for(sender: str, senders_all: list[str]) -> tuple[str, str | None, str]:
    """Return (source_type, agency_name_if_staffing, primary_sender_domain)."""
    for s in [sender] + senders_all:
        dom = _sender_domain(s)
        if not dom:
            continue
        if dom in ATS_DOMAINS:
            return "ats", None, dom
        for sd, name in STAFFING_DOMAINS.items():
            if dom.endswith(sd) or sd in dom:
                return "staffing", name, dom
    primary_dom = _sender_domain(sender)
    # Corporate vs internal heuristic: generic free-mail = staffing-ish; otherwise corporate
    if primary_dom and primary_dom not in {"gmail.com", "hotmail.com", "outlook.com", "yahoo.com"}:
        return "corporate", None, primary_dom
    return "corporate", None, primary_dom


def _stage_from_text(text: str) -> str | None:
    for pat, stage in STAGE_RULES:
        if pat.search(text or ""):
            return stage
    return None


def _extract_salary(text: str) -> str | None:
    """Extract first salary mention from text, return as string or None."""
    for pat in SALARY_PATTERNS:
        m = pat.search(text or "")
        if m:
            return m.group(0).strip()
    return None


def _priority_for(stage: str, source_type: str, last_message_at: str | None) -> str:
    if stage == "OFFER":
        return "P0"
    if stage in {"INTERVIEW_SCHEDULED", "ASSESSMENT"}:
        return "P0"
    if stage == "SHORTLIST":
        return "P1"
    if stage == "OUTREACH":
        return "P1" if source_type in {"staffing", "corporate"} else "P2"
    if stage in {"REJECTED", "GHOSTED"}:
        return "P3"
    if stage == "PASSIVE":
        return "P3"
    return "P2"


def rules_classify(raw: sqlite3.Row) -> dict[str, Any]:
    senders = json.loads(raw["senders"] or "[]")
    primary_sender = senders[0] if senders else ""
    text = f"{raw['subject']}\n\n{raw['snippet']}\n\n{raw['plaintext_body'] or ''}"[:20000]

    stage = _stage_from_text(text)
    source_type, agency, sender_dom = _source_type_for(primary_sender, senders)

    # Try to pull company name from subject
    company = None
    m = COMPANY_FROM_SUBJECT.search(raw["subject"] or "")
    if m:
        company = m.group(1).strip().rstrip(".,- |")

    return {
        "company": company,
        "unit": None,
        "role": None,
        "stage": stage,
        "source_type": source_type,
        "source_name": agency,
        "source_email": primary_sender,
        "confidence": "medium" if (company and stage) else "low",
        "rationale": f"rules: stage={stage or '?'}, source={source_type}, sender_dom={sender_dom}",
    }


# ---------------------------------------------------------------- LLM layer

LLM_PROMPT = """You are a classifier for recruiter emails. Read the thread below and return a single JSON object.

Required keys:
- company: canonical company name (end client, NOT staffing agency). null if unknown.
- unit: business unit or product line, e.g., "DWS India", "Global Markets IT". null if unknown.
- role: role title. null if unknown.
- stage: one of {{OUTREACH, SHORTLIST, ASSESSMENT, INTERVIEW_SCHEDULED, INTERVIEW_DONE, OFFER, REJECTED, GHOSTED, PASSIVE}}. Pick the MOST ADVANCED stage mentioned.
- priority: P0 (interview/assessment today-tomorrow), P1 (this week), P2 (track), P3 (passive/closed).
- source_type: one of {{corporate, staffing, ats, internal}}
- source_name: human contact name (e.g., "Ankush Vashistha") or null.
- source_email: primary sender email.
- confidence: high | medium | low | unclear.
- rationale: 1-2 sentence explanation.

Rules:
- If the email is spam, newsletter, bill, notification, or anything NOT about a job for this candidate → set stage=null, confidence=unclear, and explain in rationale.
- "Added to candidate database" / "referred" → stage=PASSIVE.
- ATS invite to take a test → stage=ASSESSMENT.
- Rejection wording ("not moving forward", "thank you for your time") → stage=REJECTED.
- Staffing agency reaches out on behalf of end-client → source_type=staffing, company=end_client.
- Return ONLY the JSON object, no preamble.

=== THREAD ===
Subject: {subject}
From: {senders}
Last activity: {last_message_at}

Body:
{body}
"""


def _call_llm(client: anthropic.Anthropic, raw: sqlite3.Row) -> dict[str, Any]:
    prompt = LLM_PROMPT.format(
        subject=raw["subject"] or "(no subject)",
        senders=raw["senders"] or "[]",
        last_message_at=raw["last_message_at"] or "unknown",
        body=(raw["plaintext_body"] or raw["snippet"] or "")[:12000],
    )
    msg = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=800,
        temperature=0,
        messages=[{"role": "user", "content": prompt}],
    )
    text = "".join(b.text for b in msg.content if hasattr(b, "text"))
    # extract JSON defensively
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {"confidence": "unclear", "rationale": f"LLM no JSON: {text[:200]}"}
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError as e:
        return {"confidence": "unclear", "rationale": f"LLM JSON parse error: {e}"}


def _merge(rules: dict, llm: dict) -> dict:
    """LLM wins on semantics (company, role, stage) but rules win on source info."""
    merged = {**rules, **{k: v for k, v in llm.items() if v not in (None, "", "null")}}
    # keep rules' source_email (Gmail-derived, always correct) over LLM's
    merged["source_email"] = rules.get("source_email") or llm.get("source_email")
    # validate stage + priority
    if merged.get("stage") not in VALID_STAGES:
        merged["stage"] = None
    if merged.get("priority") not in VALID_PRIORITIES:
        merged["priority"] = None
    # if no priority from LLM, derive
    if not merged.get("priority") and merged.get("stage") and merged.get("source_type"):
        merged["priority"] = _priority_for(merged["stage"], merged["source_type"], None)
    return merged


# ---------------------------------------------------------------- Entrypoint

def run(reclassify: bool = False) -> dict:
    conn = _connect()
    key = os.environ.get("ANTHROPIC_API_KEY")
    client = anthropic.Anthropic(api_key=key) if key else None

    sql = "SELECT * FROM raw_threads WHERE classified_at IS NULL"
    if reclassify:
        sql = "SELECT * FROM raw_threads"
    rows = conn.execute(sql).fetchall()

    stats = {"processed": 0, "rules_only": 0, "used_llm": 0, "unclear": 0, "llm_errors": 0}

    for raw in rows:
        stats["processed"] += 1
        rules = rules_classify(raw)
        final = rules
        if client and rules.get("confidence") in {"low", None, "medium"}:
            try:
                llm = _call_llm(client, raw)
                final = _merge(rules, llm)
                stats["used_llm"] += 1
            except Exception as e:  # network / rate limit / etc.
                stats["llm_errors"] += 1
                final = rules
                final["rationale"] = f"{final.get('rationale','')} | LLM error: {e}"
        else:
            stats["rules_only"] += 1

        if final.get("confidence") == "unclear" or not final.get("stage"):
            stats["unclear"] += 1

        # Extract salary if mentioned
        body_text = f"{raw['subject']}\n{raw['snippet']}\n{raw['plaintext_body'] or ''}"
        salary = _extract_salary(body_text)
        if salary:
            final["salary_mentioned"] = salary

        conn.execute(
            "UPDATE raw_threads SET classified_at = ?, classification = ? WHERE gmail_thread_id = ?",
            (_now(), json.dumps(final), raw["gmail_thread_id"]),
        )
        _log(conn, "classify", raw["gmail_thread_id"], {"subject": raw["subject"]}, final)

    conn.commit()
    conn.close()
    return stats


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--reclassify", action="store_true", help="Re-classify already-classified threads")
    args = ap.parse_args()
    print(json.dumps(run(args.reclassify), indent=2))
