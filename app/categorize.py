"""Matching transaction descriptions to dictionary categories.

Exact normalised match first, then rapidfuzz token_set_ratio behind four
guards. The guards matter more than the threshold: on real statements the
single highest fuzzy score can be a WRONG match (a different branch of the
same supermarket chain), and
Latin-script merchants score 0 against Hebrew keys.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd
from rapidfuzz import fuzz, process

from .config import CATEGORY_ORDER, settings
from .textnorm import normalize_text, tokens, trim_branch_suffix

MatchSource = str  # exact | fuzzy | learned | manual | dictionary-write | split | uncategorized


def ordered_categories(found: set[str] | frozenset[str]) -> tuple[str, ...]:
    """The canonical list, plus anything extra the xlsx contains.

    Categories in CATEGORY_ORDER exist even with no mapping row behind them, so
    a new budget line is usable immediately. Anything the user adds in Excel is
    appended rather than dropped, so nothing can silently go missing.
    """
    extras = sorted(c for c in found if c and c not in CATEGORY_ORDER)
    return tuple(CATEGORY_ORDER) + tuple(extras)


@dataclass(frozen=True)
class DictEntry:
    category: str
    key_raw: str
    key_norm: str
    excel_row: int
    key_tokens: frozenset[str]


@dataclass
class Dictionary:
    entries: tuple[DictEntry, ...] = ()
    by_norm: Mapping[str, DictEntry] = field(default_factory=dict)
    # Aligned with `fuzzy_entries`, not with `entries`.
    fuzzy_entries: tuple[DictEntry, ...] = ()
    choices: tuple[str, ...] = ()
    collapsed: tuple[dict[str, Any], ...] = ()
    conflicts: tuple[dict[str, Any], ...] = ()
    generic_tokens: frozenset[str] = frozenset()
    categories: tuple[str, ...] = ()

    @property
    def rows(self) -> int:
        return len(self.entries)

    @property
    def distinct_keys(self) -> int:
        return len(self.by_norm)


def _is_weak_key(entry: DictEntry) -> bool:
    """Guard G1: keys too short or too generic to fuzzy-match safely.

    token_set_ratio returns 100 whenever the key's token set is a subset of the
    query's, so a two-character key like 'גל' would otherwise match 'גלגל',
    'גלידה' and anything else containing those letters.
    """
    if len(entry.key_norm) < 4:
        return True
    if len(entry.key_tokens) <= 1 and len(entry.key_norm) < 6:
        return True
    return False


def build_dictionary(df: pd.DataFrame) -> Dictionary:
    entries: list[DictEntry] = []
    for row in df.itertuples():
        key_norm = normalize_text(row.expense)
        if not key_norm:
            continue
        entries.append(
            DictEntry(
                category=str(row.category).strip(),
                key_raw=str(row.expense).strip(),
                key_norm=key_norm,
                excel_row=int(row.excel_row),
                key_tokens=tokens(key_norm),
            )
        )

    grouped: dict[str, list[DictEntry]] = defaultdict(list)
    for entry in entries:
        grouped[entry.key_norm].append(entry)

    by_norm: dict[str, DictEntry] = {}
    collapsed: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for key_norm, group in grouped.items():
        # First Excel row wins for matching, deterministically.
        group = sorted(group, key=lambda e: e.excel_row)
        by_norm[key_norm] = group[0]
        if len(group) == 1:
            continue
        cats = {e.category for e in group}
        if len(cats) == 1:
            collapsed.append(
                {
                    "norm": key_norm,
                    "raw": [e.key_raw for e in group],
                    "rows": [e.excel_row for e in group],
                    "category": group[0].category,
                }
            )
        else:
            # Never resolved silently: a key mapping to two categories splits a
            # budget line in half with no visible cause.
            conflicts.append(
                {
                    "norm": key_norm,
                    "raw": [e.key_raw for e in group],
                    "rows": [e.excel_row for e in group],
                    "categories": sorted(cats),
                    "winner": group[0].category,
                    "message": (
                        f"המפתח '{group[0].key_raw}' מופיע במילון עם "
                        f"{len(cats)} קטגוריות שונות"
                    ),
                }
            )

    # Generic tokens are derived from the dictionary itself rather than a
    # hand-maintained stopword list: a token appearing in two categories, or in
    # three entries, carries no discriminative power here.
    token_categories: dict[str, set[str]] = defaultdict(set)
    token_counts: dict[str, int] = defaultdict(int)
    for entry in by_norm.values():
        for token in entry.key_tokens:
            token_categories[token].add(entry.category)
            token_counts[token] += 1
    generic = {
        token
        for token in token_counts
        if len(token_categories[token]) >= 2 or token_counts[token] >= 3 or len(token) <= 2
    }

    fuzzy_entries = tuple(e for e in by_norm.values() if not _is_weak_key(e))
    categories = ordered_categories({e.category for e in entries})

    return Dictionary(
        entries=tuple(entries),
        by_norm=by_norm,
        fuzzy_entries=fuzzy_entries,
        choices=tuple(e.key_norm for e in fuzzy_entries),
        collapsed=tuple(collapsed),
        conflicts=tuple(conflicts),
        generic_tokens=frozenset(generic),
        categories=categories,
    )


def _discriminative(query_tokens: frozenset[str], entry: DictEntry, generic: frozenset[str]) -> bool:
    """Guard G2: require a shared token that actually distinguishes.

    'חניון העירייה' vs 'חניון הנמל מרכז' share only 'חניון', which the
    dictionary itself marks generic -- rejected regardless of score. This guard
    is scorer-independent, so it still holds if the scorer is swapped later.
    """
    overlap = query_tokens & entry.key_tokens
    return any(len(t) >= 3 and t not in generic for t in overlap)


def categorize_frame(
    df: pd.DataFrame,
    dictionary: Dictionary,
    *,
    suggest: float | None = None,
    auto: float | None = None,
    display_floor: float | None = None,
    margin: float | None = None,
) -> pd.DataFrame:
    """Add category / match_score / match_source / matched_key / suggestions."""
    suggest = settings.fuzzy_suggest if suggest is None else suggest
    auto = settings.fuzzy_auto if auto is None else auto
    display_floor = settings.fuzzy_display_floor if display_floor is None else display_floor
    margin = settings.fuzzy_margin if margin is None else margin

    df = df.copy()
    n = len(df)
    category: list[str | None] = [None] * n
    score: list[float | None] = [None] * n
    source: list[str] = ["uncategorized"] * n
    matched: list[str | None] = [None] * n
    reason: list[str | None] = [None] * n
    suggestions: list[list[dict[str, Any]]] = [[] for _ in range(n)]

    if n == 0:
        for col, val in (
            ("category", category),
            ("match_score", score),
            ("match_source", source),
            ("matched_key", matched),
            ("reason", reason),
            ("suggestions", suggestions),
        ):
            df[col] = val
        return df

    # Only a settlement we actually dropped is skipped; a kept one still gets
    # a dictionary match like any other expense.
    is_settlement = (
        df["excluded_from_totals"]
        if "excluded_from_totals" in df.columns
        else pd.Series([False] * n, index=df.index)
    )

    # Which rows are eligible for fuzzy scoring at all.
    queries: list[str] = []
    query_rows: list[int] = []

    for pos, row in enumerate(df.itertuples()):
        if bool(is_settlement.iloc[pos]):
            reason[pos] = "settlement"
            continue

        norm = row.description_norm
        # 1. Exact.
        hit = dictionary.by_norm.get(norm)
        if hit is not None:
            category[pos] = hit.category
            score[pos] = 100.0
            source[pos] = "exact"
            matched[pos] = hit.key_raw
            continue

        # G6: bank income is exact-only. A salary description has no business
        # fuzzy-matching a grocery key, and this removes most of the
        # false-positive surface for free.
        if row.source == "bank" and row.direction == "credit":
            reason[pos] = "income_exact_only"
            continue

        # G5: trim branch noise from the query before scoring.
        queries.append(trim_branch_suffix(norm) or norm)
        query_rows.append(pos)

    if queries and dictionary.choices:
        # processor=None is deliberate: rapidfuzz's default processor would
        # re-normalise internally and score a different string than the
        # matched_key we report -- an unfalsifiable debugging problem.
        matrix = process.cdist(
            queries,
            dictionary.choices,
            scorer=fuzz.token_set_ratio,
            processor=None,
            dtype=np.float32,
            workers=-1,
        )

        for qi, pos in enumerate(query_rows):
            row_scores = matrix[qi]
            order = np.argsort(row_scores)[::-1]
            query_tokens = tokens(queries[qi])

            ranked: list[tuple[DictEntry, float]] = []
            for idx in order[:8]:
                value = float(row_scores[idx])
                if value < display_floor:
                    break
                ranked.append((dictionary.fuzzy_entries[int(idx)], value))

            suggestions[pos] = [
                {"category": e.category, "key": e.key_raw, "score": round(s, 1)}
                for e, s in ranked[:3]
            ]

            if not ranked:
                reason[pos] = "no_match"
                continue

            best_entry, best_score = ranked[0]

            # G2: discriminative overlap.
            if not _discriminative(query_tokens, best_entry, dictionary.generic_tokens):
                reason[pos] = "generic_token_only"
                continue

            # G4: margin. Two near-tied keys that disagree is a coin flip.
            if len(ranked) > 1:
                second_entry, second_score = ranked[1]
                if (
                    best_score - second_score < margin
                    and second_entry.category != best_entry.category
                ):
                    reason[pos] = "ambiguous_match"
                    continue

            # G3: two bands.
            if best_score >= auto:
                category[pos] = best_entry.category
                score[pos] = round(best_score, 1)
                source[pos] = "fuzzy"
                matched[pos] = best_entry.key_raw
            elif best_score >= suggest:
                reason[pos] = "below_auto"
            else:
                reason[pos] = "below_threshold"

    df["category"] = category
    df["match_score"] = score
    df["match_source"] = source
    df["matched_key"] = matched
    df["reason"] = reason
    df["suggestions"] = suggestions
    return df
