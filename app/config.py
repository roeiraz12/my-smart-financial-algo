"""Every tunable in one place."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

# Opt in to pandas 3 semantics so .fillna on object columns does not emit a
# downcasting FutureWarning on every parse.
pd.set_option("future.no_silent_downcasting", True)

BASE_DIR = Path(__file__).resolve().parent.parent
# Where the three input files, the database, backups and logs live. Overridable
# so the app can run against a copy of sample-data/ (see README) without ever
# mixing demo files into a real data folder.
DATA_DIR = Path(os.environ.get("BUDGET_DATA_DIR") or (BASE_DIR / "data")).resolve()
UPLOAD_DIR = DATA_DIR / "uploads"
BACKUP_DIR = DATA_DIR / "backups"
LOG_DIR = DATA_DIR / "logs"
WEB_DIR = BASE_DIR / "web"
# Overridable so verification scripts can run against a throwaway database and
# never touch the user's real classification work.
DB_PATH = Path(os.environ.get("BUDGET_DB") or (DATA_DIR / "budget.sqlite3"))

# Identity of the text-normalisation recipe. Bump this ONLY with a migration:
# changing normalize_text() re-hashes every transaction id and orphans every
# stored decision.
NORM_VERSION = "1"
ID_RECIPE = "blake2b8:source|date|desc_norm|amt2|card|ordinal"
SCHEMA_VERSION = "1"


# The canonical category set and its report order. Single source of truth for
# the category dropdown and for the numeric copy/export order, so the Excel
# column always has the same rows in the same places.
#
# Categories found in מילון.xlsx are unioned with this list (extras appended),
# so a category added in Excel can never go missing -- and the ones here exist
# immediately without needing a mapping row.
# The defaults are generic placeholders that match sample-data/. A household's
# real category names are personal, so they belong in `<data dir>/categories.json`
# (a JSON list, or {"categories": [...]}), which is never committed.
DEFAULT_CATEGORY_ORDER: tuple[str, ...] = (
    "מכולת",
    "שכירות",
    "כיס אישי א",
    "כיס אישי ב",
    "קוסמטיקה + פארם",
    "פנאי",
    "נסיעות",
    "אוכל בחוץ",
    "מיסי ישוב/ארנונה/ביטוחים",
    "מעשרות",
    'טלפון + קופ"ח',
    "לימודים",
    "ילדים",
    "הוצאות חד פעמיות",
)
CATEGORIES_FILE = DATA_DIR / "categories.json"


def _load_categories() -> tuple[str, ...]:
    if not CATEGORIES_FILE.is_file():
        return DEFAULT_CATEGORY_ORDER
    try:
        raw = json.loads(CATEGORIES_FILE.read_text(encoding="utf-8"))
        items = raw["categories"] if isinstance(raw, dict) else raw
        names = tuple(dict.fromkeys(str(x).strip() for x in items if str(x).strip()))
        if not names:
            raise ValueError("the list is empty")
        return names
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"{CATEGORIES_FILE} is not a valid category list: {exc}") from exc


CATEGORY_ORDER: tuple[str, ...] = _load_categories()

TOTAL_ROW_LABEL = 'סה"כ הוצאות רגילות'

# A pseudo-category usable ONLY inside a split: "this part belongs to next
# month". It is deliberately not in CATEGORY_ORDER -- it is not somewhere
# money goes, it is money that should not count in this window at all. The
# part it marks is dropped from every total here; it does NOT reappear in the
# next window, because the transaction's own date has not moved.
DEFERRED_CATEGORY = "חודש הבא"

# A card transaction the issuer has only RESERVED, not settled: the notes
# column reads 'עסקה בקליטה'. A fuel pump reserves a round 300 and bills the
# real amount days later, so for these categories the provisional figure is
# not the money that was actually spent and the user is asked for the final
# amount once the month's classification is done.
PENDING_NOTE_PATTERNS: tuple[str, ...] = ("בקליטה",)
FINAL_AMOUNT_CATEGORIES: frozenset[str] = frozenset({"נסיעות"})


@dataclass(frozen=True)
class SettlementRule:
    """A bank description that is really an aggregate credit-card bill."""

    issuer: str
    patterns: tuple[str, ...]


# Card issuers.
#
# Each issuer has two pattern lists:
#   settlement -- matched against normalize_text(description) of BANK DEBITS
#                 only: the line on the bank statement that is really that
#                 issuer's aggregate monthly bill.
#   card       -- matched against the credit file's `כרטיס` value, so the
#                 itemized rows can be attributed to the same issuer.
#
# The defaults are generic placeholders that match sample-data/. Real issuer
# strings belong in `<data dir>/issuers.json` (same shape as below), which is
# never committed -- the data folder is git-ignored.
DEFAULT_ISSUERS: tuple[dict[str, object], ...] = (
    {"key": "card_a", "settlement": ("אלפא קארד", "alpha card"), "card": ("אלפא", "alpha")},
    {"key": "card_b", "settlement": ("בטא קארד", "beta card"), "card": ("בטא", "beta")},
    # Card C has no itemized export: its bank bill must stay in as an expense.
    {"key": "card_c", "settlement": ("גמא קארד", "gamma card"), "card": ("גמא", "gamma")},
)
ISSUERS_FILE = DATA_DIR / "issuers.json"


def _load_issuers() -> tuple[dict[str, object], ...]:
    if not ISSUERS_FILE.is_file():
        return DEFAULT_ISSUERS
    try:
        raw = json.loads(ISSUERS_FILE.read_text(encoding="utf-8"))
        items = raw["issuers"] if isinstance(raw, dict) else raw
        return tuple(
            {
                "key": str(item["key"]),
                "settlement": tuple(str(p) for p in item.get("settlement", ())),
                "card": tuple(str(p) for p in item.get("card", ())),
            }
            for item in items
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"{ISSUERS_FILE} is not valid issuer config: {exc}") from exc


_ISSUERS = _load_issuers()

SETTLEMENT_RULES: tuple[SettlementRule, ...] = tuple(
    SettlementRule(str(i["key"]), tuple(i["settlement"])) for i in _ISSUERS if i["settlement"]
)

# Maps a credit-file `כרטיס` value to the same issuer keys used above.
CARD_ISSUER_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = tuple(
    (str(i["key"]), tuple(i["card"])) for i in _ISSUERS if i["card"]
)

# Bank credits whose description suggests a transfer between the user's own
# accounts rather than genuine household income.
INTERNAL_TRANSFER_PATTERNS: tuple[str, ...] = (
    "העברה מ",
    "העברה ל",
    "הפקדה",
    "משיכה",
    "זיכוי מהמרה",
)

ENCODING_CHAIN: tuple[str, ...] = ("utf-8-sig", "utf-8", "cp1255", "iso-8859-8")
# A candidate encoding must also yield one of these tokens in the header line;
# a cp1255 file decodes "successfully" as iso-8859-8 into pure mojibake, so
# decoding without error is not evidence of correctness.
BANK_HEADER_TOKENS: tuple[str, ...] = ("תאריך", "תיאור", "יתרה", "זכות")


@dataclass
class Settings:
    cycle_day: int = 15

    # Suggestion floor: shown to the user for a manual decision.
    fuzzy_suggest: float = 80.0
    # Auto-apply floor: assigned without asking. Set equal to fuzzy_suggest to
    # get single-threshold behaviour.
    fuzzy_auto: float = 90.0
    # Below this, no guess is displayed at all -- a confident-looking wrong
    # answer is worse than silence.
    fuzzy_display_floor: float = 60.0
    # G4: reject when the top two scores are this close and disagree.
    fuzzy_margin: float = 4.0

    # 'transaction' | 'billing'
    credit_cycle_basis: str = "transaction"
    # 'latest_complete' | 'latest_with_data'
    default_cycle_policy: str = "latest_complete"

    exclude_settlements: bool = True
    include_income: bool = True

    max_upload_bytes: int = 10 * 1024 * 1024
    backup_retain: int = 30
    # Fraction of rows that may be dropped with a warning before it is fatal.
    drop_tolerance: float = 0.10

    # The user picks the month's window by hand; these hold it between runs.
    # Empty means "not chosen yet", and the UI seeds the latest 15th-to-15th.
    range_start: str = ""
    range_end: str = ""

    strict_ambiguity: bool = False
    dict_write_strategy: str = "auto"  # 'auto' | 'openpyxl' | 'zip'

    allowed_extensions: frozenset[str] = field(
        default_factory=lambda: frozenset({".csv", ".xlsx"})
    )


settings = Settings()

MUTABLE_SETTING_KEYS: frozenset[str] = frozenset(
    {
        "credit_cycle_basis",
        "default_cycle_policy",
        "fuzzy_suggest",
        "fuzzy_auto",
        "exclude_settlements",
        "include_income",
        "range_start",
        "range_end",
    }
)

# Where the three exports normally land, so the load screen can list them
# instead of relying on a file dialog the page cannot aim at a folder.
DOWNLOADS_DIR = Path(os.path.expanduser("~")) / "Downloads"


def ensure_dirs() -> None:
    for d in (DATA_DIR, UPLOAD_DIR, BACKUP_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)
