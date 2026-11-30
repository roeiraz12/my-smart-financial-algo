"""Credit-card settlement detection.

The bank statement contains the aggregate card bills whose line items are
already in the credit file. Counting both double-counts. But suppression must
be gated on whether an itemized file actually covers that issuer -- blanket
keyword exclusion would drop the bills of a card that has no detail file, and
UNDER-count real spending.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

import pandas as pd

from .config import SETTLEMENT_RULES, settings
from .textnorm import normalize_text


@dataclass
class Reconciliation:
    issuer: str
    description: str
    date: date
    amount: float
    excluded: bool
    reason: str
    itemized_sum: float | None = None
    itemized_count: int | None = None
    delta: float | None = None

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "issuer": self.issuer,
            "description": self.description,
            "date": self.date.isoformat() if hasattr(self.date, "isoformat") else str(self.date),
            "amount": round(self.amount, 2),
            "excluded": self.excluded,
            "reason": self.reason,
        }
        if self.itemized_sum is not None:
            out["itemized_sum"] = round(self.itemized_sum, 2)
            out["itemized_count"] = self.itemized_count
            out["delta"] = round(self.delta or 0.0, 2)
        return out


def settlement_issuer(description_norm: str) -> str | None:
    for rule in SETTLEMENT_RULES:
        if any(normalize_text(p) in description_norm for p in rule.patterns):
            return rule.issuer
    return None


def itemized_issuers(df: pd.DataFrame) -> frozenset[str]:
    """Which issuers the loaded credit file actually itemizes."""
    if df.empty or "issuer" not in df.columns:
        return frozenset()
    credit = df[df["source"] == "credit"]
    return frozenset(i for i in credit["issuer"].dropna().unique() if i and i != "unknown")


def mark_settlements(df: pd.DataFrame, covered: frozenset[str]) -> pd.DataFrame:
    """Flag bank debits that are aggregate card bills.

    `is_settlement` says what it is; `excluded_from_totals` says whether we
    actually drop it, which requires an itemized file for that issuer.
    """
    df = df.copy()
    n = len(df)
    if n == 0:
        df["is_settlement"] = pd.Series(dtype=bool)
        df["settlement_issuer"] = pd.Series(dtype=object)
        df["excluded_from_totals"] = pd.Series(dtype=bool)
        return df

    is_settlement: list[bool] = [False] * n
    issuers: list[str | None] = [None] * n
    excluded: list[bool] = [False] * n

    for pos, row in enumerate(df.itertuples()):
        if row.source != "bank" or row.direction != "debit":
            continue
        issuer = settlement_issuer(row.description_norm)
        if issuer is None:
            continue
        is_settlement[pos] = True
        issuers[pos] = issuer
        if settings.exclude_settlements and issuer in covered:
            excluded[pos] = True
        else:
            flags = list(row.flags or [])
            if issuer not in covered and "settlement_kept_no_itemized" not in flags:
                flags.append("settlement_kept_no_itemized")
                df.at[df.index[pos], "flags"] = flags

    df["is_settlement"] = is_settlement
    df["settlement_issuer"] = issuers
    df["excluded_from_totals"] = excluded
    return df


def reconcile_cycle(df: pd.DataFrame, cycle_key: str, covered: frozenset[str]) -> list[Reconciliation]:
    """Compare each settlement against the itemized rows it should aggregate.

    A nonzero delta is the highest-value diagnostic in the app: it means the
    itemized file is from a different month than the bank file, or FX rows are
    in play (the credit file's own footer says its total excludes them).
    """
    out: list[Reconciliation] = []
    if df.empty:
        return out

    in_cycle = df[df["cycle_key"] == cycle_key]
    settlements = in_cycle[in_cycle.get("is_settlement", False) == True]  # noqa: E712
    credit_all = df[df["source"] == "credit"]

    for row in settlements.itertuples():
        issuer = row.settlement_issuer
        if issuer not in covered:
            out.append(
                Reconciliation(
                    issuer=issuer or "unknown",
                    description=row.description,
                    date=row.date,
                    amount=float(row.amount_abs),
                    excluded=False,
                    reason="no_itemized_file_for_issuer",
                )
            )
            continue

        # The itemized rows this bill should aggregate are the ones billed on
        # this settlement's date for this issuer.
        matched = credit_all[
            (credit_all["issuer"] == issuer) & (credit_all["billing_date"] == row.date)
        ]
        if matched.empty:
            # Fall back to the nearest billing date for the issuer.
            candidates = credit_all[credit_all["issuer"] == issuer]
            matched = candidates[candidates["billing_date"].notna()]
            if not matched.empty:
                dates = sorted(matched["billing_date"].unique())
                nearest = min(dates, key=lambda d: abs((d - row.date).days))
                matched = matched[matched["billing_date"] == nearest]

        itemized_sum = float(matched["amount_abs"].sum()) if not matched.empty else 0.0
        out.append(
            Reconciliation(
                issuer=issuer,
                description=row.description,
                date=row.date,
                amount=float(row.amount_abs),
                excluded=bool(row.excluded_from_totals),
                reason="itemized_elsewhere" if row.excluded_from_totals else "exclusion_disabled",
                itemized_sum=itemized_sum,
                itemized_count=int(len(matched)),
                delta=round(float(row.amount_abs) - itemized_sum, 2),
            )
        )
    return out
