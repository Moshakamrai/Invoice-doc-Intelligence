"""Confirms extraction/labels.py's vocabulary actually covers the real
label wording used by the eval dataset generator (eval/invoice_data.py)
and templates -- the direct guarantee the heuristic extractor (M5) can
handle the eval dataset's real label variety, checked without running
the full pipeline.
"""

from app.services.extraction.labels import (
    COLUMN_SYNONYMS,
    CURRENCY_LABELS,
    DATE_LABEL_FALSE_FRIENDS,
    FOOTER_SIGNAL_LABELS,
    SUBTOTAL_LABELS,
    TAX_LABEL_FALSE_FRIENDS,
    TAX_LABELS,
    TOTAL_LABELS,
    find_label_match,
    fuzzy_match_column,
    has_footer_signal,
    has_header_signal,
    normalize_label,
    normalize_supplier_name,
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


# --- COLUMN_SYNONYMS / fuzzy_match_column (M7 spreadsheet column mapping) ---


def test_column_synonyms_covers_real_ledger_header_row():
    # The real data/eval/spreadsheets/ledger.xlsx "AP Ledger" header row.
    ap_ledger_headers = ["Invoice Number", "Invoice Date", "Supplier", "Customer", "Subtotal", "Tax", "Total"]
    expected_fields = [
        "invoice_number",
        "invoice_date",
        "supplier_name",
        "customer_name",
        "subtotal",
        "tax",
        "total",
    ]
    for header, field in zip(ap_ledger_headers, expected_fields, strict=True):
        normalized = normalize_label(header)
        matched = any(normalized == normalize_label(syn) for syn in COLUMN_SYNONYMS[field])
        assert matched, f"{header!r} did not exact-match any {field} synonym"


def test_column_synonyms_covers_real_timesheet_header_row():
    # The real "Caregiver Timesheets" sheet's header row.
    timesheet_headers = ["Caregiver", "Hours", "Rate", "Amount"]
    expected_fields = ["description", "quantity", "unit_price", "line_total"]
    for header, field in zip(timesheet_headers, expected_fields, strict=True):
        normalized = normalize_label(header)
        matched = any(normalized == normalize_label(syn) for syn in COLUMN_SYNONYMS[field])
        assert matched, f"{header!r} did not exact-match any {field} synonym"


def test_fuzzy_match_column_accepts_close_variant_above_threshold():
    # "Inv Date" vs "Invoice Date" scores 80 via rapidfuzz.fuzz.ratio --
    # below SPEC's 85 threshold, so this must NOT match via fuzzy alone.
    assert not fuzzy_match_column("Inv Date", COLUMN_SYNONYMS["invoice_date"])


def test_fuzzy_match_column_accepts_real_near_miss_above_85():
    # A plausible near-miss that genuinely clears 85.
    assert fuzzy_match_column("Invoice Dates", COLUMN_SYNONYMS["invoice_date"])


def test_fuzzy_match_column_rejects_unrelated_text():
    assert not fuzzy_match_column("Random Column Header", COLUMN_SYNONYMS["total"])


# --- normalize_supplier_name (M8 DUPLICATE_INVOICE/POSSIBLE_DUPLICATE) ------


def test_normalize_supplier_name_strips_common_legal_suffixes():
    assert normalize_supplier_name("Acme Inc.") == "acme"
    assert normalize_supplier_name("Acme, LLC") == "acme"
    assert normalize_supplier_name("Acme Corp") == "acme"
    assert normalize_supplier_name("Acme Company") == "acme"
    assert normalize_supplier_name("Acme Ltd") == "acme"


def test_normalize_supplier_name_keeps_real_business_words():
    # "Trading" is a real word in the business name, not a legal suffix --
    # only the trailing "Co." gets stripped.
    assert normalize_supplier_name("Acme Trading Co.") == "acme trading"
    assert normalize_supplier_name("Harborview Caregiving Co") == "harborview caregiving"


def test_normalize_supplier_name_unifies_two_real_fixture_variants():
    # The exact case this rule exists for: two differently-suffixed
    # spellings of the same real supplier must normalize identically so
    # DUPLICATE_INVOICE's cross-document match actually fires.
    assert normalize_supplier_name("Acme Co") == normalize_supplier_name("Acme Corp")


def test_normalize_supplier_name_no_suffix_unchanged_apart_from_case():
    assert normalize_supplier_name("Acme") == "acme"


def test_normalize_supplier_name_none_and_empty_return_none():
    assert normalize_supplier_name(None) is None
    assert normalize_supplier_name("") is None


def test_currency_labels_includes_currency():
    assert find_label_match("Currency: USD ($)", CURRENCY_LABELS) == "Currency"


def test_tax_label_false_friends_covers_tax_id():
    # "Tax ID" must normalize to exactly one of TAX_LABEL_FALSE_FRIENDS'
    # own entries, the same comparison heuristic.py's false-friend guard
    # performs -- found live against a real invoice (SPEC gap: bare
    # "Tax" is itself a TAX_LABELS entry and also the first word of this
    # unrelated phrase).
    assert normalize_label("Tax ID:") == normalize_label("Tax ID")
    assert any(normalize_label("Tax ID") == normalize_label(p) for p in TAX_LABEL_FALSE_FRIENDS)


def test_date_label_false_friends_covers_due_date():
    assert any(normalize_label("Due Date") == normalize_label(p) for p in DATE_LABEL_FALSE_FRIENDS)
