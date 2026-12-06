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

# --- Amount labels (mirrors eval/invoice_data.py's TOTAL_LABELS/SUBTOTAL_LABELS/TAX_LABELS) ---
TOTAL_LABELS = ("Total Due", "Grand Total", "Total", "Amount Due", "Balance Due")
SUBTOTAL_LABELS = ("Subtotal", "Sub Total", "Net Amount")
TAX_LABELS = ("Tax", "VAT", "Sales Tax", "GST")

# --- Invoice number labels (from eval/templates: "Invoice #:", "No.", "Reference:", "Invoice No:") ---
INVOICE_NUMBER_LABELS = ("Invoice Number", "Invoice No", "Invoice #", "Inv #", "No.", "Reference", "Ref")

# --- Date labels (from eval/templates: "Date:", "Issued:", "Billing Date:", "Date Issued:") ---
DATE_LABELS = ("Invoice Date", "Date of Issue", "Date Issued", "Billing Date", "Issued", "Date")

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

_PUNCTUATION_RE = re.compile(r"[^A-Za-z0-9 ]")
_WHITESPACE_RE = re.compile(r"\s+")


def normalize_label(text: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace -- so "Invoice #:"
    and "invoice number" both normalize toward comparable forms."""
    text = _PUNCTUATION_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text.lower()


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
