"""Unit tests for extraction/llm.py's should_call_llm gate (SPEC §6.3).
Pure function tests -- no network, no mocked LLM client needed here.
"""

from app.config import Settings
from app.services.extraction.grounding import VerifiedField
from app.services.extraction.heuristic import HeuristicResult
from app.services.extraction.llm import should_call_llm
from app.services.extraction.schemas import Field, InvoiceExtraction, LineItemOut


def _field(value):
    return Field(value=value, evidence=value, page=1)


def _make_extraction(
    invoice_number="INV-1001",
    invoice_date="2026-03-04",
    supplier_name="Acme Corp",
    total="100.00",
    line_items=None,
):
    return InvoiceExtraction(
        invoice_number=_field(invoice_number),
        invoice_date=_field(invoice_date),
        supplier_name=_field(supplier_name),
        customer_name=_field("Some Customer"),
        currency=_field("USD"),
        subtotal=_field("90.00"),
        tax=_field("10.00"),
        total=_field(total),
        line_items=line_items if line_items is not None else [_line_item()],
    )


def _line_item(quantity="2", unit_price="45.00", line_total="90.00"):
    return LineItemOut(
        description="Widget",
        quantity=quantity,
        unit_price=unit_price,
        line_total=line_total,
        evidence_row="x",
        page=1,
    )


def _verified(value, match_score=100.0):
    return VerifiedField(
        value=value,
        evidence=value,
        page=1,
        bbox=(0.1, 0.1, 0.2, 0.2),
        match_score=match_score,
        source_quality=1.0,
        rejected=False,
    )


def _all_fields_verified(overrides=None, match_score=100.0):
    base = {
        "invoice_number": _verified("INV-1001", match_score),
        "invoice_date": _verified("2026-03-04", match_score),
        "supplier_name": _verified("Acme Corp", match_score),
        "customer_name": _verified("Some Customer", match_score),
        "currency": _verified("USD", match_score),
        "subtotal": _verified("90.00", match_score),
        "tax": _verified("10.00", match_score),
        "total": _verified("100.00", match_score),
    }
    if overrides:
        base.update(overrides)
    return base


def _heuristic_result(extraction=None, field_methods=None):
    return HeuristicResult(
        extraction=extraction or _make_extraction(),
        field_methods=field_methods or {name: "label_anchored" for name in ("invoice_number", "total")},
    )


def test_llm_provider_none_never_calls_regardless_of_other_conditions():
    settings = Settings(llm_provider="none")
    heuristic_result = _heuristic_result()
    verified = _all_fields_verified(overrides={"total": _verified(None)})
    assert should_call_llm(settings, heuristic_result, verified) is False


def test_closes_gate_when_everything_is_good():
    settings = Settings(llm_provider="ollama")
    heuristic_result = _heuristic_result()
    verified = _all_fields_verified()
    assert should_call_llm(settings, heuristic_result, verified) is False


def test_opens_gate_on_missing_required_field():
    settings = Settings(llm_provider="ollama")
    heuristic_result = _heuristic_result()
    verified = _all_fields_verified(overrides={"total": _verified(None)})
    assert should_call_llm(settings, heuristic_result, verified) is True


def test_opens_gate_on_low_confidence_field():
    settings = Settings(llm_provider="ollama")
    heuristic_result = _heuristic_result()
    verified = _all_fields_verified(overrides={"total": _verified("100.00", match_score=50.0)})
    assert should_call_llm(settings, heuristic_result, verified) is True


def test_opens_gate_on_empty_line_items():
    settings = Settings(llm_provider="ollama")
    heuristic_result = _heuristic_result(extraction=_make_extraction(line_items=[]))
    verified = _all_fields_verified()
    assert should_call_llm(settings, heuristic_result, verified) is True


def test_opens_gate_on_line_math_mismatch():
    settings = Settings(llm_provider="ollama")
    bad_item = _line_item(quantity="2", unit_price="45.00", line_total="999.00")
    heuristic_result = _heuristic_result(extraction=_make_extraction(line_items=[bad_item]))
    verified = _all_fields_verified()
    assert should_call_llm(settings, heuristic_result, verified) is True


def test_line_math_within_tolerance_does_not_open_gate():
    settings = Settings(llm_provider="ollama")
    # 2 * 45.00 = 90.00, rounding to cents matches line_total exactly.
    close_item = _line_item(quantity="2", unit_price="45.005", line_total="90.01")
    heuristic_result = _heuristic_result(extraction=_make_extraction(line_items=[close_item]))
    verified = _all_fields_verified()
    assert should_call_llm(settings, heuristic_result, verified) is False
