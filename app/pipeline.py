"""The single orchestrator: discover -> read -> normalise -> categorise.

Holds the parsed state in module scope behind a fingerprint cache. The server
runs --workers 1, so one process owns this.
"""
from __future__ import annotations

import hashlib
import threading
import warnings as warnings_mod
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from . import store
from .categorize import Dictionary, build_dictionary, categorize_frame
from .config import DEFERRED_CATEGORY, settings
from .cycles import CycleInfo, enumerate_cycles, pick_default_cycle
from .discovery import FileCandidate, resolve_input
from .errors import NotParsed
from .normalize import apply_cycle_basis, build_canonical
from .readers import read_bank, read_credit_xlsx, read_dictionary_xlsx
from .settlement import itemized_issuers, mark_settlements
from .textnorm import normalize_text

_lock = threading.RLock()

# Columns the rest of the app indexes with as boolean masks.
BOOL_COLUMNS = (
    "ignored",
    "is_manual",
    "is_settlement",
    "excluded_from_totals",
    "is_split_parent",
    "is_split_part",
    "is_refund",
    "is_pending",
    "amount_overridden",
)


@dataclass
class ParsedState:
    # The derived frame the app reads: categorised, with split children and
    # cash rows appended.
    df: pd.DataFrame
    dictionary: Dictionary
    dict_df: pd.DataFrame
    files: dict[str, FileCandidate]
    sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    cycles: list[CycleInfo] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    covered_issuers: frozenset[str] = frozenset()
    # The rows exactly as the files produced them. Every recalculation starts
    # here, never from `df`: splits and cash APPEND rows, so recomputing on
    # top of an already-derived frame stacks them again each time -- a single
    # cash entry would grow the month by its own value on every refresh, and
    # removing a split would never remove its children.
    base_df: pd.DataFrame | None = None
    parsed_at: datetime = field(default_factory=datetime.now)
    fingerprint: str = ""
    run_id: int = 0
    selected_cycle: str | None = None
    default_fallback: bool = False


_state: ParsedState | None = None


def _fingerprint(files: dict[str, FileCandidate]) -> str:
    parts = []
    for kind in sorted(files):
        candidate = files[kind]
        try:
            stat = candidate.path.stat()
            parts.append(f"{kind}:{candidate.path}:{stat.st_mtime_ns}:{stat.st_size}")
        except OSError:
            parts.append(f"{kind}:{candidate.path}:missing")
    parts.append(f"basis={settings.credit_cycle_basis}")
    parts.append(f"auto={settings.fuzzy_auto}:suggest={settings.fuzzy_suggest}")
    parts.append(f"settle={settings.exclude_settlements}")
    return hashlib.blake2b("|".join(parts).encode("utf-8"), digest_size=8).hexdigest()


def get_state(required: bool = True) -> ParsedState | None:
    if _state is None and required:
        raise NotParsed()
    return _state


def invalidate() -> None:
    global _state
    with _lock:
        _state = None


