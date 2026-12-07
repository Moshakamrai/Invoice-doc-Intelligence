"""Unit tests for extraction/llm.py's extract_with_llm: strict-mode ->
JSON-mode -> repair-retry cascade, and tenacity retry on transient
errors. Mocked openai client -- no real network call.
"""

from dataclasses import dataclass
from unittest.mock import MagicMock, patch

import httpx
import openai

from app.config import Settings
from app.services.extraction.heuristic import HeuristicResult
from app.services.extraction.llm import (
    _CHARS_PER_TOKEN_ESTIMATE,
    _build_header_mapping_prompt_input,
    extract_with_llm,
    map_headers_with_llm,
)
from app.services.extraction.schemas import Field, HeaderMapping, InvoiceExtraction


@dataclass
class FakePage:
    page_number: int
    raw_text: str


VALID_PAYLOAD = (
    '{"invoice_number": {"value": "INV-1001", "evidence": "INV-1001", "page": 1}, '
    '"invoice_date": {"value": "2026-03-04", "evidence": "03/04/2026", "page": 1}, '
    '"supplier_name": {"value": "Acme Corp", "evidence": "Acme Corp", "page": 1}, '
    '"customer_name": {"value": null, "evidence": null, "page": null}, '
    '"currency": {"value": "USD", "evidence": "USD", "page": 1}, '
    '"subtotal": {"value": "90.00", "evidence": "90.00", "page": 1}, '
    '"tax": {"value": "10.00", "evidence": "10.00", "page": 1}, '
    '"total": {"value": "100.00", "evidence": "100.00", "page": 1}, '
    '"line_items": []}'
)


def _settings():
    return Settings(llm_provider="ollama", llm_base_url="http://fake", llm_model="fake-model")


def _heuristic_result():
    field = Field(value=None, evidence=None, page=None)
    extraction = InvoiceExtraction(
        invoice_number=field,
        invoice_date=field,
        supplier_name=field,
        customer_name=field,
        currency=field,
        subtotal=field,
        tax=field,
        total=field,
        line_items=[],
    )
    return HeuristicResult(extraction=extraction, field_methods={})


def _fake_response(content: str, prompt_tokens=50, completion_tokens=20):
    message = MagicMock()
    message.content = content
    choice = MagicMock()
    choice.message = message
    usage = MagicMock()
    usage.prompt_tokens = prompt_tokens
    usage.completion_tokens = completion_tokens
    response = MagicMock()
    response.choices = [choice]
    response.usage = usage
    return response


def _rate_limit_error():
    resp = httpx.Response(status_code=429, request=httpx.Request("POST", "http://fake"))
    return openai.RateLimitError(message="rate limited", response=resp, body=None)


@patch("openai.resources.chat.completions.Completions.create")
def test_valid_strict_mode_json_succeeds_on_first_try(mock_create):
    mock_create.return_value = _fake_response(VALID_PAYLOAD)
    outcome = extract_with_llm([FakePage(1, "some text")], _heuristic_result(), _settings())
    assert outcome.status == "OK"
    assert outcome.extraction.invoice_number.value == "INV-1001"
    assert outcome.input_tokens == 50
    assert outcome.output_tokens == 20
    assert mock_create.call_count == 1


@patch("openai.resources.chat.completions.Completions.create")
def test_invalid_json_mode_output_succeeds_on_repair_retry(mock_create):
    mock_create.side_effect = [
        _fake_response("not valid json at all"),  # strict attempt fails to parse
        _fake_response("{\"garbage\": true}"),  # first json-mode attempt fails validation
        _fake_response(VALID_PAYLOAD),  # repair retry succeeds
    ]
    outcome = extract_with_llm([FakePage(1, "some text")], _heuristic_result(), _settings())
    assert outcome.status == "OK"
    assert outcome.extraction.invoice_number.value == "INV-1001"
    assert mock_create.call_count == 3
    # The repair retry's prompt must include the prior validation error.
    repair_call_messages = mock_create.call_args_list[2].kwargs["messages"]
    user_message = repair_call_messages[-1]["content"]
    assert "previous response was invalid" in user_message.lower()


@patch("openai.resources.chat.completions.Completions.create")
def test_invalid_on_all_three_attempts_returns_invalid_output_status(mock_create):
    mock_create.side_effect = [
        _fake_response("not json"),
        _fake_response("also not json"),
        _fake_response("still not json"),
    ]
    outcome = extract_with_llm([FakePage(1, "some text")], _heuristic_result(), _settings())
    assert outcome.status == "INVALID_OUTPUT"
    assert outcome.extraction is None
    assert outcome.error is not None


