"""Export jobtrack state to a knowledge-base directory (optional).

Writes three files under <knowledge_sync.path>/<pipeline_subdir>/:
  pipeline.md      — active pipeline grouped by priority + stage
  stale.md         — stale items + recommended nudges
  closed.md        — rejections / ghosted / offers, for reference

If a downstream agent reads these files, it gets a fresh view of the pipeline
on every jobtrack sync. Disabled by default — turn on via infra.knowledge_sync
in config.yaml.

Call via sync (auto) or directly:
    .venv/bin/python -m src.helix_sync
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from textwrap import dedent

from .config import cfg

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "jobtrack.db"


def _ks_path() -> Path | None:
    """Resolve knowledge-sync path from config, or None if disabled/unset."""
    ks = cfg.infra.get("knowledge_sync")
    if not ks or not ks.get("enabled"):
        return None
    raw = ks.get("path") or ""
    if not raw:
        return None
    base = Path(os.path.expanduser(raw))
    sub = ks.get("pipeline_subdir") or "pipeline"
    return base / sub


def _now_ist() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M %Z")


def _threads(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM threads")]


def _fmt_thread(t: dict) -> str:
    lines = [f"### {t.get('company') or 'Unknown'}"]
    if t.get("unit"):
        lines.append(f"*{t['unit']}*")
    lines.append("")
    rows = []
    if t.get("role"):       rows.append(("Role", t["role"]))
    if t.get("stage"):      rows.append(("Stage", t["stage"]))
    if t.get("priority"):   rows.append(("Priority", t["priority"]))
    if t.get("source_name"):rows.append(("Via", t["source_name"]))
    if t.get("source_email"):rows.append(("Contact", t["source_email"]))
    if t.get("first_contact"): rows.append(("First contact", t["first_contact"]))
    if t.get("last_activity"): rows.append(("Last activity", t["last_activity"]))
    if t.get("next_action"):   rows.append(("Next action", t["next_action"]))
    if t.get("next_due"):      rows.append(("Due", t["next_due"]))
    for k, v in rows:
        lines.append(f"- **{k}:** {v}")
    if t.get("notes"):
        lines.append("")
        lines.append(t["notes"].strip())
    return "\n".join(lines)


def run() -> dict:
    out = _ks_path()
    if out is None:
        return {"skipped": "knowledge_sync disabled in config"}
    out.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    threads = _threads(conn)
    conn.close()

    active = [t for t in threads if t.get("stage") not in ("REJECTED", "GHOSTED", "PASSIVE")]
    passive = [t for t in threads if t.get("stage") == "PASSIVE"]
    closed = [t for t in threads if t.get("stage") in ("REJECTED", "GHOSTED")]
    # offers go in active so they're flagged loudly downstream
    offers = [t for t in active if t.get("stage") == "OFFER"]

    pri_order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    active.sort(key=lambda x: (pri_order.get(x.get("priority") or "P3", 4), x.get("last_activity") or ""))

    name = cfg.candidate.get("name") or "Candidate"
    # pipeline.md
    parts = [
        f"# {name} — live job pipeline",
        "",
        f"_Auto-synced from jobtrack_ · _{_now_ist()}_",
        "",
        f"**{len(active)}** active, **{len(offers)}** offer(s), **{len(passive)}** passive, **{len(closed)}** closed.",
        "",
    ]
    if offers:
        parts.append("## 🎯 Offers pending decision")
        for t in offers:
            parts.append(""); parts.append(_fmt_thread(t))
        parts.append("")
    p0 = [t for t in active if t.get("priority") == "P0" and t.get("stage") != "OFFER"]
    p1 = [t for t in active if t.get("priority") == "P1"]
    p2p3 = [t for t in active if t.get("priority") in ("P2", "P3")]
    if p0:
        parts.append("## P0 — action required"); parts.append("")
        for t in p0: parts.append(_fmt_thread(t)); parts.append("")
    if p1:
        parts.append("## P1 — this week"); parts.append("")
        for t in p1: parts.append(_fmt_thread(t)); parts.append("")
    if p2p3:
        parts.append("## P2 / P3 — tracking"); parts.append("")
        for t in p2p3: parts.append(_fmt_thread(t)); parts.append("")
    if passive:
        parts.append("## Passive — DB-only, no active role"); parts.append("")
        for t in passive: parts.append(_fmt_thread(t)); parts.append("")

    (out / "pipeline.md").write_text("\n".join(parts))

    # closed.md
    cparts = [
        "# Closed threads (rejections + ghosted)",
        "",
        f"_Auto-synced from jobtrack_ · _{_now_ist()}_",
        "",
    ]
    for t in closed:
        cparts.append(_fmt_thread(t))
        cparts.append("")
    (out / "closed.md").write_text("\n".join(cparts))

    # stale.md — items where user is silent > 5 days and stage is active
    from . import alert as _alert
    conn = sqlite3.connect(DB); conn.row_factory = sqlite3.Row
    stale = _alert.compute_stale(conn, days=5)
    conn.close()
    sparts = [
        "# Stale threads (silent > 5 days, active)",
        "",
        f"_Auto-synced from jobtrack_ · _{_now_ist()}_",
        "",
        f"{len(stale)} thread(s) need a nudge.",
        "",
    ]
    for t in stale:
        sparts.append(_fmt_thread(t))
        sparts.append("")
    (out / "stale.md").write_text("\n".join(sparts))

    # commit + push so downstream readers see fresh state
    repo_root = out.parent
    subdir = out.name
    import subprocess
    committed = False
    pushed = False
    try:
        subprocess.run(["git", "-C", str(repo_root), "add", f"{subdir}/"], check=True, capture_output=True)
        result = subprocess.run(
            ["git", "-C", str(repo_root), "commit", "-m", f"jobtrack: pipeline sync {_now_ist()}"],
            capture_output=True, text=True
        )
        committed = result.returncode == 0
        if committed:
            push = subprocess.run(
                ["git", "-C", str(repo_root), "push", "origin", "HEAD"],
                capture_output=True, text=True, timeout=30,
            )
            pushed = push.returncode == 0
    except Exception:
        pass

    return {
        "active": len(active), "offers": len(offers),
        "passive": len(passive), "closed": len(closed),
        "stale": len(stale),
        "out_dir": str(out),
        "committed": committed,
        "pushed": pushed,
    }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
