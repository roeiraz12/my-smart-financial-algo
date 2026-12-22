"""Reading the three exports (was scripts/gate_read.py)."""
from __future__ import annotations

import shutil

import pytest

from app.discovery import detect_kind, find_candidates, resolve_input
from app.errors import EncodingFailed
from app.normalize import build_canonical
from app.readers import read_bank, read_credit_xlsx, read_dictionary_xlsx


def test_discovery_finds_each_kind(sample):
    for kind, key in (("bank", "bank_csv"), ("credit", "credit"), ("dictionary", "dictionary")):
        chosen, warnings = resolve_input(kind)
        assert chosen.path.resolve() == sample[key].resolve()
        assert warnings == []


def test_detect_kind_by_filename():
    assert detect_kind("עובר ושב_01012027_0900.csv") == "bank"
    assert detect_kind("פירוט עסקאות וזיכויים (3).xlsx") == "credit"
    assert detect_kind("מילון.xlsx") == "dictionary"
    assert detect_kind("holiday-photos.xlsx") is None


def test_excel_lock_file_is_ignored(sample):
    lock = sample["dictionary"].parent / ("~$" + sample["dictionary"].name)
    lock.write_bytes(b"x")
    try:
        assert all(not c.name.startswith("~$") for c in find_candidates("dictionary"))
    finally:
        lock.unlink()


def test_bank_csv_with_trailing_comma(sample):
    r = read_bank(sample["bank_csv"])
    assert r.info["format"] == "csv"
    assert r.info["encoding"] == "utf-8-sig"
    assert r.info["rows_in"] == r.info["rows_out"] > 30
    # The shape that silently shifts every column must be reported...
    assert any(w["code"] == "trailing_delimiter" for w in r.warnings)
    # ...and must NOT shift the amounts into the always-positive balance.
    assert (r.df["amount_signed"] < 0).sum() > (r.df["amount_signed"] > 0).sum()
    assert r.info["date_range"] == ["2026-08-15", "2026-11-10"]


def test_bank_xlsx_matches_csv(sample):
    csv_df = build_canonical(read_bank(sample["bank_csv"]).df, None)
    x = read_bank(sample["bank_xlsx"])
    assert x.info["format"] == "xlsx"
    xlsx_df = build_canonical(x.df, None)
    # Same transactions, same content-hash ids, whichever format the bank used.
    assert list(csv_df["id"]) == list(xlsx_df["id"])
    assert list(csv_df["amount_signed"]) == pytest.approx(list(xlsx_df["amount_signed"]))


def test_bank_csv_four_digit_year_and_cp1255(sample, tmp_path):
    """Older exports: 4-digit years, no trailing comma, legacy encoding."""
    text = sample["bank_csv"].read_bytes().decode("utf-8-sig")
    lines = text.splitlines()
    out = [lines[0]]
    for line in lines[1:]:
        cells = line.rstrip(",").split('","')
        cells = [c.strip('"') for c in cells]
        for i in (0, 1):
            d, m, y = cells[i].split("/")
            cells[i] = f"{d}/{m}/20{y}"
        out.append(",".join(f'"{c}"' for c in cells))
    legacy = tmp_path / "עובר ושב_legacy.csv"
    legacy.write_bytes("\r\n".join(out).encode("cp1255"))

    old = read_bank(legacy)
    new = read_bank(sample["bank_csv"])
    assert old.info["encoding"] == "cp1255"
    assert not any(w["code"] == "trailing_delimiter" for w in old.warnings)
    assert list(old.df["date"]) == list(new.df["date"])
    assert list(old.df["amount_signed"]) == pytest.approx(list(new.df["amount_signed"]))


def test_undecodable_csv_is_refused(tmp_path):
    bad = tmp_path / "עובר ושב_bad.csv"
    bad.write_bytes(b"\x00\x01garbage,without,any,hebrew,header\n1,2,3,4,5\n")
    with pytest.raises(EncodingFailed):
        read_bank(bad)


def test_credit_footer_checksum(sample):
    r = read_credit_xlsx(sample["credit"])
    assert r.info["header_row"] == 1
    # Spacer, footer total and disclaimer rows are dropped, nothing else.
    assert r.info["dropped"] == {"null_date": 3, "bad_amount": 0}
    assert r.info["checksum"]["ok"] is True
    assert set(r.info["cards"]) == {"אלפא 4821", "בטא 3307"}


