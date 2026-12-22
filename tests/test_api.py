"""The HTTP API end to end (was scripts/gate_api.py and scripts/gate_decisions.py)."""
from __future__ import annotations

import json
import zipfile

import openpyxl
import pytest

from conftest import CYCLE


def queue(c, limit=500):
    return c.get("/api/transactions", params={"filter": "review", "grouped": "true", "limit": limit}).json()


def dict_state(path):
    wb = openpyxl.load_workbook(path)
    ws = wb.worksheets[0]
    with zipfile.ZipFile(path) as z:
        webext = sorted(n for n in z.namelist() if n.startswith("xl/webextensions/"))
    state = (
        ws.max_row,
        {n: ws.tables[n].ref for n in ws.tables},
        webext,
        [(r[0].value, r[1].value) for r in ws.iter_rows(min_row=1, max_col=2)],
    )
    wb.close()
    return state


def test_health(api):
    j = api.get("/api/health").json()
    assert j["ok"] is True


def test_parse(api):
    j = api.post("/api/parse", json={}).json()
    assert [c["key"] for c in j["cycles"]] == ["2026-07-15", "2026-08-15", "2026-09-15", "2026-10-15"]
    assert len(j["category_order"]) == 14
    assert all(c in j["categories"] for c in j["category_order"])
    assert j["deferred_category"] not in j["categories"]


def test_summary_is_gated_until_queue_is_empty(api):
    s = api.get("/api/summary").json()
    assert s["gated"] is True
    assert s["review_pending"] > 0


def test_review_queue_groups(api):
    q = queue(api)
    descriptions = {g["description"]: g for g in q["items"]}
    # The card with no itemized file is in the queue; the itemized ones are not.
    assert "גמא קארד חיוב" in descriptions
    assert "אלפא קארד חיוב" not in descriptions
    # Unknown merchants, grouped across the cycle.
    assert descriptions["כלבו המציאות"]["count"] == 2
    assert descriptions["קפה לימונה"]["suggestions"][0]["category"] == "אוכל בחוץ"
    # Income and refunds never enter the queue.
    assert not any("משכורת" in d for d in descriptions)
    assert "אופנת העמק" not in descriptions


def test_reconcile_endpoint(api):
    j = api.get("/api/reconcile").json()
    assert j["covered_issuers"] == ["card_a", "card_b"]
    reasons = {i["issuer"]: i["reason"] for i in j["items"]}
    assert reasons == {"card_a": "itemized_elsewhere", "card_b": "itemized_elsewhere",
                       "card_c": "no_itemized_file_for_issuer"}


def test_dictionary_endpoint(api):
    j = api.get("/api/dictionary").json()
    assert j["rows"] > 30
    assert len(j["collapsed"]) == 1 and j["conflicts"] == []


def test_cycle_validation(api):
    assert api.put("/api/cycle", json={"key": "2026-08-03"}).status_code == 400
    assert api.put("/api/cycle", json={"key": "2030-08-15"}).status_code == 404
    assert api.put("/api/cycle", json={"key": "2026-09-15"}).json()["selected_cycle"] == "2026-09-15"
    assert api.get("/api/transactions/deadbeef").status_code == 404


def test_billing_basis_toggle(api):
    before = {c["key"]: c["counts"]["total"] for c in api.get("/api/cycles").json()["cycles"]}
    r = api.put("/api/settings", json={"credit_cycle_basis": "billing"})
    assert r.status_code == 200
    after = {c["key"]: c["counts"]["total"] for c in api.get("/api/cycles").json()["cycles"]}
    assert before != after
    api.put("/api/settings", json={"credit_cycle_basis": "transaction"})
    restored = {c["key"]: c["counts"]["total"] for c in api.get("/api/cycles").json()["cycles"]}
    assert restored == before


def test_export_csv(api):
    e = api.get("/api/export")
    assert e.status_code == 200
    assert e.content[:3] == b"\xef\xbb\xbf"
    assert "text/csv" in e.headers["content-type"]


