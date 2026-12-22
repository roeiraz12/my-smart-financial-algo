"""Reading the three files into raw DataFrames.

Each reader returns (df, colmap, diagnostics). Diagnostics are echoed to the
phone so header drift is visible instead of being inferred from wrong numbers.
"""
from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .config import BANK_HEADER_TOKENS, ENCODING_CHAIN, PENDING_NOTE_PATTERNS, settings
from .discovery import (
    BANK_COLS,
    CREDIT_COLS,
    DICT_COLS,
    find_csv_header_line,
    find_xlsx_header_row,
    resolve_map,
)
from .errors import (
    AmountUnparseable,
    CorruptUpload,
    DateUnparseable,
    EncodingFailed,
    NoDataRows,
)
from .textnorm import normalize_text, parse_signed_amount, strip_stray_quotes, ws_norm


@dataclass
class ReadResult:
    df: pd.DataFrame
    colmap: dict[str, Any]
    info: dict[str, Any] = field(default_factory=dict)
    warnings: list[dict[str, Any]] = field(default_factory=list)


def decode_with_fallbacks(raw: bytes, *, filename: str) -> tuple[str, str]:
    """Decode a CSV, verifying the result actually looks like the file.

    A cp1255 file decodes "successfully" as iso-8859-8 into pure mojibake, so
    decoding without error is not evidence of correctness -- each candidate
    must also produce a recognisable header token.
    """
    tried: list[str] = []
    first_clean: tuple[str, str] | None = None

    for encoding in ENCODING_CHAIN:
        try:
            text = raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            tried.append(f"{encoding}: failed")
            continue
        tried.append(f"{encoding}: decoded")
        if first_clean is None:
            first_clean = (text, encoding)
        head = text[:4000].splitlines()
        window = "\n".join(head[:15])
        if any(token in window for token in BANK_HEADER_TOKENS):
            return text, encoding

    raise EncodingFailed(
        f"לא הצלחתי לקרוא את הקובץ '{filename}' — הקידוד לא מזוהה",
        file=filename,
        detail={
            "tried": tried,
            "head_hex": raw[:40].hex(" "),
            "note": "none of the candidate encodings produced a recognisable header",
        },
    )


def _check_drop_rate(
    dropped: int, total: int, *, filename: str, what: str, samples: list[str], exc
) -> list[dict[str, Any]]:
    """Two-tier policy: a few dropped rows is a warning, most of them is fatal.

    Silently dropping the bulk of a file and then showing a confident total is
    the worst available outcome.
    """
    if dropped == 0 or total == 0:
        return []
    rate = dropped / total
    if rate > settings.drop_tolerance:
        raise exc(
            f"{rate:.0%} מהשורות בקובץ לא נקראו ({what})",
            file=filename,
            detail={"dropped": dropped, "total": total, "samples": samples[:3]},
        )
    return [
        {
            "code": "rows_dropped",
            "what": what,
            "dropped": dropped,
            "total": total,
            "samples": samples[:3],
            "message": f"הושמטו {dropped} שורות ללא {what}",
        }
    ]


# --- bank ------------------------------------------------------------------

def read_bank(path: Path, *, overrides: dict[str, str] | None = None) -> ReadResult:
    """Read the bank statement in whichever format it was exported.

    The same account exports as CSV one month and XLSX the next, so the format
    is chosen by extension rather than assumed. The two differ in more than
    packaging: the XLSX carries real dates and real numbers, while the CSV
    carries DD/MM/YYYY strings and amounts with thousands separators.
    """
    if path.suffix.lower() == ".xlsx":
        return read_bank_xlsx(path, overrides=overrides)
    return read_bank_csv(path, overrides=overrides)


