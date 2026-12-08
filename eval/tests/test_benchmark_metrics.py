"""Unit tests for benchmark_metrics.py's pure comparison/scoring logic
(SPEC §17's Metrics section) -- no HTTP, no live stack, just
constructed fixtures.
"""

from eval.benchmark_metrics import (
    FieldAccuracyResult,
    percentile,
    score_cross_verify_discrepancies,
    score_invoice_fields,
    score_line_items,
    score_segmentation_boundaries,
    score_validation_rule,
    values_match,
)


def test_values_match_both_none_is_a_match():
    assert values_match("subtotal", None, None) is True


def test_values_match_one_none_is_not_a_match():
    assert values_match("subtotal", "100.00", None) is False
    assert values_match("supplier_name", None, "Acme") is False


def test_values_match_amount_fields_compare_as_decimal_ignoring_formatting():
    assert values_match("total", "1,234.50", "1234.50") is True
    assert values_match("total", "1234.50", "1234.51") is False


def test_values_match_strings_use_fuzzy_ratio_95_threshold():
    assert values_match("supplier_name", "MedSupply Partners", "MedSupply Partners") is True
    # Single trailing-punctuation difference: ratio is ~97, over threshold.
    assert values_match("supplier_name", "MedSupply Partners", "MedSupply Partners.") is True
    # "MedSuppIy" (capital I for l) scores ~94.4, just under the 95 threshold.
    assert values_match("supplier_name", "MedSupply Partners", "MedSuppIy Partners") is False
    assert values_match("supplier_name", "MedSupply Partners", "Completely Different Co") is False


def test_score_invoice_fields_all_correct_returns_true():
    ground_truth = {
        "invoice_number": "INV-1",
        "invoice_date": "2026-01-01",
        "supplier_name": "Acme",
        "customer_name": "Bob",
        "currency": "USD",
        "subtotal": "100.00",
        "tax": "10.00",
        "total": "110.00",
    }
    result = FieldAccuracyResult()
    assert score_invoice_fields(ground_truth, dict(ground_truth), result) is True
    assert result.accuracy_per_field()["total"] == 1.0


def test_score_invoice_fields_one_wrong_field_returns_false():
    ground_truth = {"invoice_number": "INV-1", "total": "110.00"}
    actual = {"invoice_number": "INV-1", "total": "999.99"}
    result = FieldAccuracyResult()
    assert score_invoice_fields(ground_truth, actual, result) is False
    assert result.accuracy_per_field()["total"] == 0.0
    assert result.accuracy_per_field()["invoice_number"] == 1.0


def test_hallucination_rate_counts_only_ground_truth_null_fields():
    result = FieldAccuracyResult()
    # Field is genuinely null in ground truth but the system proposed a value.
    result.record("customer_name", None, "Invented Co")
    # Field is correctly null on both sides -- not a hallucination opportunity miss.
    result.record("currency", None, None)
    assert result.hallucination_opportunities == 2
    assert result.hallucinations == 1
    assert result.hallucination_rate() == 0.5


def test_hallucination_rate_is_none_when_no_null_fields_seen():
    result = FieldAccuracyResult()
    result.record("total", "100.00", "100.00")
    assert result.hallucination_rate() is None


def test_score_line_items_perfect_match():
    items = [{"description": "Widget", "line_total": "10.00"}]
    pr = score_line_items(items, list(items))
    assert pr.true_positives == 1
    assert pr.false_positives == 0
    assert pr.false_negatives == 0
    assert pr.precision() == 1.0
    assert pr.recall() == 1.0
    assert pr.f1() == 1.0


def test_score_line_items_missing_item_is_a_false_negative():
    expected = [
        {"description": "Widget", "line_total": "10.00"},
        {"description": "Gadget", "line_total": "5.00"},
    ]
    actual = [{"description": "Widget", "line_total": "10.00"}]
    pr = score_line_items(expected, actual)
    assert pr.true_positives == 1
    assert pr.false_negatives == 1
    assert pr.recall() == 0.5


def test_score_line_items_extra_item_is_a_false_positive():
    expected = [{"description": "Widget", "line_total": "10.00"}]
    actual = [
        {"description": "Widget", "line_total": "10.00"},
        {"description": "Hallucinated", "line_total": "99.00"},
    ]
    pr = score_line_items(expected, actual)
    assert pr.true_positives == 1
    assert pr.false_positives == 1
    assert pr.precision() == 0.5


def test_score_validation_rule_true_positive():
    tp, fp, fn = score_validation_rule({"TOTAL_MISMATCH"}, {"TOTAL_MISMATCH"}, "TOTAL_MISMATCH")
    assert (tp, fp, fn) == (True, False, False)


def test_score_validation_rule_false_positive():
    tp, fp, fn = score_validation_rule(set(), {"TOTAL_MISMATCH"}, "TOTAL_MISMATCH")
    assert (tp, fp, fn) == (False, True, False)


def test_score_validation_rule_false_negative():
    tp, fp, fn = score_validation_rule({"TOTAL_MISMATCH"}, set(), "TOTAL_MISMATCH")
    assert (tp, fp, fn) == (False, False, True)


def test_score_segmentation_boundaries_exact_match_required():
    expected = [(1, 1), (2, 3)]
    actual = [(1, 1), (2, 4)]  # one exact match, one off-by-one -- not credited
    pr = score_segmentation_boundaries(expected, actual)
    assert pr.true_positives == 1
    assert pr.false_positives == 1
    assert pr.false_negatives == 1


def test_score_cross_verify_discrepancies_recall_and_false_positives():
    expected = {"INV-1", "INV-2"}
    reported = [
        {"invoice_number": "INV-1"},  # correctly caught
        {"invoice_number": "INV-99"},  # false positive, not a planted discrepancy
    ]
    pr = score_cross_verify_discrepancies(expected, reported)
    assert pr.true_positives == 1
    assert pr.false_negatives == 1  # INV-2 missed
    assert pr.false_positives == 1  # INV-99


def test_percentile_p50_and_p95():
    values = list(range(1, 101))  # 1..100
    assert percentile(values, 50) == 50 or percentile(values, 50) == 51
    assert percentile(values, 95) >= 95


def test_percentile_empty_list_is_none():
    assert percentile([], 50) is None