def test_decisions_round_trip_leaves_dictionary_clean(api, sample):
    """Assign, assign + write dictionary, ignore, re-parse, then undo all three."""
    dictionary = sample["dictionary"]
    r0, t0, f0, rows0 = dict_state(dictionary)
    q = queue(api)
    baseline = api.get("/api/summary").json()["review_pending"]
    g1, g2, g3 = q["items"][0], q["items"][1], q["items"][2]

    r = api.post("/api/decisions/assign", json={"txn_ids": g1["ids"], "category": "הוצאות חד פעמיות"})
    assert r.status_code == 200
    assert dict_state(dictionary)[0] == r0

    r = api.post("/api/decisions/assign",
                 json={"txn_ids": g2["ids"], "category": "כיס אישי א", "write_dictionary": True})
    assert r.status_code == 200
    assert r.json()["dictionary"]["status"] == "written"
    r1, t1, f1, rows1 = dict_state(dictionary)
    assert r1 == r0 + 1 and f1 == f0
    assert rows1[-1] == ("כיס אישי א", g2["description"])
    assert all(ref.endswith(str(r1)) for ref in t1.values())

    r = api.post("/api/decisions/ignore", json={"txn_ids": g3["ids"], "note": "העברה בין חשבונות"})
    assert r.status_code == 200

    s = api.get("/api/summary").json()
    decided = len(g1["ids"]) + len(g2["ids"]) + len(g3["ids"])
    assert s["review_pending"] == baseline - decided

    # Decisions are keyed by content hash, so they survive a forced re-read.
    api.post("/api/parse", json={"force": True})
    assert api.get("/api/summary").json()["review_pending"] == s["review_pending"]
    manual = api.get("/api/transactions", params={"filter": "manual"}).json()
    assert manual["total"] >= len(g1["ids"]) + len(g2["ids"])

    for g, remove in ((g2, 1), (g1, 0), (g3, 0)):
        for tid in g["ids"]:
            rr = api.delete(f"/api/decisions/{tid}", params={"remove_dictionary_row": remove})
            assert rr.status_code == 200
    r2, t2, f2, rows2 = dict_state(dictionary)
    assert (r2, t2, f2, rows2) == (r0, t0, f0, rows0)
    assert api.get("/api/summary").json()["review_pending"] == baseline


def test_same_origin_and_content_type_guards(api):
    assert api.post("/api/parse", json={}, headers={"Origin": "http://evil.example"}).status_code == 403
    assert api.post("/api/parse", content="x=1", headers={"Content-Type": "text/plain"}).status_code == 415
    assert api.get("/api/docs").status_code == 404
    assert api.get("/api/health").status_code == 200


def test_range_window(api):
    bounds = api.get("/api/range").json()["data_bounds"]
    assert bounds["min"] <= "2026-08-15" and bounds["max"] >= "2026-11-14"
    r = api.put("/api/range", json={"start": "2026-10-15", "end": "2026-11-14"})
    assert r.status_code == 200
    items = api.get("/api/transactions", params={"filter": "all", "limit": 500}).json()["items"]
    assert items and all("2026-10-15" <= i["date"] <= "2026-11-14" for i in items)


def test_cycle_used_by_tests_is_the_default(api):
    assert api.post("/api/parse", json={}).json()["selected_cycle"] == CYCLE


def test_summary_label_names_the_chosen_window(api):
    """The heading must name the window the figures came from.

    `selected_cycle` is a 15th-to-15th key that PUT /range never updates, so
    labelling the summary with it put October's heading over November's
    spending.
    """
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    label = api.get("/api/summary").json()["cycle"]["label"]
    assert "14/10/2026" in label and "15/11/2026" in label, label


# --- where the month starts -------------------------------------------------
#
# A date cannot settle the boundary on its own: the 14th-16th carry the tail of
# one month and the head of the next, so the window's start can be pinned to a
# transaction and everything before it in reading order drops out.

def _credit(api):
    """The credit file's picker payload: every row, plus each edge's opening."""
    return next(
        s for s in api.get("/api/start-rows").json()["sources"] if s["source"] == "credit"
    )


