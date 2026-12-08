"""Label synonym dictionaries for header-field extraction and segmentation
(SPEC §5 footer/header signals, §6.2 label-anchored extraction).

Single source of truth so the segmenter's footer-signal check and the
heuristic extractor never drift apart on what counts as a "total" label.
TOTAL_LABELS/SUBTOTAL_LABELS/TAX_LABELS mirror eval/invoice_data.py's own
lists exactly, since that generator is the test oracle this extractor is
tuned against. The other label groups below (invoice number, date,
header/doc-type signal) were read directly off eval/templates/template_[a-e]
.html -- every synonym listed there is a real string that appears in a
real generated fixture, not a guess at plausible wording.

Supplier/customer names are positional in the eval dataset (top of page /
"Bill To" block address-style), not label-anchored the way amounts and
dates are -- there is no "supplier name:" label to search for. The
heuristic extractor locates them by position, not via this module.
"""

import re

from rapidfuzz import fuzz

# --- Amount labels (mirrors eval/invoice_data.py's TOTAL_LABELS/SUBTOTAL_LABELS/TAX_LABELS) ---
TOTAL_LABELS = ("Total Due", "Grand Total", "Total", "Amount Due", "Balance Due")
SUBTOTAL_LABELS = ("Subtotal", "Sub Total", "Net Amount")
TAX_LABELS = ("Tax", "VAT", "Sales Tax", "GST")

# Real-world phrases whose second word is itself a bare TAX_LABELS entry
# ("Tax") but which name something else entirely ("Tax ID" is a
# supplier's tax identification number, not a tax amount label).
# Verified live against a real invoice: "Tax ID: 47-9012834" matched
# bare "Tax" before "Sales Tax (7.00%)" was reached in token order,
# so the heuristic extractor anchored on the ID number instead --
# grounding correctly rejected it (UNGROUNDED_VALUE), but the real tax
# line was then never reached, leaving `tax` null end to end.
TAX_LABEL_FALSE_FRIENDS = ("tax id",)

# --- Invoice number labels (from eval/templates: "Invoice #:", "No.", "Reference:", "Invoice No:") ---
INVOICE_NUMBER_LABELS = ("Invoice Number", "Invoice No", "Invoice #", "Inv #", "No.", "Reference", "Ref")

# --- Date labels (from eval/templates: "Date:", "Issued:", "Billing Date:", "Date Issued:") ---
DATE_LABELS = ("Invoice Date", "Date of Issue", "Date Issued", "Billing Date", "Issued", "Date")

# Same false-friend problem as TAX_LABEL_FALSE_FRIENDS, for DATE_LABELS:
# "Due Date" is a real, different field (payment due date), but bare
# "Date" (DATE_LABELS' own generic fallback entry) matches its second
# word. Verified live: "Due Date: January 05, 2027" was matched before
# "Invoice Date: December 06, 2026" was reached in token order, so
# `invoice_date` resolved to the due date's value -- rejected by
# grounding once the mismatch surfaced, leaving the field null.
DATE_LABEL_FALSE_FRIENDS = ("due date",)

# --- Currency label (explicit "Currency: USD" lines some templates use,
# distinct from inferring currency from a bare "$" next to an amount) ---
CURRENCY_LABELS = ("Currency",)

# --- Header / document-type signal (SPEC §5: top-25%-of-page header detection) ---
HEADER_SIGNAL_LABELS = (
    "TAX INVOICE",
    "INVOICE",
    "RECEIPT",
    "CREDIT NOTE",
    "CREDIT MEMO",
    "STATEMENT OF CHARGES",
)

# --- Footer signal (SPEC §5: a page with a footer signal, same vocabulary as TOTAL_LABELS) ---
FOOTER_SIGNAL_LABELS = TOTAL_LABELS

# --- Currency symbols (unambiguous; bare "$" is handled separately via dollar_sign_currency) ---
CURRENCY_SYMBOL_MAP = {
    "€": "EUR",
    "£": "GBP",
}

# ISO 4217 codes that may appear as plain text alongside an amount.
ISO_CURRENCY_CODES = ("USD", "EUR", "GBP", "CAD", "AUD", "JPY", "CHF", "NZD")

# --- Spreadsheet column-header synonyms (SPEC §7's "synonym dictionary" for
# header detection + column mapping) -- distinct from the label lists above,
# which are tuned for label-anchored search within free-flowing PDF/OCR
# text, not for matching a spreadsheet's own header *cell* text. The
# line-item-shaped half (description/quantity/unit_price/line_total) is the
# single source of truth also used by heuristic.py's PDF-table column
# mapper, so the two never drift into two different vocabularies for the
# same concept.
COLUMN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "invoice_number": ("invoice number", "invoice no", "invoice #", "inv #", "reference", "ref"),
    "invoice_date": ("invoice date", "date", "date of issue", "date issued", "billing date"),
    "supplier_name": ("supplier", "vendor", "from"),
    "customer_name": ("customer", "bill to", "client"),
    "currency": ("currency",),
    "subtotal": ("subtotal", "sub total", "net amount"),
    "tax": ("tax", "vat", "sales tax", "gst"),
    "total": ("total", "total due", "grand total", "amount due", "balance due"),
    "description": ("description", "item", "service item", "caregiver", "service"),
    "quantity": ("qty", "quantity", "hours"),
    "unit_price": ("unit price", "price", "rate"),
    "line_total": ("line total", "amount", "total billed"),
}

