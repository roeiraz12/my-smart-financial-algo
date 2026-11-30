"""The HTTP API end to end (was scripts/gate_api.py and scripts/gate_decisions.py)."""
from __future__ import annotations

import zipfile

import openpyxl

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