def read_bank_xlsx(
    path: Path, *, overrides: dict[str, str] | None = None
) -> ReadResult:
    try:
        probe = pd.read_excel(path, sheet_name=0, header=None, nrows=10, engine="openpyxl")
        with pd.ExcelFile(path, engine="openpyxl") as xls:
            sheet_names = list(xls.sheet_names)
    except zipfile.BadZipFile as exc:
        raise CorruptUpload(
            f"הקובץ '{path.name}' אינו קובץ Excel תקין", file=path.name
        ) from exc

    header_row = _find_bank_header_row(probe.values.tolist())
    warnings: list[dict[str, Any]] = []
    if header_row != 0:
        warnings.append(
            {
                "code": "header_row_shifted",
                "found": header_row,
                "expected": 0,
                "message": f"כותרת הקובץ נמצאה בשורה {header_row + 1} ולא בשורה הראשונה",
            }
        )

    df = pd.read_excel(path, sheet_name=0, header=header_row, engine="openpyxl")
    if df.empty:
        raise NoDataRows("קובץ עובר ושב נקרא אבל לא נמצאו תנועות", file=path.name)

    result = _finish_bank(
        df,
        path=path,
        warnings=warnings,
        overrides=overrides,
        # Already real datetimes and real numbers in an xlsx -- string parsing
        # would only corrupt them.
        date_parser=_coerce_date_col,
    )
    result.info["encoding"] = None
    result.info["format"] = "xlsx"
    result.info["sheet"] = sheet_names[0] if sheet_names else None
    result.info["header_line"] = header_row
    return result


_BANK_HEADER_TOKENS = ("תאריך", "תיאור", "יתרה", "זכות")


def _find_bank_header_row(rows: list[list[Any]], default: int = 0) -> int:
    """First row that looks like the bank's header; falls back to row 0."""
    for idx, row in enumerate(rows):
        cells = [ws_norm(c) for c in row if c is not None and ws_norm(c)]
        if len(cells) >= 4 and any(
            any(tok in cell for tok in _BANK_HEADER_TOKENS) for cell in cells
        ):
            return idx
    return default


def read_bank_csv(
    path: Path, *, overrides: dict[str, str] | None = None
) -> ReadResult:
    raw = path.read_bytes()
    text, encoding = decode_with_fallbacks(raw, filename=path.name)
    lines = text.splitlines()
    header_line = find_csv_header_line(lines)

    warnings: list[dict[str, Any]] = []
    if header_line != 0:
        warnings.append(
            {
                "code": "header_row_shifted",
                "found": header_line,
                "expected": 0,
                "message": f"כותרת הקובץ נמצאה בשורה {header_line + 1} ולא בשורה הראשונה",
            }
        )

    # Rows wider than the header mean a trailing delimiter. Worth saying out
    # loud, because the symptom is silent: every field shifts by one and the
    # amount column starts reading the running balance.
    # Counted with the csv module, not by counting commas: descriptions here
    # contain commas inside quotes, and a naive count reports a width that is
    # simply wrong.
    import csv as _csv

    sample = list(_csv.reader(lines[header_line : header_line + 21]))
    header_fields = len(sample[0]) if sample else 0
    body = [row for row in sample[1:] if any(cell.strip() for cell in row)]
    if body and header_fields:
        widest = max(len(row) for row in body)
        if widest > header_fields:
            warnings.append(
                {
                    "code": "trailing_delimiter",
                    "message": (
                        f"לשורות בקובץ יש {widest} שדות מול {header_fields} בכותרת "
                        "(פסיק עודף בסוף השורה) — העמודות יושרו בהתאם"
                    ),
                }
            )

    # dtype=str is mandatory: it keeps 'אסמכתה' = '4410/12345' a string, stops
    # pandas guessing at '3,250', and preserves leading zeros everywhere.
    #
    # index_col=False is equally load-bearing: this export ends every row with
    # a comma, and without it pandas quietly promotes the first column to the
    # index and shifts every remaining field one place left -- so the amount
    # column reads the balance, which is always positive, and the entire month
    # turns into income.
    df = pd.read_csv(
        io.StringIO(text),
        skiprows=header_line,
        dtype=str,
        keep_default_na=False,
        na_filter=False,
        sep=",",
        index_col=False,
    )
    if df.empty:
        raise NoDataRows("קובץ עובר ושב נקרא אבל לא נמצאו תנועות", file=path.name)

    result = _finish_bank(df, path=path, warnings=warnings, overrides=overrides)
    result.info["encoding"] = encoding
    result.info["format"] = "csv"
    result.info["header_line"] = header_line
    return result


