"""Learning, splits, reserved amounts, refunds and the audit trail
(was scripts/gate_learning.py). Each test starts from a clean database."""
from __future__ import annotations

import openpyxl
import pytest

from app import pipeline, store
from app.textnorm import normalize_text
from conftest import CYCLE


def queue(c, limit=500):
    return c.get("/api/transactions", params={"filter": "review", "grouped": "true", "limit": limit}).json()["items"]


def summary(c, **params):
    return c.get("/api/summary", params=params).json()


def dict_rows(path):
    wb = openpyxl.load_workbook(path)
    try:
        return wb.worksheets[0].max_row - 1
    finally:
        wb.close()


def balances(rec) -> bool:
    total = rec["categorized"] + rec["uncategorized"] + rec["excluded"] + rec["ignored"] + rec["income"]
    return abs(total - rec["file_total"]) < 0.01


# --- 1-3: categories and learning -------------------------------------------------

def test_keyless_category_is_assignable_and_learned(api, sample):
    rows_before = dict_rows(sample["dictionary"])
    target = queue(api)[0]
    r = api.post("/api/decisions/assign", json={"txn_ids": target["ids"], "category": "קוסמטיקה + פארם"})
    assert r.status_code == 200
    assert dict_rows(sample["dictionary"]) == rows_before          # no dictionary write

    api.post("/api/parse", json={"force": True})
    detail = api.get(f"/api/transactions/{target['ids'][0]}").json()["transaction"]
    assert detail["category"] == "קוסמטיקה + פארם"
    key = normalize_text(target["description"])
    assert store.learned_mappings().get(key) == "קוסמטיקה + פארם"

    # The most recent decision wins...
    api.post("/api/decisions/assign", json={"txn_ids": target["ids"], "category": "פנאי"})
    assert store.learned_mappings().get(key) == "פנאי"
    # ...and clearing it forgets the merchant.
    for tid in target["ids"]:
        store.clear_decision(tid)
    assert key not in store.learned_mappings()


def test_learned_merchant_is_applied_in_other_cycles(api):
    """Classify a merchant once; its rows in another month follow."""
    group = next(g for g in queue(api) if g["description"] == "ZOOMIX DIGITAL")
    api.post("/api/decisions/assign", json={"txn_ids": group["ids"], "category": "פנאי"})
    api.put("/api/cycle", json={"key": "2026-09-15"})
    api.post("/api/parse", json={"force": True})
    other = api.get("/api/transactions", params={"filter": "all", "cycle": "2026-09-15", "limit": 500}).json()
    rows = [t for t in other["items"] if t["description"] == "ZOOMIX DIGITAL"]
    assert rows and all(t["category"] == "פנאי" and t["match_source"] == "learned" for t in rows)
    assert all(g["description"] != "ZOOMIX DIGITAL" for g in queue(api))


# --- 4: splits -----------------------------------------------------------------

def test_split_single_transaction(api):
    items = queue(api)
    biggest = max(items, key=lambda g: g["amount"])
    txn, original, merchant = biggest["ids"][0], biggest["amount"], biggest["description"]
    half = round(original / 2, 2)
    rest = round(original - half, 2)

    bad = api.post("/api/decisions/split", json={"txn_id": txn, "parts": [
        {"amount": half, "category": "מכולת"}, {"amount": rest + 1, "category": "פנאי"}]})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "split_mismatch"
    one = api.post("/api/decisions/split", json={"txn_id": txn, "parts": [{"amount": original, "category": "מכולת"}]})
    assert one.status_code == 422

    pre = {x["category"]: x["total"] for x in summary(api, cycle=CYCLE)["categories"]}
    good = api.post("/api/decisions/split", json={"txn_id": txn, "parts": [
        {"amount": half, "category": "מכולת"}, {"amount": rest, "category": "קוסמטיקה + פארם"}]})
    assert good.status_code == 200
    s = summary(api, cycle=CYCLE)
    cats = {x["category"]: x["total"] for x in s["categories"]}
    assert abs(cats.get("מכולת", 0) - pre.get("מכולת", 0) - half) < 0.02
    assert abs(cats.get("קוסמטיקה + פארם", 0) - pre.get("קוסמטיקה + פארם", 0) - rest) < 0.02
    assert all(g["description"] != merchant for g in queue(api))
    assert balances(s["reconciliation"])

    r = api.post("/api/decisions/assign", json={"txn_id": f"{txn}:0", "category": "ילדים"})
    assert r.status_code == 200
    cats2 = {x["category"]: x["total"] for x in summary(api, cycle=CYCLE)["categories"]}
    assert abs(cats2.get("ילדים", 0) - pre.get("ילדים", 0) - half) < 0.02

    assert api.delete(f"/api/decisions/split/{txn}").status_code == 200
    assert any(g["description"] == merchant for g in queue(api))


