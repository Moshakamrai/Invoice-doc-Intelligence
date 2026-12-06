"""Amount / date / currency parsing (SPEC §6.2). Pure functions, no DB or
Pydantic dependency -- every return path yields a Decimal or None, never
a float (CLAUDE.md: money is Decimal, no exceptions).
"""

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal

from app.services.extraction.labels import CURRENCY_SYMBOL_MAP, ISO_CURRENCY_CODES

DateOrder = Literal["MDY", "DMY", "YMD"]

_AMOUNT_RE = re.compile(r"[-+]?\(?[\d.,]+\)?")
_PAREN_RE = re.compile(r"^\((.*)\)$")
_HAS_COMMA_DECIMAL_EU = re.compile(r"\d{1,3}(?:\.\d{3})*,\d{2}$")  # 1.234,56
_HAS_COMMA_THOUSANDS_US = re.compile(r"\d{1,3}(?:,\d{3})*\.\d{1,2}$")  # 1,234.56
_TRAILING_COMMA_PAIR = re.compile(r",\d{2}$")  # e.g. "1234,56" with no thousands sep at all


def parse_amount(text: str) -> tuple[Decimal | None, dict]:
    """Parses an amount string into a Decimal. Handles "1,234.56" (US),
    "1.234,56" (EU), "(123.45)" as negative, and strips currency symbols
    and ISO codes before parsing. Returns (None, {}) if no amount-shaped
    substring is found.

    Disambiguation for a bare single-separator number (SPEC doesn't fully
    specify this): only treated as EU format when both "." and "," are
    present with EU ordering (comma last, "1.234,56"), or the string ends
    in a comma followed by exactly two digits with no thousands grouping
    ("1234,56"). Anything else -- including a lone "1.234" -- defaults to
    the US convention (period = decimal point). This is a documented
    heuristic limit, not a guarantee: a genuinely EU-formatted integer
    amount with no fractional part is indistinguishable from a US
    thousands-grouped integer and will be parsed as US.
    """
    if not text:
        return None, {}

    stripped = text.strip()
    is_negative_paren = bool(_PAREN_RE.match(stripped))
    if is_negative_paren:
        stripped = _PAREN_RE.match(stripped).group(1)

    match = _AMOUNT_RE.search(stripped)
    if match is None:
        return None, {}

    candidate = match.group(0)
    is_negative = is_negative_paren or candidate.startswith("-")
    candidate = candidate.lstrip("+-").strip("()")

    eu_format = bool(_HAS_COMMA_DECIMAL_EU.search(candidate)) or (
        "," in candidate and "." not in candidate and bool(_TRAILING_COMMA_PAIR.search(candidate))
    )

    normalized = candidate.replace(".", "").replace(",", ".") if eu_format else candidate.replace(",", "")

    try:
        value = Decimal(normalized)
    except InvalidOperation:
        return None, {}

    if is_negative:
        value = -value

    return value, {"eu_format": eu_format}


# Explicit, unambiguous date formats tried before any numeric-ambiguity logic.
_EXPLICIT_DATE_FORMATS = (
    "%Y-%m-%d",  # ISO
    "%B %d, %Y",  # January 5, 2026
    "%b %d, %Y",  # Jan 5, 2026
    "%d %B %Y",  # 5 January 2026
    "%d %b %Y",  # 5 Jan 2026
)

_ALL_NUMERIC_DATE_RE = re.compile(r"^(\d{1,4})[/\-](\d{1,4})[/\-](\d{1,4})$")


def parse_date(text: str, date_order: DateOrder) -> tuple[date | None, dict]:
    """Parses a date string. Explicit named-month formats are tried first
    (unambiguous regardless of date_order). A bare all-numeric date
    (e.g. "03/04/2026") is ambiguous and parsed per `date_order`, flagged
    `ambiguous_date: true` so the caller can lower confidence if it wants.
    """
    if not text:
        return None, {}

    stripped = text.strip()

    for fmt in _EXPLICIT_DATE_FORMATS:
        try:
            return datetime.strptime(stripped, fmt).date(), {}
        except ValueError:
            continue

    match = _ALL_NUMERIC_DATE_RE.match(stripped)
    if match is None:
        return None, {}

    a, b, c = match.groups()

    # A 4-digit group is unambiguously the year, regardless of date_order,
    # and pins which of the other two groups is month vs. day based on
    # which side it's on (YYYY-first vs. YYYY-last).
    if len(a) == 4:
        year, rest_order = int(a), date_order if date_order != "YMD" else "MDY"
        first, second = (int(b), int(c))
    elif len(c) == 4:
        year, rest_order = int(c), date_order if date_order != "YMD" else "MDY"
        first, second = (int(a), int(b))
    else:
        # All groups are 2 digits: date_order fully determines the year's
        # position and the century (assume 2000s, since this product's
        # invoices are not plausibly pre-2000 or post-2099).
        if date_order == "YMD":
            year, first, second = 2000 + int(a), int(b), int(c)
        elif date_order == "DMY":
            first, second, year = int(a), int(b), 2000 + int(c)
        else:  # MDY
            first, second, year = int(a), int(b), 2000 + int(c)
        rest_order = "DMY" if date_order == "DMY" else "MDY"

    month, day = (first, second) if rest_order == "MDY" else (second, first)

    try:
        return date(year, month, day), {"ambiguous_date": True}
    except ValueError:
        return None, {}


def parse_currency(text: str, dollar_sign_currency: str) -> tuple[str | None, dict]:
    """Resolves a currency from text containing an amount. An ISO code
    (USD, EUR, ...) found in the text wins outright. An unambiguous symbol
    (euro, pound) maps directly. A bare "$" maps to `dollar_sign_currency`
    with `inferred: true` -- the caller applies the confidence cap this
    implies (0.7 per SPEC §6.2); this module only flags the inference,
    it has no concept of confidence scores.
    """
    if not text:
        return None, {}

    upper = text.upper()
    for code in ISO_CURRENCY_CODES:
        if code in upper:
            return code, {}

    for symbol, code in CURRENCY_SYMBOL_MAP.items():
        if symbol in text:
            return code, {}

    if "$" in text:
        return dollar_sign_currency, {"inferred": True}

    return None, {}