def parse(
    *,
    file_ids: dict[str, str | None] | None = None,
    column_overrides: dict[str, dict[str, str]] | None = None,
    force: bool = False,
) -> ParsedState:
    """Resolve, read and categorise everything. Idempotent behind a cache."""
    global _state
    file_ids = file_ids or {}
    column_overrides = column_overrides or {}

    with _lock:
        warnings: list[dict[str, Any]] = []
        files: dict[str, FileCandidate] = {}
        for kind in ("dictionary", "bank", "credit"):
            candidate, warn = resolve_input(kind, prefer_id=file_ids.get(kind))
            files[kind] = candidate
            warnings.extend(warn)

        fingerprint = _fingerprint(files)
        if (
            not force
            and _state is not None
            and _state.fingerprint == fingerprint
            and not column_overrides
        ):
            # Decisions may have changed even when the files have not.
            _state.df = _recategorize(_state)
            return _state

        dict_read = read_dictionary_xlsx(files["dictionary"].path)
        bank_read = read_bank(
            files["bank"].path, overrides=column_overrides.get("bank")
        )
        credit_read = read_credit_xlsx(
            files["credit"].path, overrides=column_overrides.get("credit")
        )
        warnings.extend(dict_read.warnings + bank_read.warnings + credit_read.warnings)

        dictionary = build_dictionary(dict_read.df)
        df = build_canonical(bank_read.df, credit_read.df)
        covered = itemized_issuers(df)
        df = mark_settlements(df, covered)

        state = ParsedState(
            df=df,
            base_df=df,
            dictionary=dictionary,
            dict_df=dict_read.df,
            files=files,
            covered_issuers=covered,
            fingerprint=fingerprint,
            warnings=warnings,
        )

        dict_info = dict(dict_read.info)
        dict_info.update(
            {
                "rows": dictionary.rows,
                "distinct_keys": dictionary.distinct_keys,
                "categories": len(dictionary.categories),
                "category_names": list(dictionary.categories),
                "collapsed": list(dictionary.collapsed),
                "conflicts": list(dictionary.conflicts),
            }
        )
        from .dictionary_write import choose_strategy, has_fragile_parts

        fragile_flag, fragile_parts = has_fragile_parts(files["dictionary"].path)
        dict_info["write_strategy"] = choose_strategy(files["dictionary"].path)
        dict_info["fragile_parts"] = fragile_parts

        state.sources = {
            "bank": bank_read.info,
            "credit": credit_read.info,
            "dictionary": dict_info,
        }

        state.df = _recategorize(state)
        _state = state

        state.run_id = store.record_parse_run(
            {
                "bank_path": str(files["bank"].path),
                "bank_fp": fingerprint,
                "credit_path": str(files["credit"].path),
                "dict_path": str(files["dictionary"].path),
                "encoding": bank_read.info.get("encoding"),
                "n_txn": int(len(state.df)),
                "n_cycles": len(state.cycles),
                "column_map": {
                    k: v.get("columns") for k, v in state.sources.items() if isinstance(v, dict)
                },
                "warnings": warnings,
            }
        )
        return state


def _recategorize(state: ParsedState, *, today: date | None = None) -> pd.DataFrame:
    """Re-run categorisation, settlements and decisions over the parsed rows.

    Cheap enough (a few hundred rows) to run on every settings change, and it never
    touches ids, so no stored decision is invalidated.
    """
    base = state.base_df if state.base_df is not None else state.df
    df = apply_cycle_basis(base, settings.credit_cycle_basis)
    df = mark_settlements(df, state.covered_issuers)
    df = categorize_frame(df, state.dictionary)
    df = _apply_learned(df)
    df = store.apply_decisions(df)
    df = _apply_amount_overrides(df)
    df = _expand_splits(df)
    df = _append_cash(df)

    state.cycles = enumerate_cycles(df, today=today)
    _augment_cycle_counts(df, state.cycles)

    stored = store.get_setting("selected_cycle")
    keys = {c.key for c in state.cycles}
    if stored in keys:
        state.selected_cycle = stored
        state.default_fallback = False
    else:
        chosen, fallback = pick_default_cycle(state.cycles)
        state.selected_cycle = chosen
        state.default_fallback = fallback
        if stored and stored not in keys:
            state.warnings = [
                w for w in state.warnings if w.get("code") != "stale_selected_cycle"
            ] + [
                {
                    "code": "stale_selected_cycle",
                    "message": "המחזור שנבחר קודם כבר לא קיים בנתונים — נבחר מחזור ברירת מחדל",
                }
            ]
    return df


def _apply_learned(df: pd.DataFrame) -> pd.DataFrame:
    """Overlay categories learned from the user's own past decisions.

    Deliberately takes precedence over a dictionary match: a decision the user
    made themselves is stronger evidence than a `מילון.xlsx` row they may have
    written months ago, and this is what makes a correction stick instead of
    needing to be redone every cycle. Every such row reports
    match_source='learned' so it is auditable in the review screen.

    Never touches income (which stays exact-only) or an excluded settlement.
    """
    if df.empty:
        return df
    learned = store.learned_mappings()
    if not learned:
        return df

    df = df.copy()
    excluded = df.get("excluded_from_totals")
    if excluded is None:
        excluded = pd.Series(False, index=df.index)

    categories = list(df["category"])
    sources = list(df["match_source"])
    scores = list(df["match_score"])
    keys = list(df["matched_key"])
    reasons = list(df["reason"])

    for pos, row in enumerate(df.itertuples()):
        if bool(excluded.iloc[pos]):
            continue
        if row.source == "bank" and row.direction == "credit":
            continue
        hit = learned.get(row.description_norm)
        if not hit:
            continue
        categories[pos] = hit
        sources[pos] = "learned"
        scores[pos] = None
        keys[pos] = row.description
        reasons[pos] = None

    df["category"] = categories
    df["match_source"] = sources
    df["match_score"] = scores
    df["matched_key"] = keys
    df["reason"] = reasons
    return df


