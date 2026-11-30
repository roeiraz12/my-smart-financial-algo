"""Classification, guards and settlement handling (was scripts/gate_match.py)."""
from __future__ import annotations

import pandas as pd
import pytest

from app.categorize import build_dictionary, categorize_frame
from app.normalize import build_canonical
from app.readers import read_bank, read_credit_xlsx, read_dictionary_xlsx
from app.settlement import itemized_issuers, mark_settlements, reconcile_cycle, settlement_issuer
from app.textnorm import normalize_text, parse_signed_amount, trim_branch_suffix


@pytest.fixture(scope="module")
def dictionary(sample):
    return build_dictionary(read_dictionary_xlsx(sample["dictionary"]).df)


@pytest.fixture(scope="module")
def frame(sample, dictionary):
    df = build_canonical(read_bank(sample["bank_csv"]).df, read_credit_xlsx(sample["credit"]).df)
    covered = itemized_issuers(df)
    df = mark_settlements(df, covered)
    return categorize_frame(df, dictionary), covered


def rows(df: pd.DataFrame, description: str) -> pd.DataFrame:
    return df[df["description"] == description]


# --- text normalisation ----------------------------------------------------

def test_normalize_text():
    assert normalize_text('מרכול הדר בע"מ') == "מרכול הדר"
    assert normalize_text("‏קפה  לימון‎") == "קפה לימון"
    assert normalize_text('טלפון + קופ"ח') == "טלפון קופח"
    assert trim_branch_suffix("סופר השכונה הגפן סניף 12") == "סופר השכונה הגפן"


@pytest.mark.parametrize(
    "raw, value",
    [("120", 120.0), ("3,250", 3250.0), ("-1,204.30", -1204.3), ("48.5-", -48.5), ("(12)", -12.0), ("", None)],
)
def test_parse_signed_amount(raw, value):
    assert parse_signed_amount(raw) == value


# --- the dictionary -----------------------------------------------------------

def test_dictionary_shape(dictionary):
    assert len(dictionary.categories) == 14
    assert len(dictionary.collapsed) == 1          # cosmetic duplicate, same category
    assert dictionary.conflicts == ()
    # Tokens shared across entries carry no signal and are derived, not listed.
    assert {"חניון", "השכונה", "סופר"} <= dictionary.generic_tokens


def test_weak_keys_are_not_fuzzy_matched(dictionary):
    assert all(len(e.key_norm) >= 4 for e in dictionary.fuzzy_entries)


# --- matching ------------------------------------------------------------------

def test_exact_matches_dominate(frame):
    df, _ = frame
    counts = df["match_source"].value_counts()
    assert counts["exact"] > 0.7 * len(df)
    assert rows(df, "STREAMFLIX")["match_source"].eq("exact").all()   # Latin keys too


def test_fuzzy_branch_suffix_is_auto_applied(frame):
    df, _ = frame
    r = rows(df, "סופר השכונה הגפן סניף 12")
    assert len(r) == 2
    assert r["match_source"].eq("fuzzy").all()
    assert r["category"].eq("מכולת").all()


def test_fuzzy_spelling_variant_is_auto_applied(frame):
    df, _ = frame
    r = rows(df, "פיצה בכיכרות").iloc[0]
    assert r.match_source == "fuzzy" and r.category == "אוכל בחוץ" and r.match_score >= 90


def test_fuzzy_80_to_89_is_only_a_suggestion(frame):
    df, _ = frame
    r = rows(df, "קפה לימונה").iloc[0]
    assert r.match_source == "uncategorized" and r.reason == "below_auto"
    assert r.suggestions[0]["category"] == "אוכל בחוץ"
    assert 80 <= r.suggestions[0]["score"] < 90


def test_other_branch_rejected_by_generic_token_guard(frame):
    """The highest fuzzy score is a different branch -- and it is rejected."""
    df, _ = frame
    r = rows(df, "סופר השכונה - התמר").iloc[0]
    assert r.match_source == "uncategorized"
    assert r.reason == "generic_token_only"
    assert rows(df, "חניון העירייה").iloc[0].reason == "generic_token_only"


def test_bank_income_is_exact_only(frame):
    df, _ = frame
    income = df[(df["source"] == "bank") & (df["direction"] == "credit")]
    assert not income["match_source"].eq("fuzzy").any()
    assert income[income["match_source"] == "uncategorized"]["reason"].eq("income_exact_only").all()


# --- settlements -----------------------------------------------------------------

def test_settlement_issuer_patterns():
    assert settlement_issuer(normalize_text("אלפא קארד חיוב")) == "card_a"
    assert settlement_issuer(normalize_text("בטא קארד חיוב")) == "card_b"
    assert settlement_issuer(normalize_text("גמא קארד חיוב")) == "card_c"
    assert settlement_issuer(normalize_text("סופר השכונה - הגפן")) is None


def test_only_itemized_issuers_are_excluded(frame):
    df, covered = frame
    assert covered == frozenset({"card_a", "card_b"})
    s = df[df["is_settlement"]]
    excluded = s[s["excluded_from_totals"]]
    kept = s[~s["excluded_from_totals"]]
    assert set(excluded["settlement_issuer"]) == {"card_a", "card_b"}
    # Card C has no itemized file: dropping its bill would UNDER-count.
    assert set(kept["settlement_issuer"]) == {"card_c"}
    assert kept["flags"].map(lambda f: "settlement_kept_no_itemized" in f).all()
    assert kept["match_source"].eq("uncategorized").all()          # -> review queue
    assert excluded["reason"].eq("settlement").all()


@pytest.mark.parametrize("cycle", ["2026-08-15", "2026-09-15", "2026-10-15"])
def test_card_bills_reconcile_to_itemized_rows(frame, cycle):
    df, covered = frame
    rec = reconcile_cycle(df, cycle, covered)
    itemized = [r for r in rec if r.reason == "itemized_elsewhere"]
    assert len(itemized) == 2
    assert all(abs(r.delta) < 0.01 and r.itemized_count > 0 for r in itemized)
    assert [r.reason for r in rec if r.issuer == "card_c"] == ["no_itemized_file_for_issuer"]