# Day-first throughout -- proven by values like 31/08 -- but the year width
# and the separator both drift between exports, so each candidate is tried
# explicitly rather than letting pandas guess (which can silently swap day and
# month on an ambiguous file).
BANK_DATE_FORMATS: tuple[str, ...] = (
    "%d/%m/%Y",
    "%d/%m/%y",
    "%d.%m.%Y",
    "%d.%m.%y",
    "%d-%m-%Y",
    "%d-%m-%y",
    "%Y-%m-%d",
)


def _parse_bank_date_strings(series: pd.Series) -> pd.Series:
    """Parse the date column, whichever of the known shapes it arrived in.

    The bank changed `14/10/2026` to `14/10/26` between two months, which a
    single hard-coded format rejects outright -- every row fails and the whole
    file is refused. Each candidate is scored by how many rows it parses and
    the best one wins.
    """
    best: pd.Series | None = None
    best_hits = -1
    for fmt in BANK_DATE_FORMATS:
        parsed = pd.to_datetime(series, format=fmt, errors="coerce")
        hits = int(parsed.notna().sum())
        if hits > best_hits:
            best, best_hits = parsed, hits
        if hits == len(series):
            break
    return best if best is not None else pd.to_datetime(series, errors="coerce")


def _finish_bank(
    df: pd.DataFrame,
    *,
    path: Path,
    warnings: list[dict[str, Any]],
    overrides: dict[str, str] | None,
    date_parser=_parse_bank_date_strings,
) -> ReadResult:
    """Everything after the raw read, shared by the CSV and XLSX paths.

    Keeping one copy of the cleaning means a fix to sign handling, the
    stray-quote strip or the drop-rate policy can never apply to one export
    format and not the other.
    """
    colmap = resolve_map(
        df.columns,
        BANK_COLS,
        optional=frozenset({"value_date", "balance", "ref", "fee_col", "channel"}),
        file=path.name,
        warnings=warnings,
        overrides=overrides,
    )
    rows_in = len(df)

    out = pd.DataFrame(index=df.index)
    out["file_row"] = range(len(df))
    out["description"] = df[colmap["description"]].map(strip_stray_quotes)
    out["amount_signed"] = df[colmap["amount"]].map(parse_signed_amount)
    out["date"] = date_parser(df[colmap["date"]])

    if "value_date" in colmap:
        out["value_date"] = date_parser(df[colmap["value_date"]])
    else:
        out["value_date"] = pd.NaT

    for logical, target in (("balance", "balance"),):
        out[target] = (
            df[colmap[logical]].map(parse_signed_amount) if logical in colmap else None
        )
    out["ref"] = df[colmap["ref"]].astype(str).str.strip() if "ref" in colmap else None
    out["channel"] = (
        df[colmap["channel"]].astype(str).str.strip() if "channel" in colmap else None
    )

    # Every original column, verbatim, for the detail view.
    raw_cols = {ws_norm(c): df[c].astype(str) for c in df.columns}
    out["raw"] = [
        {name: series.iloc[i] for name, series in raw_cols.items()} for i in range(len(df))
    ]

    bad_amount = out["amount_signed"].isna()
    warnings += _check_drop_rate(
        int(bad_amount.sum()),
        rows_in,
        filename=path.name,
        what="סכום קריא",
        samples=[str(v) for v in df.loc[bad_amount, colmap["amount"]].head(3)],
        exc=AmountUnparseable,
    )
    out = out[~bad_amount]

    bad_date = out["date"].isna()
    warnings += _check_drop_rate(
        int(bad_date.sum()),
        rows_in,
        filename=path.name,
        what="תאריך",
        samples=[str(v) for v in df.loc[bad_date.reindex(df.index, fill_value=False), colmap["date"]].head(3)],
        exc=DateUnparseable,
    )
    out = out[~bad_date].copy()

    if out.empty:
        raise NoDataRows("קובץ עובר ושב נקרא אבל לא נמצאו תנועות תקינות", file=path.name)

    # If every day is <= 12 the day/month order is unverifiable from the data.
    days = out["date"].dt.day
    if len(days) and int(days.max()) <= 12:
        warnings.append(
            {
                "code": "date_format_unverifiable",
                "message": "לא ניתן לאמת אם התאריכים יום/חודש — בדוק תנועה אחת",
            }
        )

    # 'עמלה' is mislabeled at source and holds a channel string, not a fee.
    # Warn if a future export really does put numbers there.
    if "fee_col" in colmap:
        fee_vals = df[colmap["fee_col"]].astype(str)
        numeric = fee_vals.map(lambda v: parse_signed_amount(v) is not None)
        nonempty = fee_vals.str.strip() != ""
        if int(nonempty.sum()) and int(numeric.sum()) / max(int(nonempty.sum()), 1) > 0.5:
            warnings.append(
                {
                    "code": "mislabeled_column_changed",
                    "column": "עמלה",
                    "message": "העמודה 'עמלה' מכילה כעת מספרים — בדוק אם יש עמלות שלא נכללות",
                }
            )
        else:
            warnings.append(
                {
                    "code": "mislabeled_column",
                    "column": "עמלה",
                    "message": "העמודה 'עמלה' מכילה טקסט ערוץ ולא עמלה — לא נכללת בסכומים",
                }
            )

    out["date"] = out["date"].dt.date
    out["value_date"] = out["value_date"].dt.date.where(out["value_date"].notna(), None)

    # `encoding`, `format` and `header_line` are filled in by the caller, which
    # is the only part that knows how the file was actually read.
    info = {
        "name": path.name,
        "rows_in": rows_in,
        "rows_out": int(len(out)),
        "dropped": {"bad_amount": int(bad_amount.sum()), "null_date": int(bad_date.sum())},
        "date_range": [str(out["date"].min()), str(out["date"].max())],
        "columns": {k: ws_norm(v) for k, v in colmap.items()},
    }
    return ReadResult(out.reset_index(drop=True), colmap, info, warnings)


