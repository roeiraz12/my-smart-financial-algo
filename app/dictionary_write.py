"""Appending mappings to מילון.xlsx without destroying it.

openpyxl round-trips the ListObject table but SILENTLY DROPS the
xl/webextensions/ task-pane part -- it has no object model for Office Web
Add-ins, and unmodelled parts are not copied through. This file has one, so
the default path here is zip-surgery: rewrite two XML parts and copy every
other entry byte-for-byte.
"""
from __future__ import annotations

import os
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from xml.sax.saxutils import escape

from .config import BACKUP_DIR, settings
from .errors import DictionaryLocked, DictionaryWriteFailed
from .textnorm import normalize_text

FRAGILE_PREFIXES = ("xl/webextensions/", "customXml/", "xl/slicers/", "xl/timelines/")


@dataclass
class WriteResult:
    status: Literal["written", "duplicate", "conflict", "failed"]
    strategy: str = ""
    excel_row: int | None = None
    table_ref: str | None = None
    backup_path: str | None = None
    preserved_parts: list[str] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    existing_row: int | None = None
    existing_category: str | None = None

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"status": self.status, "strategy": self.strategy}
        for key in (
            "excel_row",
            "table_ref",
            "backup_path",
            "error",
            "existing_row",
            "existing_category",
        ):
            value = getattr(self, key)
            if value is not None:
                out[key if key != "backup_path" else "backup"] = value
        if self.preserved_parts:
            out["preserved_parts"] = self.preserved_parts
        if self.warnings:
            out["warnings"] = self.warnings
        return out



def _rel(backup: Path) -> str:
    """Report the backup path relative to the project root when possible."""
    from .config import BASE_DIR

    try:
        return str(backup.relative_to(BASE_DIR))
    except ValueError:
        return str(backup)


def has_fragile_parts(path: Path) -> tuple[bool, list[str]]:
    with zipfile.ZipFile(path) as zf:
        names = [n for n in zf.namelist() if n.startswith(FRAGILE_PREFIXES)]
    return bool(names), names


def choose_strategy(path: Path, requested: str | None = None) -> str:
    requested = requested or settings.dict_write_strategy
    if requested in ("openpyxl", "zip"):
        return requested
    fragile, _ = has_fragile_parts(path)
    return "zip" if fragile else "openpyxl"


def assert_not_locked(path: Path) -> None:
    """Refuse before touching anything if Excel has the workbook open.

    On Windows this is the most likely write failure and it is fully
    preventable: Excel drops a ~$name.xlsx lock file next to the original.
    """
    lock = path.parent / f"~${path.name}"
    if lock.exists():
        raise DictionaryLocked(detail={"lock_file": lock.name})


def _unique_backup(directory: Path, stem: str, suffix: str) -> Path:
    """A path nothing is using yet.

    A timestamp is not enough on its own: Windows' clock ticks about every
    15 ms, so two backups taken in quick succession can share a name down to
    the microsecond -- and the second one then overwrites the first, which is
    exactly what a double-tapped month delete did to the only copy of the
    data it was about to erase.
    """
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    target = directory / f"{stem}_{stamp}{suffix}"
    counter = 0
    while target.exists():
        counter += 1
        target = directory / f"{stem}_{stamp}-{counter}{suffix}"
    return target


def _backups_for(path: Path) -> Path:
    """`backups/` beside the file being backed up.

    For the real `data/מילון.xlsx` this is `data/backups/` exactly as before.
    It matters for the throwaway copies the gates write: pinned to the project
    folder, every verification run dropped its scratch backups into the user's
    own backup directory and buried the real ones.
    """
    return path.parent / "backups"


def backup_dictionary(path: Path) -> Path:
    directory = _backups_for(path)
    directory.mkdir(parents=True, exist_ok=True)
    target = _unique_backup(directory, path.stem, path.suffix)
    shutil.copy2(path, target)
    _prune_backups(path.stem, directory)
    return target


