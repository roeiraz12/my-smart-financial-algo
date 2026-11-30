"""Generate a fully synthetic, deterministic set of input files into sample-data/.

Every merchant, amount, person and place here is invented. The files use the
exact layouts the readers expect from real Israeli bank / card exports:

  sample-data/
    עובר ושב_14112026_2030.csv          bank export, CSV shape (BOM, quoted
                                         fields, trailing comma, 2-digit years)
    פירוט עסקאות וזיכויים.xlsx           card itemized export (title row,
                                         2-line headers, footer total, disclaimer)
    מילון.xlsx                           dictionary: Excel table + Office add-in parts
    bank-xlsx/עובר ושב_14112026_2030.xlsx  the same bank data in the XLSX shape

The data spans three 15th-to-15th cycles (Aug-Nov 2026) and deliberately
contains everything the pipeline has to handle: card-settlement rows for two
itemized cards and one card with no itemized file, a refund, a reserved
("עסקה בקליטה") fuel charge, installments, salaries and an internal transfer,
identical same-day charges, unknown merchants for the review queue, and fuzzy
cases on both sides of every guard.

usage:  python scripts/make_sample_data.py [--out sample-data] [--seed 7]
"""
from __future__ import annotations

import argparse
import io
import random
import re
import shutil
import sys
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font
from openpyxl.worksheet.table import Table, TableStyleInfo

ROOT = Path(__file__).resolve().parent.parent

START = date(2026, 8, 1)       # first card transaction (billed on 2-10 Sep)
BANK_START = date(2026, 8, 15)  # bank export covers three full cycles
END = date(2026, 11, 14)

BANK_NAME = "עובר ושב_14112026_2030"
CREDIT_NAME = "פירוט עסקאות וזיכויים.xlsx"
DICT_NAME = "מילון.xlsx"

# Cards in the itemized export. Card C has no itemized file at all: its bank
# bill has to stay in the totals as an ordinary expense.
CARD_A = "אלפא 4821"
CARD_B = "בטא 3307"
BILL_DAY = {CARD_A: 2, CARD_B: 10}
SETTLEMENT_DESC = {CARD_A: "אלפא קארד חיוב", CARD_B: "בטא קארד חיוב"}
CARD_C_DESC = "גמא קארד חיוב"

PENDING_NOTE = "עסקה בקליטה"


# --- the dictionary -------------------------------------------------------

DICTIONARY: list[tuple[str, str]] = [
    ("מכולת", "סופר השכונה - הגפן"),
    ("מכולת", "סופר השכונה הגפן"),        # cosmetic duplicate: collapsed, not a conflict
    ("מכולת", "סופר השכונה - הזית"),
    ("מכולת", "סופר השכונה - האלון"),
    ("מכולת", 'מרכול הדר בע"מ'),
    ("מכולת", "מאפיית הבוקר הטוב"),
    ("מכולת", "ירקות ופירות השדה"),
    ("שכירות", "שכירות הוראת קבע"),
    ("כיס אישי א", "אופנת העמק"),
    ("כיס אישי ב", "ספרים ועוד הדר"),
    ("כיס אישי ב", "CLOUDBOX STORAGE"),
    ("קוסמטיקה + פארם", "פארם פלוס מרכז"),
    ("פנאי", "קולנוע הכוכבים"),
    ("פנאי", "STREAMFLIX"),
    ("פנאי", "בריכת העמק"),
    ("נסיעות", "תחנת דלק הנתיב"),
    ("נסיעות", "חניון הנמל"),
    ("נסיעות", "חניון מרכז הדר"),
    ("נסיעות", "חניון בית החולים"),
    ("נסיעות", "כרטיס נסיעה חכם טעינה"),
    ("אוכל בחוץ", "פיצה בכיכר"),
    ("אוכל בחוץ", "קפה לימון"),
    ("אוכל בחוץ", "שווארמה הפינה"),
    ("אוכל בחוץ", "סושי בר הים"),
    ("מיסי ישוב/ארנונה/ביטוחים", "עיריית עיר הדוגמה ארנונה"),
    ("מיסי ישוב/ארנונה/ביטוחים", "ביטוח דירה המגן"),
    ("מעשרות", "עמותת יד לחבר"),
    ('טלפון + קופ"ח', "סלולר אחד שירות"),
    ('טלפון + קופ"ח', "קופת חולים הבריאות"),
    ("לימודים", "אקדמיה אונליין"),
    ("ילדים", "צעצועי הגן הקסום"),
    ("ילדים", "חוג שחייה לילדים"),
    ("הוצאות חד פעמיות", "עמלת ניהול חשבון"),
]