def _release(api):
    api.put("/api/start-rows", json={"credit": {"start": None, "end": None},
                                     "bank": {"start": None, "end": None}})


def test_the_picker_offers_the_whole_file_and_opens_on_the_dates(api):
    """The band only decides where the picker opens; every row is reachable.

    The opening position is the row the DATES already pick -- first in the
    window for a start, last for an end -- so confirming without touching
    anything reproduces exactly what the dates alone would have done.
    """
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    _release(api)
    credit = _credit(api)
    rows = credit["rows"]
    assert len(rows) > 20, "the picker should carry the whole file"
    inside = [r for r in rows if r["in_window"]]
    assert inside, "the window should contain something"
    assert rows[credit["start"]["index"]]["id"] == inside[0]["id"]
    assert rows[credit["end"]["index"]]["id"] == inside[-1]["id"]


def test_start_row_cuts_everything_before_it(api):
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    _release(api)
    before = api.get("/api/summary").json()["audit"]["window_total"]

    credit = _credit(api)
    pick = credit["rows"][credit["start"]["index"] + 2]
    api.put("/api/start-rows", json={"credit": {"start": pick["id"]}})
    after = api.get("/api/summary").json()["audit"]

    assert after["window_total"]["count"] < before["count"], "rows before the anchor must drop"
    assert after["balanced"], after["delta"]

    api.put("/api/start-rows", json={"credit": {"start": None}})
    assert api.get("/api/summary").json()["audit"]["window_total"] == before


def test_start_row_is_remembered_for_the_next_month(api):
    from app import store

    api.put("/api/range", json={"start": "2026-09-14", "end": "2026-10-15"})
    _release(api)
    # Clear the cursor AFTER releasing: PUT /start-rows records where the
    # month ended, so releasing writes one.
    for source in store.ANCHOR_SOURCES:
        store.set_anchor_cursor(source, None)
    first = _credit(api)
    assert first["start"]["status"] == "unknown", "nothing remembered yet"
    api.put("/api/start-rows",
            json={"credit": {"start": first["rows"][first["start"]["index"] + 1]["id"]}})

    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    second = _credit(api)
    assert second["start"]["chosen"] is None, "moving the window releases last month's anchor"
    assert second["start"]["status"] == "proposed"
    ids = {r["id"] for r in second["rows"]}
    assert second["start"]["proposed"] in ids, "a proposal must be reachable in the list"
    assert second["rows"][second["start"]["index"]]["id"] == second["start"]["proposed"]


def test_start_row_says_so_when_the_remembered_row_is_gone(api):
    from app import store

    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    _release(api)
    store.set_anchor_cursor("credit", "0000000000000000")
    credit = _credit(api)
    assert credit["start"]["status"] == "stale"
    assert credit["start"]["proposed"] is None
    assert credit["rows"], "it must still offer the file to choose from"
    store.set_anchor_cursor("credit", None)


def test_start_row_rejects_a_transaction_from_another_file(api):
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    bank = next(
        s for s in api.get("/api/start-rows").json()["sources"] if s["source"] == "bank"
    )
    bad = api.put("/api/start-rows", json={"credit": {"start": bank["rows"][0]["id"]}})
    assert bad.status_code == 404


def test_the_end_row_can_extend_the_month_past_the_last_date(api):
    """An end anchor must be able to grow the month, not only shrink it.

    A transaction on the 16th can be the last of a month whose dates stop on
    the 15th. Filtering by date before applying the anchor would throw that
    row away before the anchor ever ran, so both edges are applied the same
    way: a bound is the anchor when one is pinned, the date when it is not.
    """
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-13"})
    _release(api)
    before = api.get("/api/summary").json()["audit"]["window_total"]

    credit = _credit(api)
    beyond = [r for r in credit["rows"] if not r["in_window"] and r["date"] > "2026-11-13"]
    assert beyond, "the file should hold something past the window's last date"

    api.put("/api/start-rows", json={"credit": {"end": beyond[0]["id"]}})
    after = api.get("/api/summary").json()["audit"]
    assert after["window_total"]["count"] > before["count"], "the month should have grown"
    assert after["balanced"], after["delta"]

    api.put("/api/start-rows", json={"credit": {"end": None}})
    assert api.get("/api/summary").json()["audit"]["window_total"] == before