@patch("openai.resources.chat.completions.Completions.create")
def test_rate_limit_on_first_attempt_retried_and_succeeds(mock_create):
    mock_create.side_effect = [_rate_limit_error(), _fake_response(VALID_PAYLOAD)]
    outcome = extract_with_llm([FakePage(1, "some text")], _heuristic_result(), _settings())
    assert outcome.status == "OK"
    assert mock_create.call_count == 2


@patch("openai.resources.chat.completions.Completions.create")
def test_non_retryable_error_returns_error_status_immediately(mock_create):
    resp = httpx.Response(status_code=400, request=httpx.Request("POST", "http://fake"))
    mock_create.side_effect = openai.BadRequestError(message="bad request", response=resp, body=None)
    outcome = extract_with_llm([FakePage(1, "some text")], _heuristic_result(), _settings())
    assert outcome.status == "ERROR"
    assert outcome.extraction is None
    assert mock_create.call_count == 1


# --- map_headers_with_llm / generic _run_cascade (M7) ---
#
# Proves the SAME cascade function (_run_cascade) that extract_with_llm uses
# above also works correctly end-to-end for a completely different Pydantic
# response model (HeaderMapping), not just InvoiceExtraction -- the whole
# point of the refactor was one cascade, not two near-identical copies.

VALID_HEADER_MAPPING_PAYLOAD = (
    '{"invoice_number": "Invoice Number", "invoice_date": "Invoice Date", '
    '"supplier_name": "Supplier", "customer_name": "Customer", "currency": null, '
    '"subtotal": "Subtotal", "tax": "Tax", "total": "Total", '
    '"description": null, "quantity": null, "unit_price": null, "line_total": null}'
)

HEADER_ROW = ["Invoice Number", "Invoice Date", "Supplier", "Customer", "Subtotal", "Tax", "Total"]
SAMPLE_ROWS = [["INV-1001", "2026-10-19", "Acme Co", "Beta Inc", "90.00", "10.00", "100.00"]]


@patch("openai.resources.chat.completions.Completions.create")
def test_map_headers_with_llm_succeeds_on_first_try(mock_create):
    mock_create.return_value = _fake_response(VALID_HEADER_MAPPING_PAYLOAD)
    outcome = map_headers_with_llm(HEADER_ROW, SAMPLE_ROWS, _settings())
    assert outcome.status == "OK"
    assert isinstance(outcome.extraction, HeaderMapping)
    assert outcome.extraction.invoice_number == "Invoice Number"
    assert outcome.extraction.description is None
    assert mock_create.call_count == 1


@patch("openai.resources.chat.completions.Completions.create")
def test_map_headers_with_llm_falls_back_to_repair_retry(mock_create):
    mock_create.side_effect = [
        _fake_response("not valid json at all"),
        _fake_response('{"garbage": true}'),
        _fake_response(VALID_HEADER_MAPPING_PAYLOAD),
    ]
    outcome = map_headers_with_llm(HEADER_ROW, SAMPLE_ROWS, _settings())
    assert outcome.status == "OK"
    assert outcome.extraction.supplier_name == "Supplier"
    assert mock_create.call_count == 3


@patch("openai.resources.chat.completions.Completions.create")
def test_map_headers_with_llm_invalid_on_all_attempts_returns_invalid_output_status(mock_create):
    mock_create.side_effect = [
        _fake_response("not json"),
        _fake_response("also not json"),
        _fake_response("still not json"),
    ]
    outcome = map_headers_with_llm(HEADER_ROW, SAMPLE_ROWS, _settings())
    assert outcome.status == "INVALID_OUTPUT"
    assert outcome.extraction is None


def test_header_mapping_prompt_input_stays_well_under_500_tokens():
    sample_rows = [
        ["INV-1001", "2026-10-19", "Acme Co", "Beta Inc", "90.00", "10.00", "100.00"],
        ["INV-1002", "2026-10-20", "Acme Co", "Gamma LLC", "190.00", "19.00", "209.00"],
        ["INV-1003", "2026-10-21", "Acme Co", "Delta Corp", "50.00", "5.00", "55.00"],
        ["INV-1004", "2026-10-22", "Acme Co", "Epsilon", "75.00", "7.50", "82.50"],
    ]
    prompt_input = _build_header_mapping_prompt_input(HEADER_ROW, sample_rows)
    # Only the first 3 sample rows are included, never all 4.
    assert prompt_input.count("Sample row:") == 3
    estimated_tokens = len(prompt_input) / _CHARS_PER_TOKEN_ESTIMATE
    assert estimated_tokens < 500