def test_split_group_total(api):
    grp = next(x for x in queue(api) if x["count"] > 1 and x["total"] > 3)
    total = grp["total"]
    head = round(total / 3, 2)
    tail = round(total - head, 2)
    r = api.post("/api/decisions/split-group", json={"txn_ids": grp["ids"], "parts": [
        {"amount": head, "category": "מכולת"}, {"amount": tail, "category": "אוכל בחוץ"}]})
    assert r.status_code == 200
    alloc = r.json().get("allocation") or {}
    for tid, parts in alloc.items():
        if parts:
            own = next(o["amount"] for o in grp["occurrences"] if o["id"] == tid)
            assert abs(sum(p["amount"] for p in parts) - own) < 0.02
    cats = {x["category"]: x["total"] for x in summary(api)["categories"]}
    assert cats.get("מכולת", 0) >= head - 0.02

    mismatch = api.post("/api/decisions/split-group", json={"txn_ids": grp["ids"], "parts": [
        {"amount": 1, "category": "מכולת"}, {"amount": 2, "category": "פנאי"}]})
    assert mismatch.status_code == 422

    for i in grp["ids"]:
        api.delete(f"/api/decisions/split/{i}")
        api.delete(f"/api/decisions/{i}", params={"remove_dictionary_row": 0})
    left = pipeline.get_state().df
    left = left[left["description"] == grp["description"]]
    real = left[~left["is_split_parent"].astype(bool)]
    in_cycle = real[real["cycle_key"] == CYCLE]
    assert len(in_cycle) == grp["count"]
    assert abs(float(in_cycle["amount_abs"].sum()) - total) < 0.02


# --- 5: deleting one cycle's work -------------------------------------------------

def test_delete_cycle_work(api):
    items = queue(api)
    for g in items[:3]:
        api.post("/api/decisions/assign", json={"txn_ids": g["ids"], "category": "מכולת"})
    api.post("/api/decisions/ignore", json={"txn_ids": items[3]["ids"]})
    seeded = api.get("/api/decisions/by-cycle").json()["cycles"]
    assert seeded and seeded[0]["total"] >= 4

    assert api.delete("/api/cycle/2026-08-03/decisions").status_code == 400
    before_review = summary(api)["review_pending"]
    wiped = api.delete(f"/api/cycle/{CYCLE}/decisions")
    assert wiped.status_code == 200
    deleted = wiped.json()["deleted"]
    assert deleted.get("assign", 0) + deleted.get("ignore", 0) == seeded[0]["total"]
    assert wiped.json()["backup"]
    assert wiped.json()["learned_forgotten"] >= 3
    assert not [x for x in api.get("/api/decisions/by-cycle").json()["cycles"] if x["key"] == CYCLE]
    after = summary(api)
    assert after["review_pending"] > before_review
    assert balances(after["reconciliation"])


# --- 6: recalculation is idempotent ---------------------------------------------

def test_cash_and_recalculation_are_idempotent(api):
    api.post("/api/cash", json={"date": CYCLE, "description": "בדיקת כפילות", "amount": 100,
                                "category": "מכולת", "direction": "debit"})
    totals, cash_rows = [], []
    for _ in range(4):
        totals.append(summary(api)["expense_total"])
        st = pipeline.get_state()
        cash_rows.append(int((st.df["source"] == "cash").sum()))
        pipeline.reapply(st)
    assert set(cash_rows) == {1}
    assert len(set(totals)) == 1


# --- 8: reserved amounts and refunds ----------------------------------------------

def test_refunds_are_negative_and_never_queued(api):
    rows = pipeline.get_state().df
    assert int(((rows["source"] == "credit") & (rows["direction"] == "credit")).sum()) == 0
    refunds = rows[rows["is_refund"].astype(bool)]
    assert len(refunds) == 1 and bool((refunds["amount_abs"] < 0).all())
    ids = set(refunds["id"])
    assert not any(i in ids for g in queue(api) for i in g["ids"])


