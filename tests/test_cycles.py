"""The 15th-to-15th engine and stable ids (was scripts/gate_cycles.py)."""
from __future__ import annotations

from datetime import date

import pytest

from app.cycles import cycle_bounds, cycle_key, cycle_label, enumerate_cycles, is_valid_cycle_key, pick_default_cycle
from app.normalize import apply_cycle_basis, build_canonical
from app.readers import read_bank, read_credit_xlsx


@pytest.fixture(scope="module")
def frames(sample):
    return read_bank(sample["bank_csv"]).df, read_credit_xlsx(sample["credit"]).df


@pytest.mark.parametrize(
    "day, key",
    [
        (date(2026, 10, 15), "2026-10-15"),   # the 15th opens a cycle
        (date(2026, 11, 14), "2026-10-15"),   # the 14th closes it
        (date(2026, 11, 15), "2026-11-15"),
        (date(2027, 1, 3), "2026-12-15"),     # across the year boundary
    ],
)
def test_cycle_key(day, key):
    assert cycle_key(day) == key


def test_cycle_bounds_and_label():
    assert cycle_bounds("2026-12-15") == (date(2026, 12, 15), date(2027, 1, 15))
    assert cycle_label("2026-10-15") == "15/10/2026 – 14/11/2026"
    assert is_valid_cycle_key("2026-10-15")
    assert not is_valid_cycle_key("2026-10-03")
    assert not is_valid_cycle_key("nonsense")


def test_cycles_and_default(frames):
    df = build_canonical(*frames)
    cycles = enumerate_cycles(df, today=date(2026, 11, 30))
    keys = [c.key for c in cycles]
    assert keys == ["2026-07-15", "2026-08-15", "2026-09-15", "2026-10-15"]
    by_key = {c.key: c for c in cycles}
    # Card rows from before the bank export starts form a credit-only stub.
    assert "credit_only" in by_key["2026-07-15"].flags
    assert all(by_key[k].complete for k in keys[1:])
    assert pick_default_cycle(cycles) == ("2026-10-15", False)


def test_ids_unique_and_stable(frames):
    df = build_canonical(*frames)
    assert df["id"].is_unique
    again = build_canonical(*frames)
    assert list(df["id"]) == list(again["id"])


def test_identical_same_day_charges_get_ordinals(frames):
    df = build_canonical(*frames)
    dup = df[(df["ordinal"] > 0)]
    assert len(dup) >= 1
    pair = df[(df["description"] == dup.iloc[0]["description"]) & (df["date"] == dup.iloc[0]["date"])]
    assert sorted(pair["ordinal"]) == list(range(len(pair)))
    assert pair["id"].is_unique


def test_billing_basis_moves_cycles_not_ids(frames):
    tx = build_canonical(*frames, basis="transaction")
    bl = apply_cycle_basis(tx, "billing")
    assert list(tx["id"]) == list(bl["id"])
    credit = bl["source"] == "credit"
    assert (tx.loc[credit, "cycle_key"] != bl.loc[credit, "cycle_key"]).any()


def test_income_and_internal_transfers(frames):
    df = build_canonical(*frames)
    income = df[(df["source"] == "bank") & (df["direction"] == "credit")]
    assert len(income) >= 6
    internal = df[df["flags"].map(lambda f: "possible_internal_transfer" in f)]
    assert len(internal) == 1
    # No card row is ever income -- a refund is a negative expense.
    assert not ((df["source"] == "credit") & (df["direction"] == "credit")).any()
    refunds = df[df["is_refund"]]
    assert len(refunds) == 1 and (refunds["amount_abs"] < 0).all()
    assert df["is_pending"].sum() == 2
