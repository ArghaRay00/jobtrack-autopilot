"""Personal config loader.

Loads secrets/config.yaml (gitignored) and exposes typed access to
candidate identity, profile, voice rules, leave blocks, and infra paths.

If secrets/config.yaml is missing, falls back to config.yaml.example so a
fresh checkout can at least import the modules and run --help. Anything
that actually touches Gmail/Anthropic will fail fast with a clear message.

Usage:
    from .config import cfg
    cfg.candidate.email           # configured email
    cfg.profile_blob()            # multi-line string for the JD scorer
    cfg.is_blocked(some_date)     # True if inside a leave block or travel day
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import cached_property
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
PERSONAL = ROOT / "secrets" / "config.yaml"
EXAMPLE = ROOT / "config.yaml.example"


def _load_raw() -> dict[str, Any]:
    src = PERSONAL if PERSONAL.exists() else EXAMPLE
    if not src.exists():
        raise FileNotFoundError(
            "no config found. Copy config.yaml.example to secrets/config.yaml and fill in your values."
        )
    with src.open() as f:
        return yaml.safe_load(f) or {}


class _Section:
    def __init__(self, data: dict[str, Any]):
        self._d = data or {}

    def __getattr__(self, key: str) -> Any:
        if key.startswith("_"):
            raise AttributeError(key)
        if key in self._d:
            v = self._d[key]
            return _Section(v) if isinstance(v, dict) else v
        raise AttributeError(f"config missing: {key}")

    def get(self, key: str, default: Any = None) -> Any:
        v = self._d.get(key, default)
        return _Section(v) if isinstance(v, dict) else v


@dataclass(frozen=True)
class _LeaveBlock:
    start: date
    end: date
    reason: str = ""

    def contains(self, d: date) -> bool:
        return self.start <= d <= self.end


class Config:
    def __init__(self):
        self._raw = _load_raw()

    @cached_property
    def candidate(self) -> _Section:
        return _Section(self._raw.get("candidate", {}))

    @cached_property
    def profile(self) -> _Section:
        return _Section(self._raw.get("profile", {}))

    @cached_property
    def voice(self) -> _Section:
        return _Section(self._raw.get("voice", {}))

    @cached_property
    def infra(self) -> _Section:
        return _Section(self._raw.get("infra", {}))

    @cached_property
    def work_history(self) -> list[str]:
        return list(self._raw.get("work_history") or [])

    @cached_property
    def side_projects(self) -> list[str]:
        return list(self._raw.get("side_projects") or [])

    @cached_property
    def leave_blocks(self) -> list[_LeaveBlock]:
        out: list[_LeaveBlock] = []
        for b in self._raw.get("leave_blocks") or []:
            try:
                out.append(_LeaveBlock(
                    start=date.fromisoformat(str(b["start"])),
                    end=date.fromisoformat(str(b["end"])),
                    reason=str(b.get("reason") or ""),
                ))
            except (KeyError, ValueError):
                continue
        return out

    @cached_property
    def travel_days(self) -> list[date]:
        out: list[date] = []
        for d in self._raw.get("travel_days") or []:
            try:
                out.append(date.fromisoformat(str(d)))
            except ValueError:
                continue
        return out

    def is_blocked(self, d: date) -> bool:
        if any(b.contains(d) for b in self.leave_blocks):
            return True
        return d in self.travel_days

    def block_summary(self) -> str:
        """Human-readable summary of all blocked dates — for prompts."""
        parts = []
        for b in self.leave_blocks:
            parts.append(f"{b.start.isoformat()} to {b.end.isoformat()} ({b.reason})" if b.reason
                         else f"{b.start.isoformat()} to {b.end.isoformat()}")
        for d in self.travel_days:
            parts.append(d.isoformat())
        return "; ".join(parts) if parts else "(none)"

    def profile_blob(self) -> str:
        """Condensed candidate profile for the JD-fit scorer."""
        p = self.profile
        name = self.candidate.get("name") or "Candidate"
        years = p.get("experience_years") or "?"
        stack = ", ".join(p.get("core_stack") or [])
        lines = [
            f"{name} — {years} years experience",
            f"Core stack: {stack}" if stack else None,
            f"APIs & patterns: {p.get('apis_patterns')}" if p.get("apis_patterns") else None,
            f"Cloud: {p.get('cloud')}" if p.get("cloud") else None,
            f"Databases: {p.get('databases')}" if p.get("databases") else None,
            f"Domains: {p.get('domains')}" if p.get("domains") else None,
            f"Infra: {p.get('infra')}" if p.get("infra") else None,
            f"Currently: {p.get('current_role')}" if p.get("current_role") else None,
            f"Target: {p.get('target_roles')}, {p.get('comp_target')}".rstrip(", "),
            f"Location: {p.get('location')}" if p.get("location") else None,
        ]
        return "\n".join(line for line in lines if line)

    def background_blob(self) -> str:
        """Work-history + side-projects blob for the prep-doc generator."""
        lines = ["Real work background (for grounding — do not fabricate beyond these):"]
        for item in self.work_history:
            lines.append(f"- {item}")
        if self.side_projects:
            lines.append("Side projects: " + "; ".join(self.side_projects))
        return "\n".join(lines)


cfg = Config()