def _apply_amount_overrides(df: pd.DataFrame) -> pd.DataFrame:
    """Replace a reserved amount with the final one the user typed.

    Applied BEFORE splits, so splitting a corrected transaction divides the
    real figure. The provisional amount is gone from every total afterwards,
    which is exactly what was asked for: a fuel pump's 300 ₪ hold is not
    money that was spent.
    """
    if df.empty:
        return df
    df = df.copy()
    df["amount_overridden"] = False
    overrides = store.get_amount_overrides()
    if not overrides:
        return df

    hits = df["id"].isin(overrides)
    if not bool(hits.any()):
        return df
    amounts = df.loc[hits, "id"].map(overrides).astype(float)
    df.loc[hits, "amount_abs"] = amounts
    df.loc[hits, "amount_signed"] = [
        -a if d == "debit" else a for a, d in zip(amounts, df.loc[hits, "direction"])
    ]
    df.loc[hits, "amount_overridden"] = True
    return df


def _expand_splits(df: pd.DataFrame) -> pd.DataFrame:
    """Turn each split parent into virtual child rows.

    Expanding into real frame rows means the summary, the queue filter, the
    drill-down and the reconciliation all keep working untouched instead of
    each needing a split-aware special case. The parts sum to the parent and
    the parent is excluded from totals, so `file_total` still balances.
    """
    if df.empty:
        return df
    splits = store.all_splits()
    if not splits:
        # Define the columns even when there is nothing to split, so the frame
        # has one shape regardless of state and no caller has to guard for a
        # column that only sometimes exists.
        df = df.copy()
        df["is_split_parent"] = False
        df["is_split_part"] = False
        df["split_parent_id"] = None
        return df

    df = df.copy()
    df["is_split_parent"] = df["id"].isin(splits)

    children: list[dict[str, Any]] = []
    for parent_id, parts in splits.items():
        match = df[df["id"] == parent_id]
        if match.empty:
            continue
        parent = match.iloc[0]
        for part in parts:
            child = parent.to_dict()
            # A part marked for next month is money that should not count in
            # this window at all. It is carried as an ignored row rather than
            # dropped, so the parts still sum to the parent and the file total
            # keeps balancing; `match_source` keeps it tellable apart from a
            # row the user ignored outright.
            deferred = part["category"] == DEFERRED_CATEGORY
            child.update(
                {
                    "id": f"{parent_id}:{part['part_index']}",
                    "amount_abs": float(part["amount"]),
                    "amount_signed": -float(part["amount"])
                    if parent["direction"] == "debit"
                    else float(part["amount"]),
                    "category": None if deferred else part["category"],
                    "match_source": "deferred" if deferred else "split",
                    "match_score": None,
                    "matched_key": None,
                    "reason": None,
                    "suggestions": [],
                    "is_manual": True,
                    "ignored": deferred,
                    "is_split_parent": False,
                    "is_split_part": True,
                    "split_parent_id": parent_id,
                    "is_refund": False,
                    "is_pending": False,
                    "amount_overridden": False,
                    "excluded_from_totals": False,
                    "is_settlement": False,
                }
            )
            children.append(child)

    # The parent keeps its place in the frame (so the file total still sees it)
    # but stops counting as an expense of its own.
    df.loc[df["is_split_parent"], "excluded_from_totals"] = True
    df.loc[df["is_split_parent"], "category"] = None
    df.loc[df["is_split_parent"], "match_source"] = "split-parent"

    if "is_split_part" not in df.columns:
        df["is_split_part"] = False
        df["split_parent_id"] = None

    if children:
        # Same columns on both sides, then restore the dtypes downstream code
        # relies on: concat widens a bool column to object as soon as one side
        # has a missing value, and `~frame["ignored"]` on an object column
        # silently becomes a bitwise NOT over ints instead of a boolean mask.
        extra = pd.DataFrame(children).reindex(columns=df.columns)
        with warnings_mod.catch_warnings():
            warnings_mod.simplefilter("ignore", FutureWarning)
            df = pd.concat([df, extra], ignore_index=True)
        for flag in BOOL_COLUMNS:
            if flag in df.columns:
                df[flag] = df[flag].fillna(False).astype(bool)
        for numeric in ("amount_signed", "amount_abs", "match_score"):
            if numeric in df.columns:
                df[numeric] = pd.to_numeric(df[numeric], errors="coerce")
    return df


