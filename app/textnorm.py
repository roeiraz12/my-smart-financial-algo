"""Text and number normalisation.

normalize_text() is used by BOTH dictionary keys and transaction descriptions,
and by column resolution. Changing it re-hashes every transaction id and
orphans every stored decision -- bump config.NORM_VERSION with a migration.
"""
from __future__ import annotations

import math
import re
import unicodedata

# Bidi marks and zero-width characters. Israeli bank exports are full of these
# and they are invisible in every UI, so they must go before anything else.
_ZW = dict.fromkeys(
    map(ord, "\u200e\u200f\u202a\u202b\u202c\u2066\u2067\u2068\u2069\u200b\u200c\u200d\ufeff"),
    None,
)

# Hebrew geresh/gershayim plus every ASCII and smart quote. Removed BEFORE
# general punctuation so that בע"מ collapses to the single token בעמ rather
# than leaving the orphan token מ.
_QUOT = dict.fromkeys(
    map(ord, "\u05f3\u05f4\"'\u2018\u2019\u201c\u201d\u2032\u2033\u00b4\u0060"),
    None,
)

# \w keeps Hebrew letters, Latin letters and digits; this strips - / . , ( ) ₪ etc.
# `_` is in \w, so it must be listed explicitly or it survives into keys.
_PUNCT = re.compile(r"[^\w\s]|_", re.UNICODE)
_WS = re.compile(r"\s+")
# The company suffix, as a whole token only.
_BEAM = re.compile(r"(?<!\w)בעמ(?!\w)")
_DIGIT_RUN = re.compile(r"\d+")
# Branch noise trimmed from a QUERY before fuzzy scoring (guard G5).
_BRANCH_TAIL = re.compile(r"(?:\s+(?:סניף|שלוחה|בעמ))?(?:\s+\d+)*\s*$")

_QUOTE_CHARS = frozenset("\"'\u05f3\u05f4\u2018\u2019\u201c\u201d")

# Everything that can decorate a number in these files, plus defensive extras.
_AMT_STRIP = str.maketrans(
    {
        ",": "",
        "\u00a0": "",
        " ": "",
        "\u200e": "",
        "\u200f": "",
        "\u20aa": "",
        "₪": "",
        "\t": "",
    }
)


def ws_norm(value: object) -> str:
    """Collapse whitespace only. Turns 'סכום\nבש"ח' into 'סכום בש"ח'."""
    if value is None:
        return ""
    return _WS.sub(" ", str(value)).strip()


def normalize_text(value: object) -> str:
    """Aggressive, order-sensitive normalisation for matching and hashing."""
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = text.translate(_ZW).replace("\u00a0", " ")
    # Drop niqqud and any other combining marks.
    text = "".join(
        ch for ch in unicodedata.normalize("NFD", text) if not unicodedata.combining(ch)
    )
    text = text.translate(_QUOT)
    text = _PUNCT.sub(" ", text)
    text = _WS.sub(" ", text).strip()
    text = _BEAM.sub(" ", text)
    text = _WS.sub(" ", text).strip()
    return text.casefold()


def tokens(norm: str) -> frozenset[str]:
    return frozenset(word for word in norm.split(" ") if word)


def strip_digits(norm: str) -> str:
    """Erase digit runs. Makes filenames comparable across months."""
    return _WS.sub(" ", _DIGIT_RUN.sub(" ", norm)).strip()


def trim_branch_suffix(norm: str) -> str:
    """Guard G5: drop a trailing 'סניף'/'בעמ' and trailing digit runs.

    'סופר השכונה הגפן סניף 12' -> 'סופר השכונה הגפן'. Never returns empty; if the
    whole string would vanish, the original is kept.
    """
    trimmed = _BRANCH_TAIL.sub("", norm).strip()
    return trimmed or norm


def strip_stray_quotes(value: object) -> str:
    """Trim quotes from the ENDS only, so internal קופ"ח survives.

    Some bank descriptions carry a trailing " from the CSV's doubled-quote
    escaping; it is visible in the UI unless removed here.
    """
    if value is None:
        return ""
    text = _WS.sub(" ", str(value)).strip()
    while text[:1] in _QUOTE_CHARS:
        text = text[1:].lstrip()
    while text[-1:] in _QUOTE_CHARS:
        text = text[:-1].rstrip()
    return text


def parse_signed_amount(raw: object) -> float | None:
    """Parse a money string. The comma is a THOUSANDS separator, never decimal.

    A bank export mixes values like '120', '3,250', '12,480', '-48.5' and '-1,204.30' in one
    column, so a 'comma means decimal' heuristic passes casual inspection and
    corrupts every large value. Trailing-minus and parenthesis negatives are
    handled defensively -- absent from today's data, common in other exports.
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return None if (isinstance(raw, float) and math.isnan(raw)) else float(raw)

    text = str(raw).strip().translate(_AMT_STRIP)
    if text in ("", "-", "--", "nan", "None", "NaN"):
        return None

    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1]
    if text.endswith("-"):
        negative, text = True, text[:-1]
    if text.startswith("-"):
        negative, text = True, text[1:]
    text = text.lstrip("+")

    try:
        value = float(text)
    except ValueError:
        return None
    return -value if negative else value


def mask_account_text(value: object) -> str:
    """Mask long digit runs. Row 1 of the credit file carries the account
    holder's name and account number; it must never surface verbatim."""
    text = str(value or "")
    return re.sub(r"\d{4,}", lambda m: "*" * (len(m.group()) - 4) + m.group()[-4:], text)
