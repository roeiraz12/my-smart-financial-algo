"""The 15th-to-15th cycle engine.

A cycle is the half-open interval [15th of month M, 15th of month M+1) and is
labelled by its start. The 15th belongs to the cycle it starts; the 14th closes
the previous one. Day 15 exists in all twelve months, so there are no
month-length edge cases (a CYCLE_DAY above 28 would need a clamp that does not
exist here).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Iterable

import pandas as pd

from .config import settings


def cycle_start_for(d: date, day: int | None = None) -> date:
    day = settings.cycle_day if day is None else day
    if d.day >= day:
        return date(d.year, d.month, day)
    year, month = (d.year - 1, 12) if d.month == 1 else (d.year, d.month - 1)
    return date(year, month, day)


def cycle_key(d: date, day: int | None = None) -> str:
    return cycle_start_for(d, day).isoformat()


def cycle_bounds(key: str, day: int | None = None) -> tuple[date, date]:
    """Returns [start, end_exclusive)."""
    day = settings.cycle_day if day is None else day
    start = date.fromisoformat(key)
    year, month = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
    return start, date(year, month, day)


def cycle_label(key: str) -> str:
    start, end_exclusive = cycle_bounds(key)
    last = end_exclusive - timedelta(days=1)
    return f"{start:%d/%m/%Y} – {last:%d/%m/%Y}"


def is_valid_cycle_key(key: str) -> bool:
    try:
        parsed = date.fromisoformat(key)
    except (ValueError, TypeError):
        return False
    return parsed.day == settings.cycle_day


@dataclass
class CycleInfo:
    key: str
    start: date
    end_exclusive: date
    label: str
    flags: list[str] = field(default_factory=list)
    complete: bool = False
    counts: dict[str, int] = field(default_factory=dict)
    sums: dict[str, float] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "start": self.start.isoformat(),
            "end_exclusive": self.end_exclusive.isoformat(),
            "flags": self.flags,
            "complete": self.complete,
            "counts": self.counts,
            "sums": {k: round(v, 2) for k, v in self.sums.items()},
        }


def _source_span(df: pd.DataFrame, source: str) -> tuple[date | None, date | None]:
    subset = df[df["source"] == source]
    if subset.empty:
        return None, None
    return subset["date"].min(), subset["date"].max()


def enumerate_cycles(df: pd.DataFrame, *, today: date | None = None) -> list[CycleInfo]:
    """Every cycle present in the data, oldest first, with completeness flags."""
    today = today or date.today()
    if df.empty:
        return []

    bank_min, bank_max = _source_span(df, "bank")
    credit_min, credit_max = _source_span(df, "credit")

    out: list[CycleInfo] = []
    for key in sorted(df["cycle_key"].dropna().unique()):
        start, end_exclusive = cycle_bounds(key)
        info = CycleInfo(key=key, start=start, end_exclusive=end_exclusive, label=cycle_label(key))
        rows = df[df["cycle_key"] == key]

        has_bank = bool((rows["source"] == "bank").any())
        has_credit = bool((rows["source"] == "credit").any())

        if end_exclusive > today:
            info.flags.append("in_progress")
        if not has_bank:
            info.flags.append("credit_only" if has_credit else "empty")
            if bank_min is not None and bank_min > start:
                info.flags.append("no_bank_data")
        elif bank_min is not None and start < bank_min < end_exclusive:
            # The bank file starts partway into this cycle.
            info.flags.append("partial_bank_coverage")
        if not has_credit:
            info.flags.append("bank_only")
        elif credit_min is not None and start < credit_min < end_exclusive:
            info.flags.append("partial_credit_coverage")
        if credit_max is not None and start < credit_max < end_exclusive - timedelta(days=1):
            info.flags.append("credit_ends_early")

        info.complete = not info.flags
        info.counts = {
            "total": int(len(rows)),
            "bank": int((rows["source"] == "bank").sum()),
            "credit": int((rows["source"] == "credit").sum()),
        }
        out.append(info)
    return out


def pick_default_cycle(
    cycles: Iterable[CycleInfo], policy: str | None = None
) -> tuple[str | None, bool]:
    """Returns (chosen key, used_fallback).

    'latest_complete' is the default because the newest cycle with data is
    routinely a few-day stub -- defaulting there opens a near-empty dashboard.
    """
    policy = policy or settings.default_cycle_policy
    items = sorted(cycles, key=lambda c: c.key)
    if not items:
        return None, False

    if policy == "latest_complete":
        complete = [c for c in items if c.complete]
        if complete:
            return complete[-1].key, False
        return items[-1].key, True

    return items[-1].key, False
