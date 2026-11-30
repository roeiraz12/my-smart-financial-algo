"""Finding the input files, and finding the columns inside them.

Both are the same problem: names drift month to month, so match on a
normalised, digit-erased form rather than on a literal.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

from .config import DATA_DIR, UPLOAD_DIR, settings
from .errors import AmbiguousColumn, AmbiguousInput, InputNotFound, MissingColumn
from .textnorm import normalize_text, strip_digits, ws_norm


@dataclass(frozen=True)
class InputSpec:
    exts: frozenset[str]
    any_of: tuple[str, ...]
    none_of: tuple[str, ...] = ()


INPUT_SPECS: dict[str, InputSpec] = {
    "dictionary": InputSpec(frozenset({".xlsx"}), ("מילון",)),
    "bank": InputSpec(
        frozenset({".csv", ".xlsx"}),
        ("עובר ושב", "עוש", "ovresh", "tnuot"),
        ("מילון", "פירוט עסקאות"),
    ),
    "credit": InputSpec(
        frozenset({".xlsx", ".csv"}),
        ("פירוט עסקאות וזיכויים", "פירוט עסקאות", "עסקאות וזיכויים"),
        ("מילון", "עובר ושב"),
    ),
}

KINDS: tuple[str, ...] = ("dictionary", "bank", "credit")

KIND_HE: dict[str, str] = {
    "dictionary": "מילון קטגוריות",
    "bank": "עובר ושב",
    "credit": "פירוט עסקאות אשראי",
}


@dataclass(frozen=True)
class FileCandidate:
    id: str
    kind: str
    path: Path
    name: str
    mtime: float
    size: int
    matched_on: str

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "mtime": datetime.fromtimestamp(self.mtime).isoformat(timespec="seconds"),
            "size": self.size,
            "matched_on": self.matched_on,
        }


def _candidate_id(kind: str, path: Path) -> str:
    digest = hashlib.blake2b(str(path.resolve()).encode("utf-8"), digest_size=3).hexdigest()
    return f"{kind}:{digest}"


def find_candidates(
    kind: str, roots: Sequence[Path] = (DATA_DIR, UPLOAD_DIR)
) -> list[FileCandidate]:
    spec = INPUT_SPECS[kind]
    wanted = [(token, normalize_text(token)) for token in spec.any_of]
    vetoed = [normalize_text(token) for token in spec.none_of]
    found: list[FileCandidate] = []
    seen: set[Path] = set()

    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.iterdir()):
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if not path.is_file() or resolved in seen:
                continue
            # Excel's lock file appears the moment the user opens the workbook,
            # and otherwise surfaces as BadZipFile masquerading as corruption.
            if path.name.startswith(("~$", ".")):
                continue
            if path.suffix.lower() not in spec.exts:
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size == 0:
                continue

            stem = normalize_text(path.stem)
            stem_nodigits = strip_digits(stem)
            if any(v and (v in stem or v in stem_nodigits) for v in vetoed):
                continue
            hit = next(
                (raw for raw, norm in wanted if norm and (norm in stem or norm in stem_nodigits)),
                None,
            )
            if hit is None:
                continue
            seen.add(resolved)
            found.append(
                FileCandidate(
                    id=_candidate_id(kind, path),
                    kind=kind,
                    path=path,
                    name=path.name,
                    mtime=stat.st_mtime,
                    size=stat.st_size,
                    matched_on=hit,
                )
            )

    # Deterministic: newest first, then largest, then path.
    found.sort(key=lambda c: (-c.mtime, -c.size, str(c.path)))
    return found


def resolve_input(
    kind: str,
    *,
    roots: Sequence[Path] = (DATA_DIR, UPLOAD_DIR),
    prefer_id: str | None = None,
) -> tuple[FileCandidate, list[dict[str, Any]]]:
    candidates = find_candidates(kind, roots)
    label = KIND_HE.get(kind, kind)

    if prefer_id:
        chosen = next((c for c in candidates if c.id == prefer_id), None)
        if chosen is None:
            raise InputNotFound(
                f"הקובץ שנבחר עבור '{label}' לא נמצא",
                detail={"kind": kind, "requested": prefer_id},
            )
        return chosen, []

    if not candidates:
        present: list[str] = []
        for root in roots:
            if root.is_dir():
                present.extend(p.name for p in root.iterdir() if p.is_file())
        raise InputNotFound(
            f"לא נמצא קובץ '{label}' בתיקיית data",
            detail={
                "kind": kind,
                "tried": list(INPUT_SPECS[kind].any_of),
                "extensions": sorted(INPUT_SPECS[kind].exts),
                "present": sorted(present),
            },
        )

    warnings: list[dict[str, Any]] = []
    chosen = candidates[0]
    if len(candidates) > 1:
        if settings.strict_ambiguity:
            raise AmbiguousInput(
                f"נמצאו {len(candidates)} קבצים מסוג '{label}'",
                detail={"kind": kind, "candidates": [c.to_json() for c in candidates]},
            )
        warnings.append(
            {
                "code": "ambiguous_input",
                "kind": kind,
                "chosen": chosen.name,
                "ignored": [c.name for c in candidates[1:]],
                "message": f"נמצאו {len(candidates)} קבצים — נבחר החדש ביותר ({chosen.name})",
            }
        )
    return chosen, warnings


def detect_kind(filename: str) -> str | None:
    """Best-effort role for an upload whose kind was not stated."""
    suffix = Path(filename).suffix.lower()
    stem = normalize_text(Path(filename).stem)
    stem_nodigits = strip_digits(stem)
    for kind in KINDS:
        spec = INPUT_SPECS[kind]
        if suffix not in spec.exts:
            continue
        if any(
            normalize_text(t) in stem or normalize_text(t) in stem_nodigits for t in spec.none_of
        ):
            continue
        if any(
            normalize_text(t) in stem or normalize_text(t) in stem_nodigits for t in spec.any_of
        ):
            return kind
    return None


# --- column resolution -----------------------------------------------------
#
# Literal recon values first, then tolerant variants. Bare "תאריך" is
# deliberately absent from CREDIT_COLS: it would substring-match
# "תאריך עסקה" and keep pass 3 from being single-hit.

BANK_COLS: dict[str, tuple[str, ...]] = {
    "date": ("תאריך",),
    "value_date": ("יום ערך",),
    "description": ("תיאור התנועה", "תיאור"),
    "amount": ("זכות/חובה ₪", "זכות/חובה", "זכות חובה"),
    "balance": (" יתרה ₪", "יתרה ₪", "יתרה"),
    "ref": (" אסמכתה", "אסמכתה"),
    "fee_col": ("עמלה",),
    "channel": ("ערוץ ביצוע",),
}

CREDIT_COLS: dict[str, tuple[str, ...]] = {
    "date": ("תאריך\nעסקה", "תאריך עסקה"),
    "merchant": ("שם בית עסק", "בית עסק"),
    "amount": ('סכום\nבש"ח', 'סכום בש"ח', "סכום"),
    "card": ("כרטיס",),
    "billing_date": ("מועד\nחיוב", "מועד חיוב"),
    "txn_type": ("סוג\nעסקה", "סוג עסקה"),
    # The source file misspells this header as 'דיגילטי'; both spellings listed.
    "wallet_id": (
        "מזהה כרטיס\nבארנק דיגילטי",
        "מזהה כרטיס\nבארנק דיגיטלי",
        "מזהה כרטיס בארנק דיגילטי",
        "מזהה כרטיס בארנק דיגיטלי",
    ),
    "notes": ("הערות",),
}

DICT_COLS: dict[str, tuple[str, ...]] = {
    "category": ("קטגוריה",),
    "expense": ("הוצאה",),
}

FIELD_HE: dict[str, str] = {
    "date": "תאריך",
    "value_date": "יום ערך",
    "description": "תיאור התנועה",
    "amount": "סכום",
    "balance": "יתרה",
    "ref": "אסמכתה",
    "channel": "ערוץ ביצוע",
    "merchant": "שם בית עסק",
    "card": "כרטיס",
    "billing_date": "מועד חיוב",
    "txn_type": "סוג עסקה",
    "category": "קטגוריה",
    "expense": "הוצאה",
}


def resolve_column(
    columns: Iterable[Any],
    aliases: str | Sequence[str],
    *,
    label: str,
    required: bool = True,
    file: str | None = None,
    warnings: list[dict[str, Any]] | None = None,
) -> Any | None:
    """Map a logical field to the actual column object, tolerating drift.

    Four passes, most exact first. A substring hit is allowed but reported; an
    ambiguous substring raises rather than guessing -- never guess an amount
    column.
    """
    if isinstance(aliases, str):
        aliases = (aliases,)
    cols = list(columns)
    by_ws = {ws_norm(c): c for c in cols}
    by_norm = {normalize_text(c): c for c in cols}

    # Pass 1: whitespace-collapsed equality. Handles the embedded \n headers
    # and the bank's leading-space headers.
    for alias in aliases:
        hit = by_ws.get(ws_norm(alias))
        if hit is not None:
            return hit

    # Pass 2: fully normalised equality. Handles U+0022 vs U+05F4 gershayim.
    for alias in aliases:
        key = normalize_text(alias)
        if key and (hit := by_norm.get(key)) is not None:
            return hit

    # Pass 3: the alias must be contained in the actual header, and the hit
    # must be unique. Only this direction is safe: the reverse would let a
    # short real column such as 'כרטיס' capture a long alias like
    # 'מזהה כרטיס בארנק דיגיטלי'.
    for alias in aliases:
        key = normalize_text(alias)
        if not key:
            continue
        hits = list(dict.fromkeys(c for n, c in by_norm.items() if n and key in n))
        if len(hits) == 1:
            if warnings is not None:
                warnings.append(
                    {
                        "code": "header_drift",
                        "field": label,
                        "matched": ws_norm(hits[0]),
                        "wanted": ws_norm(alias),
                        "via": "substring",
                        "message": (
                            f"הכותרת '{ws_norm(hits[0])}' זוהתה בהתאמה חלקית — "
                            "בדוק שהנתונים נראים נכון"
                        ),
                    }
                )
            return hits[0]
        if len(hits) > 1:
            raise AmbiguousColumn(
                f"יותר מעמודה אחת מתאימה ל'{label}' — בחר את הנכונה",
                file=file,
                detail={
                    "field": label,
                    "wanted": [ws_norm(a) for a in aliases],
                    "matches": [ws_norm(h) for h in hits],
                },
            )

    # Pass 4: give up.
    if required:
        raise MissingColumn(
            f"לא נמצאה העמודה '{label}' בקובץ",
            file=file,
            detail={
                "field": label,
                "wanted": [ws_norm(a) for a in aliases],
                "present": [ws_norm(c) for c in cols],
            },
        )
    return None


def resolve_map(
    columns: Iterable[Any],
    spec: dict[str, tuple[str, ...]],
    *,
    optional: frozenset[str] = frozenset(),
    file: str | None = None,
    warnings: list[dict[str, Any]] | None = None,
    overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve a whole column spec. Returns logical field -> actual column."""
    cols = list(columns)
    by_ws = {ws_norm(c): c for c in cols}
    out: dict[str, Any] = {}
    for field, aliases in spec.items():
        if overrides and field in overrides:
            wanted = overrides[field]
            actual = by_ws.get(ws_norm(wanted))
            if actual is None:
                actual = next((c for c in cols if ws_norm(c) == ws_norm(wanted)), None)
            if actual is None:
                raise MissingColumn(
                    f"העמודה שנבחרה ידנית עבור '{FIELD_HE.get(field, field)}' לא קיימת בקובץ",
                    file=file,
                    detail={"field": field, "wanted": [wanted], "present": list(by_ws)},
                )
            out[field] = actual
            continue
        actual = resolve_column(
            cols,
            aliases,
            label=FIELD_HE.get(field, field),
            required=field not in optional,
            file=file,
            warnings=warnings,
        )
        if actual is not None:
            out[field] = actual
    return out


_CSV_HEADER_TOKENS = ("תאריך", "תיאור", "יתרה", "זכות")


def find_csv_header_line(lines: Sequence[str], max_scan: int = 15) -> int:
    """First plausible header line; falls back to 0.

    Israeli bank exports sometimes gain an account-info preamble. This costs
    ten lines of scanning and turns that from garbage rows into a warning.
    """
    for idx, line in enumerate(lines[:max_scan]):
        if line.count(",") >= 4 and any(tok in line for tok in _CSV_HEADER_TOKENS):
            return idx
    return 0


_XLSX_HEADER_TOKENS = ("שם בית עסק", "בית עסק", "סכום")


def find_xlsx_header_row(
    rows: Sequence[Sequence[Any]], max_scan: int = 8, default: int = 1
) -> int:
    """First plausible header row in the credit sheet; falls back to `default`."""
    for idx, row in enumerate(rows[:max_scan]):
        cells = [ws_norm(c) for c in row if c is not None and ws_norm(c)]
        if len(cells) >= 4 and any(
            any(tok in cell for tok in _XLSX_HEADER_TOKENS) for cell in cells
        ):
            return idx
    return default