# --- transactions -----------------------------------------------------------

@dataclass
class CardTxn:
    day: date
    merchant: str
    amount: float
    card: str
    txn_type: str = "רגילה"
    notes: str | None = None
    billed: bool = True


@dataclass
class BankTxn:
    day: date
    description: str
    amount: float          # signed: + credit, - debit
    channel: str = "אינטרנט"
    fee_text: str = "ללא עמלה"


def billing_date(card: str, day: date) -> date:
    """Card bills on a fixed day of the month after the purchase."""
    y, m = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
    return date(y, m, BILL_DAY[card])


def daterange(a: date, b: date):
    d = a
    while d <= b:
        yield d
        d += timedelta(days=1)


def money(rng: random.Random, lo: float, hi: float, *, cents: bool = True) -> float:
    value = rng.uniform(lo, hi)
    return round(value, 2) if cents else float(round(value))


def build_card_txns(rng: random.Random) -> list[CardTxn]:
    out: list[CardTxn] = []
    for d in daterange(START, END):
        wd = d.weekday()  # Mon=0
        # Weekly grocery runs, split between branches of the same chain.
        if wd == 3:
            out.append(CardTxn(d, rng.choice(["סופר השכונה - הגפן", "סופר השכונה - הזית"]),
                               money(rng, 220, 640), CARD_A))
        if wd == 6:
            out.append(CardTxn(d, 'מרכול הדר בע"מ', money(rng, 60, 210), CARD_B))
        if wd in (4,) and d.day % 2:
            out.append(CardTxn(d, "מאפיית הבוקר הטוב", money(rng, 28, 74), CARD_A))
        if wd == 1 and d.day <= 21:
            out.append(CardTxn(d, "ירקות ופירות השדה", money(rng, 45, 160), CARD_B))
        # Fuel, transit, parking.
        if d.day in (6, 21):
            out.append(CardTxn(d, "תחנת דלק הנתיב", money(rng, 230, 330), CARD_A))
        if d.day == 3:
            out.append(CardTxn(d, "כרטיס נסיעה חכם טעינה", 100.0, CARD_B))
        if d.day in (11, 25):
            out.append(CardTxn(d, "חניון הנמל", 12.0, CARD_B))
        # Eating out and leisure.
        if wd == 4 and d.day % 2 == 0:
            out.append(CardTxn(d, rng.choice(["פיצה בכיכר", "שווארמה הפינה", "סושי בר הים"]),
                               money(rng, 58, 190), CARD_A))
        if wd == 0 and d.day > 7:
            out.append(CardTxn(d, "קפה לימון", money(rng, 18, 46), CARD_B))
        if d.day == 19:
            out.append(CardTxn(d, "קולנוע הכוכבים", money(rng, 64, 128, cents=False), CARD_A))
        if d.day == 8:
            out.append(CardTxn(d, "STREAMFLIX", 49.9, CARD_B))
            out.append(CardTxn(d, "CLOUDBOX STORAGE", 7.9, CARD_B))
        # Recurring bills.
        if d.day == 5:
            out.append(CardTxn(d, "סלולר אחד שירות", 59.9, CARD_A))
            out.append(CardTxn(d, "עמותת יד לחבר", 180.0, CARD_A))
        if d.day == 12:
            out.append(CardTxn(d, "קופת חולים הבריאות", 142.3, CARD_B))
            out.append(CardTxn(d, "חוג שחייה לילדים", 230.0, CARD_B))
        if d.day == 17:
            out.append(CardTxn(d, "פארם פלוס מרכז", money(rng, 40, 190), CARD_A))
        if d.day == 15:
            out.append(CardTxn(d, "אקדמיה אונליין", 350.0, CARD_A, txn_type="תשלומים"))
        if d.day == 27 and d.month in (8, 10):
            out.append(CardTxn(d, "צעצועי הגן הקסום", money(rng, 70, 260), CARD_B))
        if d.day == 23 and d.month == 9:
            out.append(CardTxn(d, "ספרים ועוד הדר", 96.0, CARD_B))
            out.append(CardTxn(d, "בריכת העמק", 140.0, CARD_A))

    # One-offs that exercise the matcher and the queue.
    out += [
        # Fuzzy, auto-applied: branch suffix trimmed by guard G5.
        CardTxn(date(2026, 9, 18), "סופר השכונה הגפן סניף 12", 312.4, CARD_A),
        CardTxn(date(2026, 10, 22), "סופר השכונה הגפן סניף 12", 268.15, CARD_A),
        # Fuzzy, auto-applied at ~91: a spelling variant.
        CardTxn(date(2026, 10, 29), "פיצה בכיכרות", 84.0, CARD_B),
        # Fuzzy 80-89: shown as a suggestion, not applied.
        CardTxn(date(2026, 10, 24), "קפה לימונה", 32.0, CARD_B),
        # Highest score is a DIFFERENT branch of the chain -- rejected by G2
        # because the only shared tokens are generic in this dictionary.
        CardTxn(date(2026, 10, 30), "סופר השכונה - התמר", 187.6, CARD_A),
        # Generic-token-only overlap ('חניון').
        CardTxn(date(2026, 10, 20), "חניון העירייה", 18.0, CARD_B),
        # Unknown merchants for the review queue; one of them repeats.
        CardTxn(date(2026, 8, 20), "כלבו המציאות", 64.5, CARD_B),
        CardTxn(date(2026, 9, 26), "כלבו המציאות", 119.0, CARD_B),
        CardTxn(date(2026, 10, 17), "כלבו המציאות", 89.9, CARD_B),
        CardTxn(date(2026, 11, 4), "כלבו המציאות", 42.0, CARD_B),
        CardTxn(date(2026, 9, 2), "ZOOMIX DIGITAL", 39.0, CARD_A),
        CardTxn(date(2026, 10, 2), "ZOOMIX DIGITAL", 39.0, CARD_A),
        CardTxn(date(2026, 11, 2), "ZOOMIX DIGITAL", 39.0, CARD_A),
        CardTxn(date(2026, 10, 26), "גלידה בפארק", 46.0, CARD_A),
        CardTxn(date(2026, 9, 21), "רהיטי הבית", 1240.0, CARD_A, txn_type="תשלומים"),
        CardTxn(date(2026, 10, 21), "רהיטי הבית", 1240.0, CARD_A, txn_type="תשלומים"),
        # Two identical same-day charges: distinct, stable ids via the ordinal.
        CardTxn(date(2026, 10, 18), "חניון הנמל", 12.0, CARD_B),
        CardTxn(date(2026, 10, 18), "חניון הנמל", 12.0, CARD_B),
        # A purchase and its refund (negative amount, type זיכוי).
        CardTxn(date(2026, 10, 19), "אופנת העמק", 349.9, CARD_A),
        CardTxn(date(2026, 10, 28), "אופנת העמק", -149.9, CARD_A, txn_type="זיכוי"),
        # Reserved, not yet settled: a round fuel hold, and a pharmacy hold
        # (outside FINAL_AMOUNT_CATEGORIES, so it is not asked about).
        CardTxn(date(2026, 11, 12), "תחנת דלק הנתיב", 300.0, CARD_A, notes=PENDING_NOTE, billed=False),
        CardTxn(date(2026, 11, 13), "פארם פלוס מרכז", 76.4, CARD_B, notes=PENDING_NOTE, billed=False),
        # The export runs to the last day of the cycle, so that cycle is complete.
        CardTxn(date(2026, 11, 14), "קפה לימון", 27.0, CARD_B),
    ]
    out.sort(key=lambda t: (t.day, t.merchant, t.amount))
    return out