def test_reserved_amounts(api):
    from app.api.routes import _finalize_rows

    bounds = api.get("/api/range").json()["data_bounds"]
    api.put("/api/range", json={"start": bounds["min"], "end": bounds["max"]})
    fin = api.get("/api/finalize").json()
    reserved = fin["pending"]
    # Only FINAL_AMOUNT_CATEGORIES are asked about: the fuel hold, not the pharmacy one.
    assert [(i["description"], i["category"]) for i in reserved] == [("תחנת דלק הנתיב", "נסיעות")]

    off = next(r for _, r in _finalize_rows(pipeline.get_state())[0].iterrows() if r["category"] != "נסיעות")
    api.post("/api/finalize/amount", json={"txn_id": off["id"], "amount": 7})
    assert any(i["id"] == off["id"] for i in api.get("/api/finalize").json()["pending"])
    api.delete(f"/api/finalize/amount/{off['id']}")
    assert not any(i["id"] == off["id"] for i in api.get("/api/finalize").json()["pending"])

    target = reserved[0]
    before = summary(api)["reconciliation"]["file_total"]
    r = api.post("/api/finalize/amount", json={"txn_id": target["id"], "amount": 281.4})
    assert r.status_code == 200
    detail = api.get(f"/api/transactions/{target['id']}").json()["transaction"]
    assert abs(detail["amount"] - 281.4) < 0.01 and detail["amount_overridden"]
    totals = []
    for _ in range(3):
        totals.append(summary(api)["reconciliation"]["file_total"])
        pipeline.reapply(pipeline.get_state())
    assert len(set(totals)) == 1
    assert api.post("/api/finalize/amount", json={"txn_id": target["id"], "amount": 0}).status_code == 422
    api.delete(f"/api/finalize/amount/{target['id']}")
    assert abs(summary(api)["reconciliation"]["file_total"] - before) < 0.01
    assert not any(w["code"] == "settlement_delta" for w in summary(api)["warnings"])


# --- 9: the audit trail ---------------------------------------------------------

def _classify_everything(c):
    """Empty the queue so the summary is no longer gated."""
    cats = c.post("/api/parse", json={}).json()["category_order"]
    for i, g in enumerate(queue(c)):
        c.post("/api/decisions/assign", json={"txn_ids": g["ids"], "category": cats[i % len(cats)]})


def test_audit_balances_to_the_agora(api):
    _classify_everything(api)
    s = summary(api)
    assert s["gated"] is False and s["review_pending"] == 0
    a = s["audit"]
    assert abs(sum(r["total"] for r in a["window_rows"]) - a["window_total"]["total"]) < 0.02
    assert sum(r["count"] for r in a["window_rows"]) == a["window_total"]["count"]
    assert a["balanced"], a["delta"]
    assert all(f["rows_in"] for f in a["files"])


def test_split_does_not_disturb_the_audit(api):
    _classify_everything(api)
    a = summary(api)["audit"]
    rows = pipeline.range_rows(pipeline.get_state())
    victim = rows[rows["category"].notna() & (rows["direction"] == "debit")
                  & (~rows["is_split_part"].astype(bool)) & (rows["amount_abs"] > 50)]
    vid = str(victim.iloc[0]["id"])
    vamount = round(float(victim.iloc[0]["amount_abs"]), 2)
    r = api.post("/api/decisions/split", json={"txn_id": vid, "parts": [
        {"amount": 20, "category": "מכולת"}, {"amount": round(vamount - 20, 2), "category": "פנאי"}]})
    assert r.status_code == 200
    a2 = summary(api)["audit"]
    assert a2["balanced"]
    assert abs(a2["window_total"]["total"] - a["window_total"]["total"]) < 0.02
    assert a2["window_total"]["count"] == a["window_total"]["count"]


def test_undoing_a_split_restores_the_category(api):
    rows = pipeline.range_rows(pipeline.get_state())
    seed = rows[rows["category"].notna() & (~rows["is_split_part"].astype(bool)) & (rows["amount_abs"] > 10)]
    oid = str(seed.iloc[0]["id"])
    api.post("/api/decisions/assign", json={"txn_ids": [oid], "category": "ילדים"})
    oamount = round(float(seed.iloc[0]["amount_abs"]), 2)
    part = round(oamount / 2, 2)
    api.post("/api/decisions/split", json={"txn_id": oid, "parts": [
        {"amount": part, "category": "מכולת"}, {"amount": round(oamount - part, 2), "category": "פנאי"}]})
    assert store.get_decision(oid) is not None
    api.delete(f"/api/decisions/split/{oid}")
    restored = api.get(f"/api/transactions/{oid}").json()["transaction"]
    assert restored["category"] == "ילדים"
    assert abs(restored["amount"] - oamount) < 0.02


