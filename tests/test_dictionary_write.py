"""Zip-surgery write-back to the dictionary (was scripts/gate_dictwrite.py).

Always against a throwaway copy of the sample dictionary.
"""
from __future__ import annotations

import re
import shutil
import zipfile

import openpyxl
import pytest

from app.dictionary_write import append_mapping, choose_strategy, remove_row
from app.errors import DictionaryLocked
from app.readers import read_dictionary_xlsx

FRAGILE = ("xl/webextensions/", "customXml/")


def snapshot(path):
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
    wb = openpyxl.load_workbook(path)
    ws = wb.worksheets[0]
    tables = {n: ws.tables[n].ref for n in ws.tables}
    autofilter = {
        n: (ws.tables[n].autoFilter.ref if ws.tables[n].autoFilter is not None else None) for n in ws.tables
    }
    pairs = [(r[0].value, r[1].value) for r in ws.iter_rows(min_row=1, max_col=2)]
    max_row = ws.max_row
    wb.close()
    return names, tables, autofilter, max_row, pairs


def fragile(names):
    return sorted(n for n in names if n.startswith(FRAGILE))


def row_numbers(path):
    with zipfile.ZipFile(path) as z:
        sheet = sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml", n))[0]
        text = z.read(sheet).decode("utf-8")
    return [int(n) for n in re.findall(r'<row[^>]*?\sr="(\d+)"', text)]


def app_pairs(path):
    df = read_dictionary_xlsx(path).df
    return list(zip(df["category"], df["expense"]))


@pytest.fixture()
def dict_copy(sample, tmp_path):
    target = tmp_path / "מילון.xlsx"
    shutil.copy2(sample["dictionary"], target)
    return target


def test_sample_dictionary_has_addin_and_table(dict_copy):
    names, tables, _, max_row, _ = snapshot(dict_copy)
    assert len(fragile(names)) == 3
    assert tables == {"טבלה1": f"A1:B{max_row}"}
    # The add-in is what a plain openpyxl save would silently delete.
    assert choose_strategy(dict_copy) == "zip"


def test_append_then_undo(dict_copy):
    n0, t0, a0, max0, rows0 = snapshot(dict_copy)
    res = append_mapping(dict_copy, "מכולת", "סופר השכונה סניף חדש")
    assert res.to_json()["status"] == "written"

    n1, t1, a1, max1, rows1 = snapshot(dict_copy)
    assert n0 <= n1, "every original zip part survives"
    assert fragile(n1) == fragile(n0)
    assert max1 == max0 + 1
    assert all(r.endswith(str(max1)) for r in t1.values())
    assert all(r is None or r.endswith(str(max1)) for r in a1.values())
    assert rows1[-1] == ("מכולת", "סופר השכונה סניף חדש")
    assert rows1[:-1] == rows0
    assert ("מכולת", "סופר השכונה סניף חדש") in app_pairs(dict_copy)

    remove_row(dict_copy, max1)
    n2, t2, _, max2, rows2 = snapshot(dict_copy)
    assert max2 == max0
    assert all(r.endswith(str(max0)) for r in t2.values())
    assert rows2 == rows0
    assert fragile(n2) == fragile(n0)


def test_middle_row_delete_then_append(dict_copy):
    """Deleting from the middle must renumber, or the next append is lost."""
    n0, _, _, max0, rows0 = snapshot(dict_copy)
    mid = max0 // 2
    removed = rows0[mid - 1]
    remove_row(dict_copy, mid)

    _, t3, _, max3, rows3 = snapshot(dict_copy)
    assert max3 == max0 - 1
    assert row_numbers(dict_copy) == list(range(1, max3 + 1))
    assert all(r.endswith(str(max3)) for r in t3.values())
    assert removed not in rows3
    assert [r for r in rows0 if r != removed] == rows3

    again = append_mapping(dict_copy, "פנאי", "מפתח אחרי מחיקה")
    n4, _, _, max4, _ = snapshot(dict_copy)
    assert again.excel_row == max3 + 1 == max4
    assert row_numbers(dict_copy) == list(range(1, max4 + 1))
    assert ("פנאי", "מפתח אחרי מחיקה") in app_pairs(dict_copy)
    assert fragile(n4) == fragile(n0)


def test_backup_lands_beside_the_file(dict_copy):
    res = append_mapping(dict_copy, "פנאי", "מפתח לגיבוי")
    backups = list((dict_copy.parent / "backups").glob("מילון_*.xlsx"))
    assert len(backups) == 1
    assert res.backup_path


def test_locked_workbook_is_refused(dict_copy):
    lock = dict_copy.parent / ("~$" + dict_copy.name)
    lock.write_bytes(b"")
    before = dict_copy.read_bytes()
    with pytest.raises(DictionaryLocked):
        append_mapping(dict_copy, "פנאי", "לא ייכתב")
    assert dict_copy.read_bytes() == before
