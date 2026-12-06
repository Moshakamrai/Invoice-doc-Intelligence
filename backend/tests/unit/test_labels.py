"""Confirms extraction/labels.py's vocabulary actually covers the real
label wording used by the eval dataset generator (eval/invoice_data.py)
and templates -- the direct guarantee the heuristic extractor (M5) can
handle the eval dataset's real label variety, checked without running
the full pipeline.
"""

from app.services.extraction.labels import (
    FOOTER_SIGNAL_LABELS,
    SUBTOTAL_LABELS,
    TAX_LABELS,
    TOTAL_LABELS,
    find_label_match,
    has_footer_signal,
    has_header_signal,
    normalize_label,
)

# Mirrors eval/invoice_data.py's own TOTAL_LABELS/SUBTOTAL_LABELS/TAX_LABELS
# verbatim -- if that file's lists ever change, this test should fail and
# force the two to be reconciled rather than silently drift apart.
EVAL_TOTAL_LABELS = ("Total Due", "Grand Total", "Total", "Amount Due", "Balance Due")
EVAL_SUBTOTAL_LABELS = ("Subtotal", "Sub Total", "Net Amount")
EVAL_TAX_LABELS = ("Tax", "VAT", "Sales Tax", "GST")


def test_amount_label_lists_match_eval_dataset_generator_exactly():
    assert TOTAL_LABELS == EVAL_TOTAL_LABELS
    assert SUBTOTAL_LABELS == EVAL_SUBTOTAL_LABELS
    assert TAX_LABELS == EVAL_TAX_LABELS


def test_every_eval_total_label_resolves_in_a_realistic_line():
    for label in EVAL_TOTAL_LABELS:
        line = f"{label}: $1,234.56"
        assert find_label_match(line, TOTAL_LABELS) == label


def test_total_label_does_not_match_inside_subtotal():
    # "total" is a literal substring of "subtotal" -- word-boundary
    # matching must not let TOTAL_LABELS match the "Subtotal" token
    # (verified live: this previously anchored the invoice total onto
    # the subtotal's value because plain substring search doesn't
    # respect word boundaries).
    assert find_label_match("Subtotal 450.00", TOTAL_LABELS) is None
    assert find_label_match("Subtotal 450.00", SUBTOTAL_LABELS) == "Subtotal"


def test_every_eval_subtotal_label_resolves():
    for label in EVAL_SUBTOTAL_LABELS:
        assert find_label_match(f"{label} 998.20", SUBTOTAL_LABELS) == label


def test_every_eval_tax_label_resolves():
    for label in EVAL_TAX_LABELS:
        assert find_label_match(f"{label}: 64.88", TAX_LABELS) == label


def test_normalize_label_strips_punctuation_and_case():
    assert normalize_label("Invoice #:") == "invoice"
    assert normalize_label("  Total   Due  ") == "total due"


# Real header/footer wording pulled directly from eval/templates/template_[a-e].html.
TEMPLATE_HEADER_LINES = (
    "INVOICE",  # template A
    "RECEIPT / INVOICE",  # template B
    "TAX INVOICE",  # template D
    "CREDIT NOTE",  # templates A/B/D (is_credit_note branch)
    "Statement of Charges",  # template C
    "Invoice Statement",  # template E
    "Credit Memo",  # template E
)


def test_header_signal_detected_for_every_real_template_wording():
    for line in TEMPLATE_HEADER_LINES:
        assert has_header_signal(line), f"expected header signal for: {line!r}"


def test_header_signal_not_detected_for_unrelated_text():
    assert not has_header_signal("Thank you for your business")


def test_footer_signal_uses_same_vocabulary_as_total_labels():
    assert FOOTER_SIGNAL_LABELS == TOTAL_LABELS


def test_footer_signal_detected_for_real_template_total_lines():
    assert has_footer_signal("Balance Due: $482.50")
    assert has_footer_signal("Grand Total 1,063.08")
    assert not has_footer_signal("Description Qty Unit Price")


def test_find_label_match_returns_none_when_nothing_matches():
    assert find_label_match("Random unrelated text", TOTAL_LABELS) is None