def test_ignore_and_restore(api):
    rows = pipeline.range_rows(pipeline.get_state())
    pick = rows[rows["category"].notna() & (~rows["is_split_part"].astype(bool))]
    pid, was = str(pick.iloc[0]["id"]), str(pick.iloc[0]["category"])
    api.post("/api/decisions/ignore", json={"txn_ids": [pid]})
    ignored = api.get("/api/transactions", params={"filter": "ignored", "limit": 500}).json()["items"]
    assert any(i["id"] == pid for i in ignored)
    categorized = api.get("/api/transactions", params={"filter": "categorized", "limit": 500}).json()["items"]
    assert not any(i["id"] == pid for i in categorized)
    api.delete(f"/api/decisions/{pid}", params={"remove_dictionary_row": 0})
    back = api.get(f"/api/transactions/{pid}").json()["transaction"]
    assert back["category"] == was


# --- 10: a split part pushed to next month -------------------------------------------

def test_deferred_split_part(api):
    _classify_everything(api)
    defer = api.post("/api/parse", json={}).json()["deferred_category"]
    rows = pipeline.range_rows(pipeline.get_state())
    cand = rows[rows["category"].notna() & (rows["direction"] == "debit")
                & (~rows["is_split_part"].astype(bool)) & (rows["amount_abs"] > 40)]
    did = str(cand.iloc[0]["id"])
    damount = round(float(cand.iloc[0]["amount_abs"]), 2)
    keep = round(damount / 2, 2)
    push = round(damount - keep, 2)
    before = summary(api)

    allpush = api.post("/api/decisions/split", json={"txn_id": did, "parts": [
        {"amount": keep, "category": defer}, {"amount": push, "category": defer}]})
    assert allpush.status_code == 422

    r = api.post("/api/decisions/split", json={"txn_id": did, "parts": [
        {"amount": keep, "category": "מכולת"}, {"amount": push, "category": defer}]})
    assert r.status_code == 200
    after = summary(api)
    assert abs((before["expense_total"] - after["expense_total"]) - push) < 0.02
    assert abs(after["deferred"]["total"] - push) < 0.02
    assert after["ignored"]["count"] == before["ignored"]["count"]
    assert abs(after["audit"]["window_total"]["total"] - before["audit"]["window_total"]["total"]) < 0.02
    assert after["audit"]["balanced"]
    line = next((o for o in after["audit"]["outcome"] if o["key"] == "deferred"), None)
    assert line and abs(line["total"] - push) < 0.02
    listed = api.get("/api/transactions", params={"filter": "ignored", "limit": 500}).json()["items"]
    part = next(i for i in listed if i.get("match_source") == "deferred")
    assert part["split_parent_id"] == did

    api.delete(f"/api/decisions/split/{did}")
    back = summary(api)
    assert abs(back["expense_total"] - before["expense_total"]) < 0.02
    assert back["deferred"]["count"] == 0


# --- 11: review findings ---------------------------------------------------------------

def test_ignore_keeps_learning_and_restores_exact_category(api):
    rows = pipeline.range_rows(pipeline.get_state())
    pick = rows[rows["category"].notna() & (rows["direction"] == "debit") & (~rows["is_split_part"].astype(bool))]
    rid = str(pick.iloc[0]["id"])
    api.post("/api/decisions/assign", json={"txn_ids": [rid], "category": "ילדים"})
    learned_before = dict(store.learned_mappings())
    api.post("/api/decisions/ignore", json={"txn_ids": [rid]})
    assert store.learned_mappings() == learned_before
    back = api.delete(f"/api/decisions/{rid}", params={"remove_dictionary_row": 0}).json()
    assert back["restored_category"] == "ילדים"
    assert api.get(f"/api/transactions/{rid}").json()["transaction"]["is_manual"]


def test_locked_dictionary_never_costs_the_classification(api, sample):
    lock = sample["dictionary"].parent / ("~$" + sample["dictionary"].name)
    lock.write_bytes(b"")
    gid = queue(api, limit=5)[0]["ids"]
    r = api.post("/api/decisions/assign", json={"txn_ids": gid, "category": "מכולת", "write_dictionary": True})
    assert r.status_code == 200
    assert store.get_decision(gid[0]) is not None
    assert r.json()["dictionary"]["status"] == "failed"
    assert store.get_decision(gid[0])["wrote_dict"] == 0


def test_consecutive_db_backups_are_distinct(api):
    first = store.backup_db()
    second = store.backup_db()
    assert first != second and first.exists() and second.exists()


@pytest.mark.parametrize("category", ["ילדים", "כיס אישי א", "כיס אישי ב"])
def test_generic_categories_exist(api, category):
    assert category in api.post("/api/parse", json={}).json()["category_order"]