def build_bank_txns(rng: random.Random, card: list[CardTxn]) -> list[BankTxn]:
    out: list[BankTxn] = []
    for d in daterange(BANK_START, END):
        if d.day == 1:
            out.append(BankTxn(d, "משכורת עמותת אור לגן", money(rng, 8600, 9200), "העברה"))
            out.append(BankTxn(d, "שכירות הוראת קבע", -5200.0, "הוראת קבע"))
        if d.day == 10:
            out.append(BankTxn(d, "משכורת אורנים מערכות", money(rng, 12100, 12900), "העברה"))
        if d.day == 20:
            out.append(BankTxn(d, "קצבת ילדים חודשית", 345.0, "העברה"))
        if d.day == 7:
            out.append(BankTxn(d, "ביטוח דירה המגן", -94.6, "הוראת קבע"))
        if d.day == 28:
            out.append(BankTxn(d, "עמלת ניהול חשבון", -12.9, "חיוב"))
        if d.day == 16 and d.month in (9, 11):
            out.append(BankTxn(d, "עיריית עיר הדוגמה ארנונה", -618.0, "הוראת קבע"))
        if d.day == 15:
            out.append(BankTxn(d, CARD_C_DESC, -money(rng, 380, 520), "הוראת קבע"))
        if d.day == 24 and d.month == 9:
            out.append(BankTxn(d, "משיכת מזומן כספומט", -400.0, "כספומט"))
    out.append(BankTxn(date(2026, 10, 4), "העברה מחשבון חיסכון", 2500.0, "העברה"))
    out.append(BankTxn(date(2026, 9, 29), "העברה לחשבון חיסכון", -1000.0, "העברה"))

    # Card bills: exactly the itemized rows billed on that day.
    for c in (CARD_A, CARD_B):
        bills: dict[date, float] = {}
        for t in card:
            if t.card == c and t.billed:
                bd = billing_date(c, t.day)
                bills[bd] = bills.get(bd, 0.0) + t.amount
        for bd, total in bills.items():
            if BANK_START <= bd <= END:
                out.append(BankTxn(bd, SETTLEMENT_DESC[c], -round(total, 2), "חיוב כרטיס"))
    out.sort(key=lambda t: (t.day, -t.amount, t.description))
    return out


