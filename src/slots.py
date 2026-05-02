"""Smart interview slot generator — availability-aware, leave-blocked.

Generates 3 clean weekday slots across the next ~10 business days,
avoiding all hard-blocked dates and respecting WFH constraints.
"""
from __future__ import annotations
from datetime import date, timedelta

# Hard blocks
LEAVE_START = date(2026, 5, 10)
LEAVE_END   = date(2026, 5, 22)
TRAVEL_DAY  = date(2026, 5, 1)

# WFH from Kolkata 2-9 May — still available, just lighter load
WFH_START = date(2026, 5, 2)
WFH_END   = date(2026, 5, 9)

# Preferred IST time slots (label, hour, minute)
PREFERRED = [
    ("10:00 AM", 10, 0),
    ("11:00 AM", 11, 0),
    ("02:00 PM", 14, 0),
    ("03:30 PM", 15, 30),
    ("05:00 PM", 17, 0),
]


def _is_blocked(d: date) -> bool:
    if d.weekday() >= 5:          # weekend
        return True
    if d == TRAVEL_DAY:
        return True
    if LEAVE_START <= d <= LEAVE_END:
        return True
    return False


def _is_wfh(d: date) -> bool:
    return WFH_START <= d <= WFH_END


def generate(n: int = 3, start: date | None = None) -> list[str]:
    """Return n slot strings like 'Monday, 27 Apr — 10:00 AM IST'."""
    today = start or date.today()
    slots: list[str] = []
    d = today + timedelta(days=1)          # earliest = tomorrow
    preferred_idx = 0
    used_days: set[date] = set()

    while len(slots) < n and (d - today).days < 60:
        if not _is_blocked(d) and d not in used_days:
            label, _, _ = PREFERRED[preferred_idx % len(PREFERRED)]
            # Use different time on each day for variety
            slot = f"{d.strftime('%A, %d %b')} — {label} IST"
            if _is_wfh(d):
                slot += " (WFH)"
            slots.append(slot)
            used_days.add(d)
            preferred_idx += 1
            # skip 1 day so slots are spread out
            d += timedelta(days=2)
            continue
        d += timedelta(days=1)

    return slots


def slots_text(n: int = 3) -> str:
    """Formatted bullet list of slots for insertion into draft prompts."""
    lines = generate(n)
    return "\n".join(f"  • {s}" for s in lines)
