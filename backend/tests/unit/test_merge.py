"""Unit tests for extraction/merge.py (SPEC §6.5). The two-stage
(heuristic + LLM) branches are exercised here with constructed fake LLM
payloads, ahead of M6 actually wiring a real LLM call in -- see this
module's own docstring for why that's a deliberate, documented exception
to "ship only what's exercised by the real pipeline."
"""

from app.constants import REQUIRED_INVOICE_FIELDS
from app.services.extraction.grounding import VerifiedField
from app.services.extraction.merge import merge_fields


def _grounded(value: str, page: int = 1, match_score: float = 100.0, source_quality: float = 1.0):
    return VerifiedField(
        value=value,
        evidence=value,
        page=page,
        bbox=(0.1, 0.1, 0.2, 0.2),
        match_score=match_score,
        source_quality=source_quality,
        rejected=False,
    )


def _ungrounded(proposed: str):
    return VerifiedField(
        value=None,
        evidence=None,
        page=None,
        bbox=None,
        match_score=0.0,
        source_quality=1.0,
        rejected=True,
        proposed=proposed,
    )


def _absent():
    return VerifiedField(
        value=None, evidence=None, page=None, bbox=None, match_score=0.0, source_quality=1.0, rejected=False
    )


def _all_fields(overrides: dict) -> dict:
    base = {
        "invoice_number": _absent(),
        "invoice_date": _absent(),
        "supplier_name": _absent(),
        "customer_name": _absent(),
        "currency": _absent(),
        "subtotal": _absent(),
        "tax": _absent(),
        "total": _absent(),
    }
    base.update(overrides)
    return base


def _all_methods(overrides: dict) -> dict:
    base = {name: None for name in _all_fields({})}
    base.update(overrides)
    return base


def test_single_stage_grounded_value_is_used():
    fields = _all_fields({"total": _grounded("482.50")})
    methods = _all_methods({"total": "label_anchored"})
    result = merge_fields(fields, methods, None)
    assert result.fields["total"].value == "482.50"
    assert result.fields["total"].method == "HEURISTIC"
    assert result.fields["total"].status == "ok"


def test_single_stage_ungrounded_flows_through_as_null_with_proposed():
    fields = _all_fields({"total": _ungrounded("999.99")})
    methods = _all_methods({"total": "label_anchored"})
    result = merge_fields(fields, methods, None)
    assert result.fields["total"].value is None
    assert result.fields["total"].status == "rejected_ungrounded"
    assert result.fields["total"].proposed == "999.99"
    assert "UNGROUNDED_VALUE" in result.warnings


def test_both_stages_equal_produces_hybrid():
    fields = _all_fields({"total": _grounded("482.50")})
    methods = _all_methods({"total": "label_anchored"})
    llm_fields = _all_fields({"total": _grounded("482.50")})
    result = merge_fields(fields, methods, llm_fields)
    assert result.fields["total"].method == "HYBRID"
    assert result.fields["total"].value == "482.50"


def test_both_stages_different_higher_confidence_wins_with_conflict_warning():
    fields = _all_fields({"total": _grounded("482.50", match_score=100.0)})
    methods = _all_methods({"total": "label_anchored"})
    llm_fields = _all_fields({"total": _grounded("999.00", match_score=100.0)})
    result = merge_fields(fields, methods, llm_fields)
    assert "FIELD_CONFLICT" in result.warnings
    # label_anchored prior (0.95) beats llm prior (0.90) at equal match/source quality.
    assert result.fields["total"].value == "482.50"
    assert result.fields["total"].conflict_values == ("482.50", "999.00")


def test_overall_confidence_is_min_of_exactly_the_four_required_fields():
    fields = _all_fields(
        {
            "invoice_number": _grounded("INV-1001"),
            "invoice_date": _grounded("2026-08-28"),
            "supplier_name": _grounded("Acme Corp"),
            "total": _grounded("482.50"),
            # A fifth, low-confidence optional field must not drag overall_confidence down.
            "tax": _grounded("1.00", match_score=1.0),
        }
    )
    methods = _all_methods(
        {
            "invoice_number": "label_anchored",
            "invoice_date": "label_anchored",
            "supplier_name": "positional",
            "total": "label_anchored",
            "tax": "label_anchored",
        }
    )
    result = merge_fields(fields, methods, None)
    required_confidences = [result.fields[name].confidence for name in REQUIRED_INVOICE_FIELDS]
    assert result.overall_confidence == min(required_confidences)
    # The low-confidence "tax" field's near-zero confidence must not have won the min().
    assert result.overall_confidence != result.fields["tax"].confidence


def test_llm_only_grounded_is_used_when_heuristic_found_nothing():
    fields = _all_fields({"total": _absent()})
    methods = _all_methods({})
    llm_fields = _all_fields({"total": _grounded("482.50")})
    result = merge_fields(fields, methods, llm_fields)
    assert result.fields["total"].value == "482.50"
    assert result.fields["total"].method == "LLM"


def test_both_stages_ungrounded_is_rejected():
    fields = _all_fields({"total": _ungrounded("111.11")})
    methods = _all_methods({"total": "label_anchored"})
    llm_fields = _all_fields({"total": _ungrounded("222.22")})
    result = merge_fields(fields, methods, llm_fields)
    assert result.fields["total"].value is None
    assert result.fields["total"].status == "rejected_ungrounded"