def test_the_end_row_can_also_shorten_the_month(api):
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    _release(api)
    before = api.get("/api/summary").json()["audit"]["window_total"]

    credit = _credit(api)
    earlier = credit["rows"][credit["end"]["index"] - 4]
    api.put("/api/start-rows", json={"credit": {"end": earlier["id"]}})
    after = api.get("/api/summary").json()["audit"]
    assert after["window_total"]["count"] == before["count"] - 4, (
        after["window_total"]["count"], before["count"])
    assert after["balanced"], after["delta"]
    api.put("/api/start-rows", json={"credit": {"end": None}})


def test_a_month_cannot_end_before_it_begins(api):
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    _release(api)
    credit = _credit(api)
    i = credit["start"]["index"]
    bad = api.put(
        "/api/start-rows",
        json={"credit": {"start": credit["rows"][i + 3]["id"],
                         "end": credit["rows"][i]["id"]}},
    )
    assert bad.status_code == 422, bad.text[:200]
    _release(api)


def test_the_end_opening_is_the_status_quo(api):
    """Last month's end says nothing about this month's, so the picker opens
    on the row the dates already end on: confirming changes nothing."""
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    _release(api)
    before = api.get("/api/summary").json()["audit"]["window_total"]

    credit = _credit(api)
    api.put("/api/start-rows", json={"credit": {"end": credit["end"]["selected"]}})
    assert api.get("/api/summary").json()["audit"]["window_total"] == before
    _release(api)


# --- did every row get looked at --------------------------------------------

def test_who_decided_counts_match_the_lists_they_link_to(api):
    """A count the user can tap must equal the length of what opens.

    The summary's counts and the `app`/`human` filters are scoped by the same
    helper for exactly this reason; two near-identical rules would drift.
    """
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    decided = api.get("/api/summary").json()["audit"]["decided"]
    for key in ("app", "human"):
        listed = api.get("/api/transactions", params={"filter": key, "limit": 500}).json()
        assert listed["total"] == decided[key], (key, listed["total"], decided[key])
    everything = api.get("/api/transactions", params={"filter": "categorized", "limit": 500}).json()
    assert everything["total"] == decided["total"]
    assert decided["app"] + decided["human"] + decided["undecided"] == decided["total"]


def test_an_excluded_card_bill_is_not_called_undecided(api):
    """The app excluded it; that is a decision, not an open question.

    Counting those as undecided put a permanent "still unsorted" on a month
    that was finished, which is the fastest way to teach someone to ignore the
    number.
    """
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    audit = api.get("/api/summary").json()["audit"]
    excluded = next(o for o in audit["outcome"] if o["key"] == "excluded")
    if not excluded["count"]:
        pytest.skip("no excluded card bill in this window")
    assert audit["decided"]["undecided"] == 0, audit["decided"]


def test_structural_drops_do_not_hold_back_the_verdict(api):
    """A statement always drops its own footer, spacer and disclaimer.

    Those carry no date and are structure, not loss. Only a row that looked
    like a transaction and could not be read may keep the verdict from green.
    """
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    audit = api.get("/api/summary").json()["audit"]
    assert any(f["dropped_structural"] for f in audit["files"]), "sample should drop its footer"
    assert all(f["dropped_unreadable"] == 0 for f in audit["files"])
    assert audit["files_clean"] is True, audit["files"]


def test_previewing_a_window_stores_nothing(api):
    """The dates and the start-row picker share one screen now.

    Nudging a date must not store a range or throw away an anchor: nothing is
    committed until the button at the bottom.
    """
    from app import store

    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    before = (store.get_setting("range_start"), store.get_setting("range_end"))
    body = api.get("/api/start-rows", params={"start": "2026-09-14", "end": "2026-10-15"}).json()
    assert body["preview"] is True
    assert (store.get_setting("range_start"), store.get_setting("range_end")) == before


# --- the category list ------------------------------------------------------