def _append_cash(df: pd.DataFrame) -> pd.DataFrame:
    """Add hand-entered cash rows so they count like any other transaction.

    They arrive already categorised, so they never enter the review queue;
    appending them here means the summary, the drill-down and the
    reconciliation all pick them up with no special cases.
    """
    entries = store.list_cash_entries()
    if not entries:
        return df

    rows: list[dict[str, Any]] = []
    for entry in entries:
        entry_date = date.fromisoformat(entry["entry_date"])
        amount = float(entry["amount"])
        rows.append(
            {
                "id": entry["id"],
                "source": "cash",
                "file_row": -1,
                "ordinal": 0,
                "date": entry_date,
                "value_date": None,
                "billing_date": None,
                "description": entry["description"],
                "description_norm": normalize_text(entry["description"]),
                "amount_signed": -amount if entry["direction"] == "debit" else amount,
                "amount_abs": amount,
                "direction": entry["direction"],
                "card": None,
                "issuer": None,
                "txn_type": "מזומן",
                "ref": None,
                "channel": None,
                "balance": None,
                "notes": entry.get("note"),
                "flags": ["cash"],
                "raw": {},
                "category": entry["category"],
                "match_score": None,
                "match_source": "cash",
                "matched_key": None,
                "reason": None,
                "suggestions": [],
                "auto_category": entry["category"],
                "auto_source": "cash",
                "auto_score": None,
                "auto_key": None,
                "ignored": False,
                "note": entry.get("note"),
                "is_manual": True,
                "is_settlement": False,
                "excluded_from_totals": False,
                "is_split_parent": False,
                "is_split_part": False,
                "split_parent_id": None,
            }
        )

    extra = pd.DataFrame(rows).reindex(columns=df.columns)
    with warnings_mod.catch_warnings():
        warnings_mod.simplefilter("ignore", FutureWarning)
        df = pd.concat([df, extra], ignore_index=True)
    for flag in BOOL_COLUMNS:
        if flag in df.columns:
            df[flag] = df[flag].fillna(False).astype(bool)
    for numeric in ("amount_signed", "amount_abs", "match_score"):
        if numeric in df.columns:
            df[numeric] = pd.to_numeric(df[numeric], errors="coerce")
    return apply_cycle_basis(df, settings.credit_cycle_basis)


# --- the active window -----------------------------------------------------
#
# The user picks the month's start and end by hand. Everything the UI shows is
# filtered to it, so another month's transactions can never appear and be
# mistaken for this one's.

def active_range(state: ParsedState | None = None) -> tuple[date, date] | None:
    start = store.get_setting("range_start") or settings.range_start
    end = store.get_setting("range_end") or settings.range_end
    if start and end:
        try:
            return date.fromisoformat(start), date.fromisoformat(end)
        except ValueError:
            return None
    return None


def default_range(state: ParsedState) -> tuple[date, date]:
    """The latest 15th-to-15th window that the data actually reaches."""
    from .cycles import cycle_bounds

    if state.cycles:
        key = state.selected_cycle or state.cycles[-1].key
        start, end_exclusive = cycle_bounds(key)
        return start, end_exclusive - timedelta(days=1)
    today = date.today()
    start = date(today.year, today.month, settings.cycle_day)
    return start, start + timedelta(days=30)


def set_active_range(start: date, end: date) -> None:
    store.set_setting("range_start", start.isoformat())
    store.set_setting("range_end", end.isoformat())
    settings.range_start, settings.range_end = start.isoformat(), end.isoformat()
    # The anchors belong to the window they were chosen in. Moving the window
    # must not silently keep cutting the new month at last month's row.
    store.clear_start_anchors()


