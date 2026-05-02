"""DB migrations — kept idempotent so any connection can re-apply safely.

Apparent drift was observed where Phase 6 columns vanished mid-sync (root cause
not yet pinned). Calling apply(conn) at every _connect() keeps the schema true
to source on every operation, at near-zero cost (ALTER...IF NOT EXISTS pattern
via try/except).
"""
from __future__ import annotations
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "jobtrack.db"

MIGRATIONS = (
    ("threads",     "fit_score",        "INTEGER"),
    ("threads",     "fit_gaps",         "TEXT"),
    ("threads",     "salary_mentioned", "TEXT"),
    ("threads",     "nudge_count",      "INTEGER DEFAULT 0"),
    ("raw_threads", "who_replied_last", "TEXT"),
)


def _add_column(conn: sqlite3.Connection, table: str, col: str, typedef: str):
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typedef}")
    except sqlite3.OperationalError:
        pass  # column already exists, or table doesn't exist yet


def apply(conn: sqlite3.Connection) -> None:
    """Apply migrations to an existing connection (commits at end)."""
    for table, col, typedef in MIGRATIONS:
        _add_column(conn, table, col, typedef)
    conn.commit()


def run():
    conn = sqlite3.connect(DB)
    apply(conn)
    conn.close()


if __name__ == "__main__":
    run()
    print("migrations applied")
