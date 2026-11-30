"""Turning frame rows into small, phone-friendly JSON."""
from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any

import pandas as pd


def clean(value: Any) -> Any:
    """NaN/NaT -> None, dates -> ISO, numpy scalars -> Python."""
    if value is None:
        return None
    if isinstance(value, float):
        return None if math.isnan(value) else round(value, 2)
    if isinstance(value, (datetime, pd.Timestamp)):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if value is pd.NaT:
        return None
    if isinstance(value, (pd._libs.missing.NAType,)):  # type: ignore[attr-defined]
        return None
    if hasattr(value, "item"):
        try:
            return clean(value.item())
        except (ValueError, AttributeError):
            pass
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def money(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if math.isnan(number) else round(number, 2)


def txn_json(row: Any, *, with_suggestions: bool = False, with_raw: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": row["id"],
        "date": clean(row["date"]),
        "description": row["description"],
        "amount": money(row["amount_abs"]),
        "direction": row["direction"],
        "source": row["source"],
        "card": clean(row["card"]),
        "billing_date": clean(row["billing_date"]),
        "category": clean(row["category"]),
        "match_source": row["match_source"],
        "match_score": clean(row["match_score"]),
        "matched_key": clean(row["matched_key"]),
        "reason": clean(row.get("reason")),
        "flags": list(row.get("flags") or []),
        "ignored": bool(row.get("ignored", False)),
        "is_settlement": bool(row.get("is_settlement", False)),
        "excluded_from_totals": bool(row.get("excluded_from_totals", False)),
        "settlement_issuer": clean(row.get("settlement_issuer")),
        "is_manual": bool(row.get("is_manual", False)),
        "note": clean(row.get("note")),
        "is_refund": bool(row.get("is_refund", False)),
        "is_pending": bool(row.get("is_pending", False)),
        "amount_overridden": bool(row.get("amount_overridden", False)),
        "is_split_parent": bool(row.get("is_split_parent", False)),
        "is_split_part": bool(row.get("is_split_part", False)),
        "split_parent_id": clean(row.get("split_parent_id")),
    }
    auto_category = clean(row.get("auto_category"))
    if out["is_manual"] and auto_category:
        out["auto"] = {
            "category": auto_category,
            "match_source": clean(row.get("auto_source")),
            "match_score": clean(row.get("auto_score")),
            "matched_key": clean(row.get("auto_key")),
        }
    if with_suggestions:
        out["suggestions"] = list(row.get("suggestions") or [])
    if with_raw:
        out["raw"] = {k: str(v) for k, v in (row.get("raw") or {}).items()}
        for extra in ("ref", "channel", "balance", "txn_type", "notes", "value_date"):
            out[extra] = clean(row.get(extra))
    return out


def group_json(group: pd.DataFrame) -> dict[str, Any]:
    """One review-queue card, covering every occurrence of a merchant.

    Deduped by normalised description: deciding twice for the same merchant in
    one cycle is pure waste. The underlying transactions stay distinct.
    """
    first = group.iloc[0]
    suggestions: list[dict[str, Any]] = []
    for row_suggestions in group["suggestions"]:
        for suggestion in row_suggestions or []:
            if not any(s["key"] == suggestion["key"] for s in suggestions):
                suggestions.append(suggestion)
    suggestions.sort(key=lambda s: -s["score"])

    return {
        "group_key": first["description_norm"],
        "description": first["description"],
        "ids": list(group["id"]),
        "count": int(len(group)),
        "total": money(group["amount_abs"].sum()),
        "amount": money(first["amount_abs"]),
        "date": clean(first["date"]),
        "source": first["source"],
        "card": clean(first["card"]),
        "sources": sorted({str(s) for s in group["source"]}),
        "cards": sorted({str(c) for c in group["card"].dropna().unique()}),
        "suggestions": suggestions[:3],
        "reason": clean(first.get("reason")),
        "flags": sorted({f for flags in group["flags"] for f in (flags or [])}),
        "occurrences": [
            {
                "id": r["id"],
                "date": clean(r["date"]),
                "amount": money(r["amount_abs"]),
                "card": clean(r["card"]),
                "source": r["source"],
            }
            for _, r in group.iterrows()
        ],
    }