# --- where the month starts -------------------------------------------------
#
# A date alone cannot say where a month begins. Around the 14th-16th the card
# statement holds several transactions and only the person who made them knows
# which one opens the new month: the same date can carry the tail of one month
# and the head of the next. So the window's START may additionally be pinned to
# a specific transaction, per source, and everything before it in reading order
# is left out even when its date falls inside the range. The END stays the
# range's end.
#
# The anchor is stored as a transaction id -- a content hash -- not a row
# number. Row numbers move every time the statement is exported again; the hash
# does not.

def _order_within_source(frame: pd.DataFrame) -> pd.Series:
    """A stable reading order, matching how the file itself is laid out.

    Both exports are newest-first, so file_row DESCENDING is chronological. It
    is derived rather than assumed: a future export that runs oldest-first
    would otherwise be ordered backwards and the anchor would keep the wrong
    half of the month.
    """
    if frame.empty:
        return pd.Series([], dtype=float)
    rows = frame["file_row"].astype(float)
    dates = pd.to_datetime(frame["basis_date"], errors="coerce").astype("int64")
    direction = 1.0
    if len(frame) > 2 and rows.nunique() > 1:
        correlation = rows.corr(dates)
        if pd.notna(correlation) and correlation < 0:
            direction = -1.0
    return rows * direction


def order_key(df: pd.DataFrame) -> pd.DataFrame:
    """`_order` per row: the position the user sees when picking a start row."""
    out = df.copy()
    out["_order"] = 0.0
    for source, group in out.groupby("source"):
        out.loc[group.index, "_order"] = _order_within_source(group)
    return out


def anchors(edge: str) -> dict[str, str]:
    """The stored first (or last) transaction of the month, per source."""
    stored = {}
    for source in store.ANCHOR_SOURCES:
        value = store.get_setting(f"{edge}_anchor_{source}")
        if value:
            stored[source] = value
    return stored


def start_anchors() -> dict[str, str]:
    return anchors("start")


def end_anchors() -> dict[str, str]:
    return anchors("end")


def _edge_order(ordered: pd.DataFrame, txn_id: str | None) -> float | None:
    """Where an anchor sits in reading order, or None if it is not in the data."""
    if not txn_id:
        return None
    found = ordered[ordered["id"] == txn_id]
    return float(found.iloc[0]["_order"]) if not found.empty else None


def bounded_rows(
    df: pd.DataFrame,
    window: tuple[date, date],
    starts: dict[str, str],
    ends: dict[str, str],
) -> pd.DataFrame:
    """The month, per source, between whichever bounds are set.

    Each edge is independent: a bound is the anchor's position when one is
    pinned, and the window's date when it is not. Both edges work the same
    way on purpose -- an end anchor must be able to EXTEND the month past the
    window's last date, not only shorten it. A transaction on the 16th can be
    the last of this month even when the dates stop on the 15th, and filtering
    by date first would have thrown it away before the anchor ever ran.
    """
    if df.empty:
        return df
    start, end = window
    ordered = order_key(df)
    keep = pd.Series(False, index=ordered.index)

    for source, group in ordered.groupby("source"):
        lo = _edge_order(group, starts.get(source))
        hi = _edge_order(group, ends.get(source))
        selected = pd.Series(True, index=group.index)
        # An anchor that is not in the data at all falls back to its date,
        # so a stale anchor can never silently empty a whole file.
        selected &= (group["_order"] >= lo) if lo is not None else (group["basis_date"] >= start)
        selected &= (group["_order"] <= hi) if hi is not None else (group["basis_date"] <= end)
        keep.loc[group.index] = selected

    return df[keep]


def range_rows(state: ParsedState, *, anchored: bool = True) -> pd.DataFrame:
    """Only the rows inside the chosen window.

    `anchored=False` returns the window by date alone -- what the start-row
    picker has to show, since the rows it offers are exactly the ones the
    anchor would cut away.
    """
    window = active_range(state)
    if window is None:
        return cycle_rows(state, state.selected_cycle)
    start, end = window
    if state.df.empty:
        return state.df
    basis = state.df["basis_date"]
    if not anchored:
        return state.df[(basis >= start) & (basis <= end)]
    return bounded_rows(state.df, (start, end), start_anchors(), end_anchors())