_PUNCTUATION_RE = re.compile(r"[^A-Za-z0-9 ]")
_WHITESPACE_RE = re.compile(r"\s+")


def normalize_label(text: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace -- so "Invoice #:"
    and "invoice number" both normalize toward comparable forms."""
    text = _PUNCTUATION_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text.lower()


# SPEC §8's DUPLICATE_INVOICE/POSSIBLE_DUPLICATE rules compare "normalized
# supplier" across documents -- schema.sql's own comment on
# extracted_invoices.normalized_supplier already specifies the intended
# shape: "lowercase, no punctuation / legal suffixes". A small, fixed list
# of common legal-entity suffixes, stripped as whole trailing words only
# (so "Company" the actual business-name word in "Acme Company Supplies"
# isn't eaten, only a genuine trailing "Company").
_LEGAL_SUFFIXES = (
    "incorporated", "inc", "limited", "ltd", "llc", "corp", "corporation", "co", "company",
)
_LEGAL_SUFFIX_RE = re.compile(
    r"\s+(?:" + "|".join(_LEGAL_SUFFIXES) + r")$"
)


def normalize_supplier_name(name: str | None) -> str | None:
    """Lowercase, strip punctuation, strip a trailing legal-entity suffix
    (Inc/LLC/Ltd/Co/Corp/...), collapse whitespace. Returns None for
    None/empty input -- there is nothing to normalize, and normalized_supplier
    should stay NULL rather than become an empty string."""
    if not name:
        return None
    normalized = normalize_label(name)
    # Strip at most one trailing suffix -- "Acme Trading Co Ltd" is a real
    # (if unusual) double-suffix name; SPEC only asks for legal-suffix
    # stripping broadly, not an iterative strip-until-fixpoint loop that
    # could eat a genuine business-name word repeated by coincidence.
    stripped = _LEGAL_SUFFIX_RE.sub("", normalized)
    stripped = stripped.strip()
    return stripped or normalized or None


def _contains_label_at_word_boundary(normalized_text: str, normalized_label: str) -> bool:
    """Whole-word containment, not raw substring: "total" must not match
    inside "subtotal" (verified live: TOTAL_LABELS's "Total" was matching
    the token "Subtotal" and anchoring the invoice total onto the
    subtotal's value because plain substring search doesn't respect word
    boundaries)."""
    pattern = r"(?<![a-z0-9])" + re.escape(normalized_label) + r"(?![a-z0-9])"
    return re.search(pattern, normalized_text) is not None


def _matches_any(normalized_text: str, labels: tuple[str, ...]) -> bool:
    return any(_contains_label_at_word_boundary(normalized_text, normalize_label(label)) for label in labels)


def find_label_match(text: str, labels: tuple[str, ...]) -> str | None:
    """Returns the label from `labels` whose normalized form appears in the
    normalized `text` at a word boundary, preferring the longest match.
    Shorter labels can be substrings of longer ones in the same list
    (e.g. "Tax" inside "Sales Tax"), so matching in list order would
    silently prefer the wrong, less-specific label whenever both are
    present -- verified live: "Sales Tax: 64.88" matched "Tax" before
    that part of this fix was in place."""
    normalized_text = normalize_label(text)
    matches = [
        label for label in labels if _contains_label_at_word_boundary(normalized_text, normalize_label(label))
    ]
    if not matches:
        return None
    return max(matches, key=lambda label: len(normalize_label(label)))


def has_header_signal(text: str) -> bool:
    return _matches_any(normalize_label(text), HEADER_SIGNAL_LABELS)


def has_footer_signal(text: str) -> bool:
    return _matches_any(normalize_label(text), FOOTER_SIGNAL_LABELS)


# SPEC §7's exact column-mapping threshold: synonym dictionary first
# (cheap, exact), rapidfuzz only as the fallback for a header cell that
# didn't match any synonym exactly.
COLUMN_FUZZY_MATCH_THRESHOLD = 85.0


def fuzzy_match_column(header_cell: str, synonyms: tuple[str, ...]) -> bool:
    """True if `header_cell` scores >= 85 (SPEC's exact threshold) against
    any synonym via rapidfuzz.fuzz.ratio. Callers should try an exact
    synonym match first (via find_label_match or direct containment) and
    only fall back to this for header cells that didn't match exactly --
    this function alone would happily match unrelated short strings that
    coincidentally share many characters."""
    normalized_cell = normalize_label(header_cell)
    return any(
        fuzz.ratio(normalized_cell, normalize_label(synonym)) >= COLUMN_FUZZY_MATCH_THRESHOLD
        for synonym in synonyms
    )
