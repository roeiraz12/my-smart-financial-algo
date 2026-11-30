"""Building the one canonical transaction frame from the two statements."""
from __future__ import annotations

import hashlib
from typing import Any

import pandas as pd

from .config import (
    CARD_ISSUER_PATTERNS,
    INTERNAL_TRANSFER_PATTERNS,
    PENDING_NOTE_PATTERNS,
    settings,
)
from .cycles import cycle_key
from .textnorm import normalize_text

CANONICAL_COLUMNS = (
    "id",
    "source",
    "file_row",
    "ordinal",
    "date",
    "value_date",
    "billing_date",
    "basis_date",
    "cycle_key",
    "description",
    "description_norm",
    "amount_signed",
    "amount_abs",
    "direction",
    "card",
    "issuer",
    "txn_type",
    "ref",
    "channel",
    "balance",
    "notes",
    "is_refund",
    "is_pending",
    "flags",
    "raw",
)


def make_txn_id(
    source: str,
    d: Any,
    desc_norm: str,
    amount_signed: float,
    ordinal: int,
    card: str | None,
) -> str:
    """A content hash, so ids survive a re-read of next month's superset file.

    The amount is formatted to two decimals because the source mixes 0, 1 and
    2 decimal places for the same value.
    """
    payload = "\x1f".join(
        (
            source,
            d.isoformat() if hasattr(d, "isoformat") else str(d),
            desc_norm,
            f"{amount_signed:.2f}",
            normalize_text(card or ""),
            str(ordinal),
        )
    )
    return hashlib.blake2b(payload.encode("utf-8"), digest_size=8).hexdigest()


def issuer_of(card: object) -> str | None:
    if card is None:
        return None
    norm = normalize_text(card)
    if not norm:
        return None
    for issuer, patterns in CARD_ISSUER_PATTERNS:
        if any(normalize_text(p) in norm for p in patterns):
            return issuer
    return "unknown"


def _flags_for_bank(row: pd.Series) -> list[str]:
    flags: list[str] = []
    if row["amount_signed"] == 0:
        flags.append("zero_amount")
    if row["direction"] == "credit":
        norm = row["description_norm"]
        if any(normalize_text(p) in norm for p in INTERNAL_TRANSFER_PATTERNS):
            # Might be a transfer between the user's own accounts rather than
            # household income; counted as income but flagged so the summary
            # can report a figure that excludes it.
            flags.append("possible_internal_transfer")
    return flags