def _prune_backups(stem: str, directory: Path | None = None) -> None:
    existing = sorted(
        (directory or BACKUP_DIR).glob(f"{stem}_*.xlsx"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in existing[settings.backup_retain :]:
        try:
            old.unlink()
        except OSError:
            pass


# --- zip surgery -----------------------------------------------------------

_SHEET_PART = re.compile(r"^xl/worksheets/sheet\d+\.xml$")
_TABLE_PART = re.compile(r"^xl/tables/table\d+\.xml$")


def _col_letter(index: int) -> str:
    letters = ""
    while index > 0:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _bump_ref(xml: bytes, new_last_row: int) -> bytes:
    """Extend every ref="A1:Bnn" in a table part, including the autoFilter."""
    text = xml.decode("utf-8")

    def repl(match: re.Match[str]) -> str:
        start, end_col = match.group(1), match.group(2)
        return f'ref="{start}:{end_col}{new_last_row}"'

    return re.sub(r'ref="([A-Z]+\d+):([A-Z]+)\d+"', repl, text).encode("utf-8")


def _insert_row_xml(xml: bytes, row_no: int, values: dict[int, str]) -> bytes:
    """Append a row before </sheetData>, using inline strings.

    Inline strings mean xl/sharedStrings.xml -- and its count/uniqueCount
    attributes, the classic source of "Excel found unreadable content" -- is
    never touched. Excel accepts a mix of inline and shared strings.
    """
    text = xml.decode("utf-8")
    cells = []
    for col_index in sorted(values):
        ref = f"{_col_letter(col_index)}{row_no}"
        value = values[col_index]
        space = ' xml:space="preserve"' if value != value.strip() else ""
        cells.append(f'<c r="{ref}" t="inlineStr"><is><t{space}>{escape(value)}</t></is></c>')
    row_xml = f'<row r="{row_no}" spans="1:{max(values)}">{"".join(cells)}</row>'

    if "</sheetData>" not in text:
        raise DictionaryWriteFailed(detail={"reason": "sheetData element not found"})
    text = text.replace("</sheetData>", row_xml + "</sheetData>", 1)

    # Excel prefers a correct dimension, though a stale one is harmless.
    text = re.sub(
        r'(<dimension ref="[A-Z]+\d+:[A-Z]+)\d+("\s*/>)',
        lambda m: f"{m.group(1)}{row_no}{m.group(2)}",
        text,
        count=1,
    )
    return text.encode("utf-8")


def _zip_append(path: Path, row_no: int, values: dict[int, str]) -> str:
    """Rewrite two parts, copy everything else byte-for-byte."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    table_ref: str = ""
    with zipfile.ZipFile(path) as zin:
        sheet_parts = [n for n in zin.namelist() if _SHEET_PART.match(n)]
        table_parts = [n for n in zin.namelist() if _TABLE_PART.match(n)]
        if not sheet_parts:
            raise DictionaryWriteFailed(detail={"reason": "no worksheet part found"})
        sheet_part = sorted(sheet_parts)[0]

        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == sheet_part:
                    data = _insert_row_xml(data, row_no, values)
                elif item.filename in table_parts:
                    data = _bump_ref(data, row_no)
                    match = re.search(r'ref="([A-Z]+\d+:[A-Z]+\d+)"', data.decode("utf-8"))
                    if match:
                        table_ref = match.group(1)
                # Preserve the original order and compression of every entry.
                zout.writestr(item, data)

    try:
        os.replace(tmp, path)
    except PermissionError as exc:
        tmp.unlink(missing_ok=True)
        raise DictionaryLocked() from exc
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        if getattr(exc, "winerror", None) == 32:
            raise DictionaryLocked() from exc
        raise
    return table_ref


def _openpyxl_append(
    path: Path, category: str, expense: str, cat_col: int, exp_col: int
) -> tuple[int, str]:
    import openpyxl

    wb = openpyxl.load_workbook(path)
    ws = wb.worksheets[0]
    row_no = ws.max_row + 1
    ws.cell(row=row_no, column=cat_col, value=category)
    ws.cell(row=row_no, column=exp_col, value=expense)

    table_ref = ""
    for table in getattr(ws, "tables", {}).values():
        # openpyxl does NOT auto-grow the table; without this the new row
        # renders as loose data outside the filter.
        new_ref = re.sub(r"(:[A-Z]+)\d+$", lambda m: f"{m.group(1)}{row_no}", table.ref)
        table.ref = new_ref
        if getattr(table, "autoFilter", None) is not None:
            table.autoFilter.ref = new_ref
        table_ref = new_ref

    tmp = path.with_suffix(path.suffix + ".tmp")
    wb.save(tmp)
    wb.close()
    try:
        os.replace(tmp, path)
    except PermissionError as exc:
        tmp.unlink(missing_ok=True)
        raise DictionaryLocked() from exc
    return row_no, table_ref


def _verify(path: Path, expected_parts: list[str], row_no: int, category: str, expense: str) -> None:
    """Reopen and prove the write did what it claimed."""
    import openpyxl

    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
    missing = [p for p in expected_parts if p not in names]
    if missing:
        raise DictionaryWriteFailed(detail={"reason": "fragile parts lost", "missing": missing})

    wb = openpyxl.load_workbook(path)
    try:
        ws = wb.worksheets[0]
        values = [str(c.value).strip() if c.value is not None else "" for c in ws[row_no]]
        refs = [t.ref for t in getattr(ws, "tables", {}).values()]
    finally:
        # Leaving this open would hold a handle and break the next write.
        wb.close()
    if category.strip() not in values or expense.strip() not in values:
        raise DictionaryWriteFailed(
            detail={"reason": "appended row did not read back", "row": row_no, "found": values}
        )
    for ref in refs:
        if not ref.endswith(str(row_no)):
            raise DictionaryWriteFailed(
                detail={"reason": "table ref not extended", "ref": ref, "row": row_no}
            )


def append_mapping(
    path: Path,
    category: str,
    expense: str,
    *,
    cat_col: int = 1,
    exp_col: int = 2,
    strategy: str | None = None,
    warnings: list[dict[str, Any]] | None = None,
) -> WriteResult:
    """Append one (category, expense) row. Backed up and verified."""
    category, expense = category.strip(), expense.strip()
    assert_not_locked(path)

    chosen = choose_strategy(path, strategy)
    _, fragile = has_fragile_parts(path)
    backup = backup_dictionary(path)

    try:
        if chosen == "zip":
            # NOT openpyxl's max_row: it believes <dimension>, and a row
            # deleted from the middle used to leave that smaller than the
            # sheet really is -- so the append reused a live row number and
            # landed out of order, where the reader never saw it again.
            row_no = last_row_in_sheet(path) + 1
            table_ref = _zip_append(path, row_no, {cat_col: category, exp_col: expense})
        else:
            row_no, table_ref = _openpyxl_append(path, category, expense, cat_col, exp_col)

        _verify(path, fragile, row_no, category, expense)
    except DictionaryLocked:
        raise
    except Exception as exc:
        # Never leave the user's file half-written.
        shutil.copy2(backup, path)
        raise DictionaryWriteFailed(
            "הכתיבה למילון נכשלה — הקובץ שוחזר מהגיבוי",
            detail={"reason": str(exc), "backup": str(backup)},
        ) from exc

    return WriteResult(
        status="written",
        strategy=chosen,
        excel_row=row_no,
        table_ref=table_ref or None,
        backup_path=_rel(backup),
        preserved_parts=fragile,
        warnings=list(warnings or []),
    )


def update_row(
    path: Path,
    excel_row: int,
    category: str,
    expense: str,
    *,
    cat_col: int = 1,
    exp_col: int = 2,
) -> WriteResult:
    """Repoint an existing mapping. Always via openpyxl + full part check."""
    import openpyxl

    assert_not_locked(path)
    _, fragile = has_fragile_parts(path)
    backup = backup_dictionary(path)

    if fragile:
        # Rewrite the cell values in place through zip surgery to keep the
        # add-in: locate the existing <c> elements and replace them.
        try:
            table_ref = _zip_update(path, excel_row, {cat_col: category, exp_col: expense})
            _verify_update(path, fragile, excel_row, category, expense)
            strategy = "zip"
        except Exception as exc:
            shutil.copy2(backup, path)
            raise DictionaryWriteFailed(detail={"reason": str(exc)}) from exc
    else:
        try:
            wb = openpyxl.load_workbook(path)
            ws = wb.worksheets[0]
            ws.cell(row=excel_row, column=cat_col, value=category)
            ws.cell(row=excel_row, column=exp_col, value=expense)
            table_ref = next((t.ref for t in getattr(ws, "tables", {}).values()), "")
            tmp = path.with_suffix(path.suffix + ".tmp")
            wb.save(tmp)
            wb.close()
            os.replace(tmp, path)
            strategy = "openpyxl"
        except PermissionError as exc:
            raise DictionaryLocked() from exc
        except Exception as exc:
            shutil.copy2(backup, path)
            raise DictionaryWriteFailed(detail={"reason": str(exc)}) from exc

    return WriteResult(
        status="written",
        strategy=strategy,
        excel_row=excel_row,
        table_ref=table_ref or None,
        backup_path=_rel(backup),
        preserved_parts=fragile,
    )


def _zip_update(path: Path, row_no: int, values: dict[int, str]) -> str:
    tmp = path.with_suffix(path.suffix + ".tmp")
    table_ref = ""
    with zipfile.ZipFile(path) as zin:
        sheet_part = sorted(n for n in zin.namelist() if _SHEET_PART.match(n))[0]
        table_parts = [n for n in zin.namelist() if _TABLE_PART.match(n)]
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == sheet_part:
                    data = _replace_row_xml(data, row_no, values)
                elif item.filename in table_parts:
                    match = re.search(r'ref="([A-Z]+\d+:[A-Z]+\d+)"', data.decode("utf-8"))
                    if match:
                        table_ref = match.group(1)
                zout.writestr(item, data)
    os.replace(tmp, path)
    return table_ref


def _replace_row_xml(xml: bytes, row_no: int, values: dict[int, str]) -> bytes:
    text = xml.decode("utf-8")
    pattern = re.compile(rf'<row r="{row_no}"[^>]*>.*?</row>', re.DOTALL)
    cells = []
    for col_index in sorted(values):
        ref = f"{_col_letter(col_index)}{row_no}"
        cells.append(
            f'<c r="{ref}" t="inlineStr"><is><t>{escape(values[col_index])}</t></is></c>'
        )
    row_xml = f'<row r="{row_no}" spans="1:{max(values)}">{"".join(cells)}</row>'
    if not pattern.search(text):
        raise DictionaryWriteFailed(detail={"reason": f"row {row_no} not found in sheet"})
    return pattern.sub(row_xml, text, count=1).encode("utf-8")


def _verify_update(path: Path, expected_parts: list[str], row_no: int, category: str, expense: str) -> None:
    import openpyxl

    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
    missing = [p for p in expected_parts if p not in names]
    if missing:
        raise DictionaryWriteFailed(detail={"reason": "fragile parts lost", "missing": missing})
    wb = openpyxl.load_workbook(path)
    try:
        values = [
            str(c.value).strip() if c.value is not None else ""
            for c in wb.worksheets[0][row_no]
        ]
    finally:
        wb.close()
    if category.strip() not in values or expense.strip() not in values:
        raise DictionaryWriteFailed(detail={"reason": "row did not read back", "found": values})


# One <row> element and everything in it. Used to delete a row and pull every
# row below it up by one, which is the whole of the C1 fix: the old code only
# ever shrank the refs, which is correct for the LAST row and silently wrong
# for any other.
_ROW_BLOCK = re.compile(r'<row[^>]*?\sr="(\d+)"[^>]*?(?:/>|>.*?</row>)', re.DOTALL)


def _renumber_block(block: str, new_row: int) -> str:
    """Rewrite a <row>'s own number and the row part of every cell ref in it."""
    block = re.sub(r'(<row[^>]*?\sr=")\d+(")', lambda m: f"{m.group(1)}{new_row}{m.group(2)}",
                   block, count=1)
    return re.sub(r'(<c[^>]*?\sr="[A-Z]+)\d+(")',
                  lambda m: f"{m.group(1)}{new_row}{m.group(2)}", block)


def drop_row_xml(text: str, deleted: int) -> tuple[str, int]:
    """Remove row `deleted` and close the gap. Returns the new last row.

    Leaving a hole is not cosmetic: `append_mapping` asks openpyxl for
    `max_row`, openpyxl trusts <dimension>, and a stale dimension makes the
    next append reuse a row number that already sits further up the file. The
    resulting out-of-order sheetData reads back short, so a mapping the app
    said it saved is simply not there.
    """
    pieces: list[str] = []
    cursor = 0
    last_row = 0
    for match in _ROW_BLOCK.finditer(text):
        number = int(match.group(1))
        pieces.append(text[cursor : match.start()])
        if number != deleted:
            moved = number - 1 if number > deleted else number
            pieces.append(_renumber_block(match.group(0), moved) if moved != number else match.group(0))
            last_row = max(last_row, moved)
        cursor = match.end()
    pieces.append(text[cursor:])
    return "".join(pieces), last_row


def _set_dimension(text: str, last_row: int) -> str:
    return re.sub(
        r'(<dimension ref="[A-Z]+\d+:[A-Z]+)\d+("\s*/>)',
        lambda m: f"{m.group(1)}{last_row}{m.group(2)}",
        text,
        count=1,
    )


def last_row_in_sheet(path: Path) -> int:
    """The largest <row r> actually present, read from the XML.

    Deliberately not openpyxl's max_row, which believes <dimension>.
    """
    with zipfile.ZipFile(path) as zin:
        sheet_part = sorted(n for n in zin.namelist() if _SHEET_PART.match(n))[0]
        text = zin.read(sheet_part).decode("utf-8")
    numbers = [int(n) for n in re.findall(r'<row[^>]*?\sr="(\d+)"', text)]
    return max(numbers) if numbers else 1


def remove_row(path: Path, excel_row: int) -> WriteResult:
    """Delete one mapping row and close the gap behind it.

    Needed because "remember for next time" must be reversible -- otherwise a
    mis-tap in the queue permanently poisons every future month -- and because
    the dictionary editor can delete any row, not just the newest one.
    """
    assert_not_locked(path)
    _, fragile = has_fragile_parts(path)
    backup = backup_dictionary(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with zipfile.ZipFile(path) as zin:
            sheet_part = sorted(n for n in zin.namelist() if _SHEET_PART.match(n))[0]
            table_parts = [n for n in zin.namelist() if _TABLE_PART.match(n)]
            # The table refs follow the sheet's new extent, so work it out
            # before rewriting anything.
            _, last_row = drop_row_xml(zin.read(sheet_part).decode("utf-8"), excel_row)
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    data = zin.read(item.filename)
                    if item.filename == sheet_part:
                        text, last_row = drop_row_xml(data.decode("utf-8"), excel_row)
                        data = _set_dimension(text, last_row).encode("utf-8")
                    elif item.filename in table_parts:
                        data = _bump_ref(data, last_row)
                    zout.writestr(item, data)
        os.replace(tmp, path)
    except PermissionError as exc:
        tmp.unlink(missing_ok=True)
        raise DictionaryLocked() from exc
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        shutil.copy2(backup, path)
        raise DictionaryWriteFailed(detail={"reason": str(exc)}) from exc

    return WriteResult(
        status="written",
        strategy="zip",
        excel_row=excel_row,
        backup_path=_rel(backup),
        preserved_parts=fragile,
    )


def near_duplicates(expense_norm: str, existing: dict[str, Any], threshold: float = 90.0):
    """Flag keys that differ only cosmetically -- this is exactly how
    'סופר השכונה - הגפן' and 'סופר השכונה הגפן' both end up in the file."""
    from rapidfuzz import fuzz

    out = []
    for key_norm, entry in existing.items():
        if key_norm == expense_norm:
            continue
        score = fuzz.token_set_ratio(expense_norm, key_norm)
        if score >= threshold:
            out.append(
                {
                    "code": "near_duplicate_key",
                    "existing": entry.key_raw,
                    "existing_row": entry.excel_row,
                    "score": round(float(score), 1),
                    "message": f"קיים כבר מפתח דומה: '{entry.key_raw}'",
                }
            )
    return out


def normalized_key(value: str) -> str:
    return normalize_text(value)