def _with_footer_total(src, dst, delta):
    import openpyxl

    shutil.copy2(src, dst)
    wb = openpyxl.load_workbook(dst)
    ws = wb.worksheets[0]
    row = next(r for r in range(1, ws.max_row + 1) if str(ws.cell(r, 2).value or "").startswith('סה"כ'))
    ws.cell(row, 3).value = round(ws.cell(row, 3).value - delta, 2)
    wb.save(dst)


def test_credit_footer_that_omits_reserved_rows(sample, tmp_path):
    """Issuers leave reserved charges (`עסקה בקליטה`) out of their own total.

    A gap that is exactly those rows means nothing is missing, so the checksum
    reads as OK with the reason attached rather than as a failure.
    """
    copy = tmp_path / "פירוט עסקאות וזיכויים.xlsx"
    _with_footer_total(sample["credit"], copy, 300.0 + 76.4)
    r = read_credit_xlsx(copy)
    ck = r.info["checksum"]
    assert ck["ok"] is True and ck["explained_by"] == "pending", ck
    assert ck["gap"] == pytest.approx(300.0 + 76.4)
    assert ck["explained_rows"] == 2
    assert any(w["code"] == "checksum_pending" for w in r.warnings)


def test_credit_footer_mismatch_is_reported(sample, tmp_path):
    copy = tmp_path / "פירוט עסקאות וזיכויים.xlsx"
    _with_footer_total(sample["credit"], copy, 1000.0)
    r = read_credit_xlsx(copy)
    assert r.info["checksum"]["ok"] is False
    assert "explained_by" not in r.info["checksum"]
    assert any(w["code"] == "checksum_mismatch" for w in r.warnings)


def test_dictionary_reader(sample):
    r = read_dictionary_xlsx(sample["dictionary"])
    assert r.info["categories"] == 14
    assert r.info["rows"] == len(r.df) > 30
    assert list(r.df["excel_row"])[:2] == [2, 3]


def test_header_drift_is_tolerated(sample, tmp_path):
    """A renamed sheet and a header pushed down a row still read."""
    import openpyxl

    copy = tmp_path / "פירוט עסקאות וזיכויים.xlsx"
    shutil.copy2(sample["credit"], copy)
    wb = openpyxl.load_workbook(copy)
    ws = wb.worksheets[0]
    ws.title = "גיליון חדש"
    ws.insert_rows(1)
    wb.save(copy)
    r = read_credit_xlsx(copy)
    assert r.info["header_row"] == 2
    assert any(w["code"] == "header_row_shifted" for w in r.warnings)
    assert r.info["rows_out"] == read_credit_xlsx(sample["credit"]).info["rows_out"]


def test_an_installment_row_does_not_break_the_checksum(sample, tmp_path):
    """The gap is tested against RESERVED rows, not against "no billing date".

    An installment purchase also carries no billing date. On the real
    statement two of them at ~2,076 each dragged the comparison from 102.30 to
    4,254.80, so a perfectly healthy file reported a mismatch every month --
    and a warning that cries wolf every month is one nobody reads.
    """
    import openpyxl

    copy = tmp_path / "פירוט עסקאות וזיכויים.xlsx"
    # The footer omits only the two reserved rows, as a real issuer's does.
    _with_footer_total(sample["credit"], copy, 300.0 + 76.4)

    wb = openpyxl.load_workbook(copy)
    ws = wb.worksheets[0]
    headers = [c.value for c in ws[2]]
    billing_col = next(i for i, h in enumerate(headers, 1) if h and str(h).startswith("מועד"))
    notes_col = next(i for i, h in enumerate(headers, 1) if h and "הערות" in str(h))
    # An installment row: no billing date either, but the footer DOES count it.
    victim = next(
        r for r in range(3, ws.max_row + 1)
        if ws.cell(r, billing_col).value and not ws.cell(r, notes_col).value
    )
    ws.cell(victim, billing_col).value = None
    ws.cell(victim, notes_col).value = "עסקה ב-3 תשלומים"
    wb.save(copy)

    ck = read_credit_xlsx(copy).info["checksum"]
    assert ck["explained_by"] == "pending", ck
    assert ck["ok"] is True, ck
    assert ck["explained_rows"] == 2, "only the reserved rows explain the gap"