def to_canonical_bank(df: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame(index=df.index)
    out["source"] = "bank"
    out["file_row"] = df["file_row"]
    out["date"] = df["date"]
    out["value_date"] = df.get("value_date")
    out["billing_date"] = None
    out["description"] = df["description"]
    out["description_norm"] = df["description"].map(normalize_text)
    out["amount_signed"] = df["amount_signed"].astype(float)
    out["amount_abs"] = out["amount_signed"].abs()
    out["direction"] = out["amount_signed"].map(lambda v: "credit" if v > 0 else "debit")
    out["card"] = None
    out["issuer"] = None
    out["txn_type"] = None
    out["ref"] = df.get("ref")
    out["channel"] = df.get("channel")
    out["balance"] = df.get("balance")
    out["notes"] = None
    out["is_refund"] = False
    out["is_pending"] = False
    out["raw"] = df["raw"]
    out["flags"] = [_flags_for_bank(r) for _, r in out.iterrows()]
    return out


def to_canonical_credit(df: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame(index=df.index)
    out["source"] = "credit"
    out["file_row"] = df["file_row"]
    out["date"] = df["date"]
    out["value_date"] = None
    out["billing_date"] = df.get("billing_date")
    out["description"] = df["description"]
    out["description_norm"] = df["description"].map(normalize_text)
    out["amount_signed"] = df["amount_signed"].astype(float)

    # Derived, never hardcoded: the sheet is named '...וזיכויים' and
    # all-positive is true only for today's export.
    txn_type = df["txn_type"] if "txn_type" in df else pd.Series([None] * len(df), index=df.index)
    refund_words = ("זיכוי", "החזר")
    is_refund = pd.Series(
        [
            bool(amt < 0 or (t and any(w in normalize_text(t) for w in refund_words)))
            for amt, t in zip(out["amount_signed"], txn_type)
        ],
        index=out.index,
    )
    out["is_refund"] = is_refund

    # A card refund is NOT household income -- it is money coming back off an
    # expense. Treating it as income inflated the month's earnings and left
    # the category it belongs to overstated by the same amount. Keeping the
    # direction 'debit' with a NEGATIVE magnitude makes every sum in the app
    # subtract it from the right category with no special case anywhere.
    out["direction"] = "debit"
    out["amount_abs"] = [
        -abs(v) if refund else abs(v) for v, refund in zip(out["amount_signed"], is_refund)
    ]

    out["card"] = df.get("card")
    out["issuer"] = out["card"].map(issuer_of)
    out["txn_type"] = txn_type
    out["ref"] = None
    out["channel"] = None
    out["balance"] = None
    out["notes"] = df.get("notes")
    # The issuer has reserved this amount but not settled it; the real figure
    # arrives days later. Captured here so the finalisation screen can ask.
    out["is_pending"] = out["notes"].map(
        lambda v: any(p in normalize_text(v) for p in PENDING_NOTE_PATTERNS) if v else False
    )
    out["raw"] = df["raw"]

    flags: list[list[str]] = []
    for _, row in out.iterrows():
        row_flags: list[str] = []
        if row["amount_signed"] == 0:
            row_flags.append("zero_amount")
        # One installment is one cash-flow event, which is what a 15th-to-15th
        # budget wants; the parent purchase is deliberately not reconstructed.
        if row["txn_type"] and "תשלומ" in normalize_text(row["txn_type"]):
            row_flags.append("installment")
        if row["is_refund"]:
            row_flags.append("refund")
        if row["is_pending"]:
            row_flags.append("pending_capture")
        flags.append(row_flags)
    out["flags"] = flags
    return out


def build_canonical(
    bank: pd.DataFrame | None,
    credit: pd.DataFrame | None,
    *,
    basis: str | None = None,
) -> pd.DataFrame:
    """Concatenate, assign stable ids, and stamp cycle membership."""
    basis = basis or settings.credit_cycle_basis
    parts: list[pd.DataFrame] = []
    if bank is not None and not bank.empty:
        parts.append(to_canonical_bank(bank))
    if credit is not None and not credit.empty:
        parts.append(to_canonical_credit(credit))
    if not parts:
        return pd.DataFrame(columns=list(CANONICAL_COLUMNS))

    # Reindex both parts to the same object-dtype columns first: concatenating
    # frames where a column is all-None in one of them is deprecated and emits
    # a dtype FutureWarning.
    shared = [c for c in CANONICAL_COLUMNS if c not in ("id", "ordinal", "basis_date", "cycle_key")]
    parts = [p.reindex(columns=shared).astype(object) for p in parts]

    df = pd.concat(parts, ignore_index=True)
    df = df.sort_values(["source", "file_row"], kind="stable").reset_index(drop=True)
    for numeric in ("amount_signed", "amount_abs"):
        df[numeric] = pd.to_numeric(df[numeric], errors="coerce")
    # astype(object) above widens these; restore them, or `~df["is_refund"]`
    # becomes a bitwise NOT over ints instead of a boolean mask.
    for flag in ("is_refund", "is_pending"):
        df[flag] = df[flag].fillna(False).astype(bool)

    # The ordinal is the occurrence index WITHIN its own duplicate group, not
    # the file row. A raw row index would shift when next month's export adds
    # rows and would orphan every stored decision. This only changes if the
    # NUMBER of identical transactions changes -- so legitimate
    # same-day pairs (two identical 12.00 parking charges) get ordinals 0 and 1 and keep
    # distinct, stable ids.
    df["card_key"] = df["card"].map(lambda v: normalize_text(v or ""))
    df["ordinal"] = df.groupby(
        ["source", "date", "description_norm", "amount_signed", "card_key"], dropna=False
    ).cumcount()

    df["id"] = [
        make_txn_id(r.source, r.date, r.description_norm, r.amount_signed, r.ordinal, r.card)
        for r in df.itertuples()
    ]
    df = df.drop(columns=["card_key"])

    return apply_cycle_basis(df, basis)


def apply_cycle_basis(df: pd.DataFrame, basis: str | None = None) -> pd.DataFrame:
    """Stamp basis_date and cycle_key. `date` is never touched, so flipping the
    basis invalidates no transaction id and no stored decision."""
    basis = basis or settings.credit_cycle_basis
    if df.empty:
        return df
    df = df.copy()
    if basis == "billing":
        df["basis_date"] = [
            bd if (src == "credit" and bd is not None and pd.notna(bd)) else d
            for src, bd, d in zip(df["source"], df["billing_date"], df["date"])
        ]
    else:
        df["basis_date"] = df["date"]
    df["cycle_key"] = df["basis_date"].map(cycle_key)
    return df