def test_every_category_with_money_is_in_the_copy_order(api):
    """The Excel copy walks CATEGORY_ORDER and sums only what it finds.

    So a category that holds money but is missing from that list does not
    merely look odd -- its money silently drops out of the pasted column while
    the summary above still shows it. That is the whole bug class; this is the
    invariant that closes it.
    """
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    order = api.post("/api/parse", json={}).json()["category_order"]
    summary = api.get("/api/summary").json()
    with_money = {c["category"] for c in summary["categories"] if c["total"]}
    assert with_money <= set(order), with_money - set(order)

    pasted = sum(
        next((c["total"] for c in summary["categories"] if c["category"] == name), 0)
        for name in order
    )
    classified = next(o for o in summary["audit"]["outcome"] if o["key"] == "categorized")
    assert pasted == pytest.approx(classified["total"], abs=0.02), (pasted, classified["total"])


def test_the_category_list_can_come_from_the_data_folder(tmp_path, monkeypatch):
    """Real category names are personal, so they live beside the data.

    `config.py` ships generic placeholders that match sample-data/ only; the
    household's own names belong in a file that is never committed.
    """
    from app import config

    target = tmp_path / "categories.json"
    monkeypatch.setattr(config, "CATEGORIES_FILE", target)
    assert config._load_categories() == config.DEFAULT_CATEGORY_ORDER

    target.write_text(
        json.dumps({"categories": ["אלף", "בית", "אלף", " גימל "]}, ensure_ascii=False),
        encoding="utf-8",
    )
    # Deduplicated and trimmed, order preserved.
    assert config._load_categories() == ("אלף", "בית", "גימל")

    target.write_text("[]", encoding="utf-8")
    with pytest.raises(RuntimeError):
        config._load_categories()


def test_an_amount_can_be_edited_without_inventing_income(api):
    """A shared purchase that was partly paid back is a smaller expense.

    Recording the reimbursement as cash income would inflate both sides of the
    month; editing the amount keeps one honest figure and leaves income alone.
    """
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    _release(api)
    summary = api.get("/api/summary").json()
    before_expense = summary["expense_total"]
    before_income = summary["income_total"]

    row = api.get("/api/transactions", params={"filter": "categorized", "limit": 1}).json()["items"][0]
    cut = round(row["amount"] - 10, 2)
    assert cut > 0

    r = api.put(f"/api/transactions/{row['id']}/amount", json={"amount": cut})
    assert r.status_code == 200, r.text[:200]
    assert r.json()["transaction"]["amount_overridden"] is True

    after = api.get("/api/summary").json()
    assert after["expense_total"] == pytest.approx(before_expense - 10, abs=0.02)
    assert after["income_total"] == before_income, "income must not move"
    assert after["audit"]["balanced"], after["audit"]["delta"]

    api.put(f"/api/transactions/{row['id']}/amount", json={"amount": None})
    back = api.get("/api/summary").json()
    assert back["expense_total"] == pytest.approx(before_expense, abs=0.02)


def test_an_amount_edit_is_refused_on_a_split_part(api):
    """A part's amount is defined by the split; changing it there would make
    the parts stop summing to the transaction."""
    api.put("/api/range", json={"start": "2026-10-14", "end": "2026-11-15"})
    _release(api)
    rows = api.get("/api/transactions", params={"filter": "categorized", "limit": 500}).json()["items"]
    victim = next((r for r in rows if not r["is_split_part"] and r["amount"] > 20), None)
    assert victim
    api.post("/api/decisions/split", json={"txn_id": victim["id"], "parts": [
        {"amount": 10, "category": "מכולת"},
        {"amount": round(victim["amount"] - 10, 2), "category": "פנאי"}]})

    part = next(
        r for r in api.get("/api/transactions",
                           params={"filter": "categorized", "limit": 500}).json()["items"]
        if r["is_split_part"] and r["split_parent_id"] == victim["id"]
    )
    bad = api.put(f"/api/transactions/{part['id']}/amount", json={"amount": 5})
    assert bad.status_code == 422, bad.text[:200]
    api.delete(f"/api/decisions/split/{victim['id']}")