# --- credit ----------------------------------------------------------------

def _coerce_date_col(series: pd.Series) -> pd.Series:
    """Dates in this sheet are real Excel serials; never string-parse them."""
    if pd.api.types.is_datetime64_any_dtype(series):
        return series
    if series.map(lambda v: isinstance(v, (datetime, date))).any():
        return pd.to_datetime(series, errors="coerce")
    return pd.to_datetime(series, format="%d/%m/%Y", errors="coerce")


def read_credit_xlsx(
    path: Path, *, overrides: dict[str, str] | None = None
) -> ReadResult:
    try:
        probe = pd.read_excel(path, sheet_name=0, header=None, nrows=8, engine="openpyxl")
        # Must be closed explicitly: an open ExcelFile keeps a Windows file
        # handle on the workbook, which makes a later write to it fail with a
        # spurious "open in Excel" error.
        with pd.ExcelFile(path, engine="openpyxl") as xls:
            sheet_names = list(xls.sheet_names)
    except zipfile.BadZipFile as exc:
        raise CorruptUpload(
            f"הקובץ '{path.name}' אינו קובץ Excel תקין", file=path.name
        ) from exc
    except ValueError as exc:
        raise CorruptUpload(f"לא הצלחתי לקרוא את '{path.name}'", file=path.name) from exc

    header_row = find_xlsx_header_row(probe.values.tolist(), default=1)
    warnings: list[dict[str, Any]] = []
    if header_row != 1:
        warnings.append(
            {
                "code": "header_row_shifted",
                "found": header_row,
                "expected": 1,
                "message": f"כותרת הקובץ נמצאה בשורה {header_row + 1} ולא בשורה 2",
            }
        )

    # sheet_name=0, not the literal Hebrew name -- the sheet name is the single
    # most likely thing to drift, and it is the only sheet.
    df = pd.read_excel(path, sheet_name=0, header=header_row, engine="openpyxl")
    if df.empty:
        raise NoDataRows("קובץ האשראי נקרא אבל לא נמצאו עסקאות", file=path.name)

    colmap = resolve_map(
        df.columns,
        CREDIT_COLS,
        optional=frozenset({"card", "billing_date", "txn_type", "wallet_id", "notes"}),
        file=path.name,
        warnings=warnings,
        overrides=overrides,
    )
    rows_in = len(df)

    # The footer total row, captured before it is dropped, as a free checksum.
    file_total: float | None = None
    merchant_norm = df[colmap["merchant"]].map(normalize_text)
    total_rows = merchant_norm.str.startswith("סהכ", na=False)
    if bool(total_rows.any()):
        file_total = parse_signed_amount(df.loc[total_rows, colmap["amount"]].iloc[0])

    out = pd.DataFrame(index=df.index)
    out["file_row"] = range(len(df))
    out["description"] = df[colmap["merchant"]].map(strip_stray_quotes)
    out["amount_signed"] = (
        df[colmap["amount"]].astype(float)
        if pd.api.types.is_numeric_dtype(df[colmap["amount"]])
        else df[colmap["amount"]].map(parse_signed_amount)
    )
    out["date"] = _coerce_date_col(df[colmap["date"]])
    out["billing_date"] = (
        _coerce_date_col(df[colmap["billing_date"]]) if "billing_date" in colmap else pd.NaT
    )
    out["card"] = (
        df[colmap["card"]].map(lambda v: strip_stray_quotes(v) or None)
        if "card" in colmap
        else None
    )
    out["txn_type"] = (
        df[colmap["txn_type"]].map(lambda v: strip_stray_quotes(v) or None)
        if "txn_type" in colmap
        else None
    )
    out["notes"] = (
        df[colmap["notes"]].map(lambda v: strip_stray_quotes(v) or None)
        if "notes" in colmap
        else None
    )

    raw_cols = {ws_norm(c): df[c].astype(str) for c in df.columns}
    out["raw"] = [
        {name: series.iloc[i] for name, series in raw_cols.items()} for i in range(len(df))
    ]

    # Dropping null dates removes the blank spacer, the total row (None in the
    # date column) and the prose disclaimer (text that cannot coerce) at once.
    bad_date = out["date"].isna()
    n_bad_date = int(bad_date.sum())
    out = out[~bad_date]

    bad_amount = out["amount_signed"].isna()
    n_bad_amount = int(bad_amount.sum())
    out = out[~bad_amount].copy()

    if n_bad_date:
        warnings.append(
            {
                "code": "rows_dropped",
                "what": "תאריך",
                "dropped": n_bad_date,
                "total": rows_in,
                "message": f"הושמטו {n_bad_date} שורות ללא תאריך (שורת סכום והערות)",
            }
        )
    if n_bad_date / max(rows_in, 1) > settings.drop_tolerance:
        raise DateUnparseable(
            f"{n_bad_date / rows_in:.0%} מהשורות בקובץ האשראי לא נקראו",
            file=path.name,
            detail={"dropped": n_bad_date, "total": rows_in},
        )
    if n_bad_amount:
        warnings += _check_drop_rate(
            n_bad_amount, rows_in, filename=path.name, what="סכום קריא", samples=[], exc=AmountUnparseable
        )

    if out.empty:
        raise NoDataRows("קובץ האשראי נקרא אבל לא נמצאו עסקאות תקינות", file=path.name)

    parsed_total = round(float(out["amount_signed"].sum()), 2)
    checksum: dict[str, Any] = {"file_total": file_total, "parsed_total": parsed_total}
    if file_total is not None:
        checksum["ok"] = abs(parsed_total - file_total) <= 0.01
        if not checksum["ok"]:
            gap = round(parsed_total - file_total, 2)
            checksum["gap"] = gap

            # The issuer's own total leaves out the transactions it has only
            # RESERVED -- the ones whose notes say `עסקה בקליטה`. When the gap
            # is exactly those rows nothing is missing, so say that instead of
            # implying rows failed to parse.
            #
            # Tested against the pending rows, NOT against "has no billing
            # date". Those are not the same set: an installment purchase also
            # carries no billing date, and on a real file two of them at
            # ~2,076 each dragged the comparison from 102.30 to 4,254.80, so a
            # perfectly healthy statement reported a mismatch every month. A
            # warning that cries wolf every month is one nobody reads.
            pending = out[
                out["notes"].map(
                    lambda v: any(p in normalize_text(v) for p in PENDING_NOTE_PATTERNS)
                    if v is not None
                    else False
                )
            ]
            pending_sum = round(float(pending["amount_signed"].sum()), 2)
            if pending_sum and abs(gap - pending_sum) <= 0.01:
                checksum["explained_by"] = "pending"
                checksum["ok"] = True
                checksum["explained_rows"] = int(len(pending))
                warnings.append(
                    {
                        "code": "checksum_pending",
                        "message": (
                            f"סכום הקובץ ({file_total:,.0f}) אינו כולל "
                            f"{len(pending)} עסקאות בקליטה בסך {pending_sum:,.0f} — "
                            "כולן נטענו ונכללות בסיכום"
                        ),
                    }
                )
            else:
                warnings.append(
                    {
                        "code": "checksum_mismatch",
                        "message": (
                            f"סכום הקובץ {file_total:,.0f} לא תואם לסכום שחושב "
                            f"{parsed_total:,.0f} — ייתכן ששורות לא נקראו"
                        ),
                    }
                )
    else:
        checksum["ok"] = None

    out["date"] = out["date"].dt.date
    out["billing_date"] = out["billing_date"].dt.date.where(out["billing_date"].notna(), None)

    cards = sorted({c for c in out["card"].dropna().unique()}) if "card" in colmap else []
    billing_counts: dict[str, int] = {}
    if out["billing_date"].notna().any():
        billing_counts = {
            str(k): int(v) for k, v in out["billing_date"].value_counts().sort_index().items()
        }

    info = {
        "name": path.name,
        "sheet": sheet_names[0] if sheet_names else None,
        "header_row": header_row,
        "rows_in": rows_in,
        "rows_out": int(len(out)),
        "dropped": {"null_date": n_bad_date, "bad_amount": n_bad_amount},
        "date_range": [str(out["date"].min()), str(out["date"].max())],
        "checksum": checksum,
        "cards": cards,
        "billing_dates": billing_counts,
        "columns": {k: ws_norm(v) for k, v in colmap.items()},
    }
    return ReadResult(out.reset_index(drop=True), colmap, info, warnings)