# --- writers ------------------------------------------------------------------

def fmt_amount(v: float) -> str:
    """The bank's own text shape: thousands separators, 0-2 decimals."""
    text = f"{v:,.2f}"
    if text.endswith(".00"):
        text = text[:-3]
    elif text.endswith("0"):
        text = text[:-1]
    return text


def bank_rows(bank: list[BankTxn]) -> list[dict]:
    balance = 18_450.0
    rows = []
    for i, t in enumerate(bank):
        balance = round(balance + t.amount, 2)
        rows.append({
            "date": t.day, "value_date": t.day, "description": t.description,
            "amount": t.amount, "balance": balance,
            "ref": 4400 + i * 7, "fee": t.fee_text, "channel": t.channel,
        })
    rows.reverse()  # newest first, like the real export
    return rows


BANK_HEADER = ["תאריך", "יום ערך", "תיאור התנועה", "זכות/חובה ₪", " יתרה ₪", " אסמכתה", "עמלה", "ערוץ ביצוע"]


def write_bank_csv(rows: list[dict], path: Path) -> None:
    buf = io.StringIO()
    buf.write(",".join(BANK_HEADER) + "\n")
    for r in rows:
        cells = [
            r["date"].strftime("%d/%m/%y"), r["value_date"].strftime("%d/%m/%y"), r["description"],
            fmt_amount(r["amount"]), f"{r['balance']:,.2f}", f"{r['ref']:<10}", r["fee"], r["channel"],
        ]
        # Every field quoted, and a trailing comma on every data row -- the
        # shape that shifts every column if pandas is not told index_col=False.
        buf.write(",".join('"' + c.replace('"', '""') + '"' for c in cells) + ",\n")
    path.write_bytes(b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8"))


def write_bank_xlsx(rows: list[dict], path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = path.stem[:31]
    ws.sheet_view.rightToLeft = True
    ws.append(BANK_HEADER)
    for r in rows:
        amount = int(r["amount"]) if float(r["amount"]).is_integer() else r["amount"]
        ws.append([
            datetime.combine(r["date"], datetime.min.time()),
            datetime.combine(r["value_date"], datetime.min.time()),
            r["description"], amount, r["balance"], r["ref"], r["fee"], r["channel"],
        ])
    for row in ws.iter_rows(min_row=2):
        row[0].number_format = row[1].number_format = "mm-dd-yy"
        row[3].number_format = "#,##0.00"
        row[4].number_format = "#,##0.00"
    for col, width in zip("ABCDEFGH", (11, 11, 34, 13, 13, 11, 12, 12)):
        ws.column_dimensions[col].width = width
    wb.save(path)


CREDIT_HEADER = [
    "תאריך\nעסקה", "שם בית עסק", 'סכום\nבש"ח', "כרטיס", "מועד\nחיוב", "סוג\nעסקה",
    "מזהה כרטיס\nבארנק דיגילטי", "הערות",
]


def write_credit_xlsx(card: list[CardTxn], path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "פירוט עסקאות וזיכויים"
    ws.sheet_view.rightToLeft = True
    # Row 1: a title line carrying an (invented) holder name and account.
    ws.append(["פירוט עסקאות וזיכויים - ישראל ישראלי - חשבון 1234"])
    ws.merge_cells("A1:H1")
    ws.append(CREDIT_HEADER)
    for cell in ws[2]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(wrap_text=True)

    total = 0.0
    for t in sorted(card, key=lambda t: (t.day, t.merchant), reverse=True):
        bd = billing_date(t.card, t.day) if t.billed else None
        total += t.amount
        amount = int(t.amount) if float(t.amount).is_integer() else t.amount
        ws.append([
            datetime.combine(t.day, datetime.min.time()), t.merchant, amount, t.card,
            datetime.combine(bd, datetime.min.time()) if bd else None, t.txn_type, None, t.notes,
        ])
        r = ws.max_row
        ws.cell(r, 1).number_format = ws.cell(r, 5).number_format = "[$-,101]d/m/yy;@"
        ws.cell(r, 3).number_format = "[$₪] #,##0.00"

    ws.append([None] * 8)
    # Footer checksum. (Real exports sometimes leave unbilled rows out of it;
    # the tests rewrite this cell to cover that case.)
    ws.append([None, 'סה"כ לחיוב בקובץ:', round(total, 2),
               "סכום מטבע חוץ אינו מוצג בקובץ לדוגמה"])
    ws.cell(ws.max_row, 3).number_format = "[$₪] #,##0.00"
    ws.append(["קובץ לדוגמה בלבד. כל השמות, הסכומים והעסקאות בקובץ זה בדויים."])
    for col, width in zip("ABCDEFGH", (11, 30, 12, 12, 11, 11, 14, 16)):
        ws.column_dimensions[col].width = width
    wb.save(path)


# The Office task-pane add-in parts. A plain openpyxl save drops these, which is
# exactly what the app's zip-surgery writer exists to prevent -- so the sample
# dictionary carries them too. The add-in id is a placeholder, not a real one.
WEBEXT_PARTS = {
    "xl/webextensions/taskpanes.xml": (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<wetp:taskpanes xmlns:wetp="http://schemas.microsoft.com/office/webextensions/taskpanes/2010/11">'
        '<wetp:taskpane dockstate="left" visibility="0" width="525" row="3">'
        '<wetp:webextensionref xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:id="rId1"/>'
        "</wetp:taskpane></wetp:taskpanes>"
    ),
    "xl/webextensions/webextension1.xml": (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<we:webextension xmlns:we="http://schemas.microsoft.com/office/webextensions/webextension/2010/11" '
        'id="{00000000-0000-4000-8000-000000000001}">'
        '<we:reference id="wa000000000" version="1.0.0.0" store="en-US" storeType="OMEX"/>'
        "<we:alternateReferences/><we:properties/><we:bindings/>"
        '<we:snapshot xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/>'
        "</we:webextension>"
    ),
    "xl/webextensions/_rels/taskpanes.xml.rels": (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.microsoft.com/office/2011/relationships/webextension" '
        'Target="webextension1.xml"/></Relationships>'
    ),
}


def write_dictionary(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "גיליון1"
    ws.sheet_view.rightToLeft = True
    ws.append(["קטגוריה", "הוצאה"])
    for category, key in DICTIONARY:
        ws.append([category, key])
    ref = f"A1:B{ws.max_row}"
    table = Table(displayName="טבלה1", ref=ref)
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
    ws.add_table(table)
    ws.column_dimensions["A"].width = 30
    ws.column_dimensions["B"].width = 34
    wb.save(path)

    # Add the add-in parts and register them, byte-copying everything else.
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "[Content_Types].xml":
                text = data.decode("utf-8")
                extra = (
                    '<Override PartName="/xl/webextensions/taskpanes.xml" '
                    'ContentType="application/vnd.ms-office.webextensiontaskpanes+xml"/>'
                    '<Override PartName="/xl/webextensions/webextension1.xml" '
                    'ContentType="application/vnd.ms-office.webextension+xml"/>'
                )
                data = text.replace("</Types>", extra + "</Types>").encode("utf-8")
            elif item.filename == "_rels/.rels":
                text = data.decode("utf-8")
                extra = (
                    '<Relationship Id="rIdWebExt1" '
                    'Type="http://schemas.microsoft.com/office/2011/relationships/webextensiontaskpanes" '
                    'Target="xl/webextensions/taskpanes.xml"/>'
                )
                data = text.replace("</Relationships>", extra + "</Relationships>").encode("utf-8")
            dst.writestr(item, data)
        for name, xml in WEBEXT_PARTS.items():
            dst.writestr(name, xml.encode("utf-8"))
    tmp.replace(path)


FIXED_STAMP = "2026-11-14T20:30:00Z"


def normalise_zip(path: Path) -> None:
    """Make an xlsx byte-stable: fixed entry times and fixed document dates."""
    tmp = path.with_suffix(".norm")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "docProps/core.xml":
                text = data.decode("utf-8")
                text = re.sub(r"(<dcterms:(?:created|modified)[^>]*>)[^<]*(<)", rf"\g<1>{FIXED_STAMP}\g<2>", text)
                text = re.sub(r"<dc:creator>[^<]*</dc:creator>", "<dc:creator>sample-data</dc:creator>", text)
                data = text.encode("utf-8")
            info = zipfile.ZipInfo(item.filename, date_time=(2026, 11, 14, 20, 30, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            dst.writestr(info, data)
    tmp.replace(path)


def generate(out: Path, seed: int = 7) -> dict[str, Path]:
    rng = random.Random(seed)
    card = build_card_txns(rng)
    bank = build_bank_txns(rng, card)
    rows = bank_rows(bank)

    out.mkdir(parents=True, exist_ok=True)
    (out / "bank-xlsx").mkdir(exist_ok=True)
    paths = {
        "bank_csv": out / f"{BANK_NAME}.csv",
        "bank_xlsx": out / "bank-xlsx" / f"{BANK_NAME}.xlsx",
        "credit": out / CREDIT_NAME,
        "dictionary": out / DICT_NAME,
    }
    write_bank_csv(rows, paths["bank_csv"])
    write_bank_xlsx(rows, paths["bank_xlsx"])
    write_credit_xlsx(card, paths["credit"])
    write_dictionary(paths["dictionary"])
    for key in ("bank_xlsx", "credit", "dictionary"):
        normalise_zip(paths[key])
    return paths


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "sample-data"), help="output directory")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--clean", action="store_true", help="delete the output directory first")
    args = ap.parse_args()
    out = Path(args.out)
    if args.clean and out.exists():
        shutil.rmtree(out)
    paths = generate(out, args.seed)
    for key, p in paths.items():
        print(f"{key:<11} {p.relative_to(out.parent) if out.parent in p.parents else p}  ({p.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