def last_filled_date(state: ParsedState) -> date | None:
    """The newest transaction date that already carries a decision.

    Shown on the range screen so the user can see where they left off instead
    of guessing which window still needs doing.
    """
    decided = store.list_decisions()
    dates = [d["txn_date"] for d in decided if d.get("txn_date")]
    for entry in store.list_cash_entries():
        dates.append(entry["entry_date"])
    if not dates:
        return None
    try:
        return max(date.fromisoformat(d) for d in dates)
    except ValueError:
        return None


def _augment_cycle_counts(df: pd.DataFrame, cycles: list[CycleInfo]) -> None:
    for cycle in cycles:
        rows = df[df["cycle_key"] == cycle.key]
        expenses = rows[
            (rows["direction"] == "debit")
            & (~rows["ignored"])
            & (~rows.get("excluded_from_totals", False))
        ]
        income = rows[(rows["direction"] == "credit") & (~rows["ignored"])]
        queue = review_queue_rows(rows)
        cycle.counts.update(
            {
                "auto": int((rows["match_source"].isin(["exact", "fuzzy"])).sum()),
                "manual": int(rows["is_manual"].sum()),
                "ignored": int(rows["ignored"].sum()),
                "review": int(len(queue)),
                "review_groups": int(queue["description_norm"].nunique()) if len(queue) else 0,
                "income": int(len(income)),
                "settlements_excluded": int(rows.get("excluded_from_totals", pd.Series(dtype=bool)).sum()),
            }
        )
        cycle.sums.update(
            {
                "expense": float(expenses["amount_abs"].sum()),
                "income": float(income["amount_abs"].sum()),
            }
        )


def review_queue_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Rows that still need a human decision.

    Income never enters the queue (the user chose to show it separately), and
    neither do settlements that were EXCLUDED as double-counts -- those are
    reported in their own panel. A settlement that was KEPT, because no
    itemized file covers that issuer, is an ordinary expense and does belong
    here: otherwise the dashboard gate reports "done" while real money sits
    uncategorized.
    """
    if df.empty:
        return df
    excluded = df.get("excluded_from_totals")
    if excluded is None:
        excluded = pd.Series(False, index=df.index)
    # A card refund is handled on the month-closing screen together with the
    # reserved amounts, not here: a queue card asking "which category is this
    # ₪-49?" reads as an expense and invites the wrong answer.
    refund = df.get("is_refund")
    if refund is None:
        refund = pd.Series(False, index=df.index)
    mask = (
        (df["category"].isna())
        & (~df["ignored"])
        & (~excluded.astype(bool))
        & (~refund.fillna(False).astype(bool))
        & (df["direction"] == "debit")
    )
    return df[mask]


def cycle_rows(state: ParsedState, cycle_key: str | None = None) -> pd.DataFrame:
    key = cycle_key or state.selected_cycle
    if key is None:
        return state.df.iloc[0:0]
    return state.df[state.df["cycle_key"] == key]


def find_row(state: ParsedState, txn_id: str):
    matches = state.df[state.df["id"] == txn_id]
    if matches.empty:
        return None
    return matches.iloc[0]


def refresh_dictionary(state: ParsedState) -> tuple[int, int]:
    """Re-read מילון.xlsx after a write and re-apply categorisation."""
    before = state.df["category"].tolist()
    read = read_dictionary_xlsx(state.files["dictionary"].path)
    state.dictionary = build_dictionary(read.df)
    state.dict_df = read.df
    if "dictionary" in state.sources:
        state.sources["dictionary"].update(
            {
                "rows": state.dictionary.rows,
                "distinct_keys": state.dictionary.distinct_keys,
                "categories": len(state.dictionary.categories),
                "category_names": list(state.dictionary.categories),
                "collapsed": list(state.dictionary.collapsed),
                "conflicts": list(state.dictionary.conflicts),
            }
        )
    state.df = _recategorize(state)
    after = state.df["category"].tolist()
    changed = sum(1 for a, b in zip(before, after) if a != b)
    return state.dictionary.rows, changed


def reapply(state: ParsedState) -> ParsedState:
    state.df = _recategorize(state)
    return state