# --- dictionary ------------------------------------------------------------

def read_dictionary_xlsx(path: Path) -> ReadResult:
    try:
        df = pd.read_excel(path, sheet_name=0, header=0, engine="openpyxl")
        with pd.ExcelFile(path, engine="openpyxl") as xls:
            sheet_names = list(xls.sheet_names)
    except zipfile.BadZipFile as exc:
        raise CorruptUpload(
            f"הקובץ '{path.name}' אינו קובץ Excel תקין", file=path.name
        ) from exc

    warnings: list[dict[str, Any]] = []
    colmap = resolve_map(df.columns, DICT_COLS, file=path.name, warnings=warnings)

    out = pd.DataFrame(index=df.index)
    # Excel row number: header is row 1, so the first data row is row 2.
    out["excel_row"] = [i + 2 for i in range(len(df))]
    out["category"] = df[colmap["category"]].map(strip_stray_quotes)
    out["expense"] = df[colmap["expense"]].map(strip_stray_quotes)
    out = out[(out["category"] != "") & (out["expense"] != "")].copy()

    if out.empty:
        raise NoDataRows("המילון נקרא אבל לא נמצאו מיפויים", file=path.name)

    category_names = sorted({str(c).strip() for c in out["category"] if str(c).strip()})
    info = {
        "name": path.name,
        "sheet": sheet_names[0] if sheet_names else None,
        "rows": int(len(out)),
        "categories": len(category_names),
        "category_names": category_names,
        "columns": {k: ws_norm(v) for k, v in colmap.items()},
    }
    return ReadResult(out.reset_index(drop=True), colmap, info, warnings)
