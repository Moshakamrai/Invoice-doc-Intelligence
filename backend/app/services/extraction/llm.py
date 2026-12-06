"""LLM extractor (SPEC §6.3) -- Stage B, only called when the heuristic
stage genuinely needs help. Grounding (extraction/grounding.py) runs on
this stage's output exactly the same way it runs on the heuristic
stage's output, since SPEC §6.4 applies "for every field from any
stage" -- a local 7-8B model is exactly the kind of weaker model most
likely to need the anti-hallucination gate, not an exception to it.
"""

import json
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TypeVar

import openai
import structlog
from pydantic import BaseModel, ValidationError
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_random_exponential

from app.config import Settings
from app.constants import REQUIRED_INVOICE_FIELDS
from app.services.extraction.grounding import VerifiedField
from app.services.extraction.heuristic import HeuristicResult
from app.services.extraction.schemas import HeaderMapping, InvoiceExtraction

logger = structlog.get_logger()

ResponseModelT = TypeVar("ResponseModelT", bound=BaseModel)

PROMPT_VERSION = "v1"
HEADER_MAPPING_PROMPT_VERSION = "v1"
_PROMPT_PATH = Path(__file__).parent.parent.parent / "prompts" / "extract_invoice_v1.md"
_HEADER_MAPPING_PROMPT_PATH = Path(__file__).parent.parent.parent / "prompts" / "map_headers_v1.md"

# SPEC §8's own tolerance for line-item math, reused here since M8's real
# validator doesn't exist yet -- narrow enough to build correctly now,
# with M8 reusing this rather than reimplementing it.
_LINE_MATH_TOLERANCE = Decimal("0.01")
_LOW_CONFIDENCE_THRESHOLD = 0.85

# Conservative, documented chars-per-token approximation -- avoids adding
# a tokenizer dependency (tiktoken) for a single truncation cutoff. English
# invoice text averages well under 4 chars/token, so this errs toward
# truncating slightly early rather than overshooting the real cap.
_CHARS_PER_TOKEN_ESTIMATE = 3.5


@dataclass
class LlmExtractionOutcome:
    extraction: InvoiceExtraction | None
    input_tokens: int
    output_tokens: int
    latency_ms: int
    status: str  # "OK" | "ERROR" | "INVALID_OUTPUT"
    error: str | None = None


def _line_math_fails(heuristic_result: HeuristicResult) -> bool:
    for item in heuristic_result.extraction.line_items:
        if item.quantity is None or item.unit_price is None or item.line_total is None:
            continue
        try:
            qty = Decimal(item.quantity)
            unit_price = Decimal(item.unit_price)
            line_total = Decimal(item.line_total)
        except InvalidOperation:
            continue
        if abs(qty * unit_price - line_total) > _LINE_MATH_TOLERANCE:
            return True
    return False


def should_call_llm(
    settings: Settings, heuristic_result: HeuristicResult, verified_fields: dict[str, VerifiedField]
) -> bool:
    """SPEC §6.3's gate: called when LLM_PROVIDER != none AND any of a
    required field missing, any field confidence < 0.85, line items not
    parsed, or line math fails. `verified_fields` are the heuristic
    stage's already-grounded results (post extraction/grounding.py)."""
    if settings.llm_provider == "none":
        return False

    for field_name in REQUIRED_INVOICE_FIELDS:
        verified = verified_fields.get(field_name)
        if verified is None or verified.value is None:
            return True

    for verified in verified_fields.values():
        # match_score is 0..100; source_quality and the eventual
        # method_prior are applied by merge.py, but the gate only needs a
        # cheap proxy -- a low grounding match score alone is already a
        # strong "this needs help" signal.
        if verified.value is not None and (verified.match_score / 100.0) < _LOW_CONFIDENCE_THRESHOLD:
            return True

    if not heuristic_result.extraction.line_items:
        return True

    return _line_math_fails(heuristic_result)


def build_prompt_input(pages: list, max_tokens: int) -> str:
    """Concatenates each page's raw_text with a [[PAGE n]] marker in
    reading order (SPEC §6.3), truncated in-order to max_tokens (approx,
    via a conservative chars-per-token estimate -- no tokenizer
    dependency added for a single cutoff). Logs a structured warning on
    actual truncation rather than silently dropping content."""
    max_chars = int(max_tokens * _CHARS_PER_TOKEN_ESTIMATE)
    parts: list[str] = []
    total_chars = 0
    truncated = False

    for page in pages:
        marker = f"[[PAGE {page.page_number}]]"
        text = page.raw_text or ""
        segment = f"{marker}\n{text}"
        if total_chars + len(segment) > max_chars:
            remaining = max_chars - total_chars
            if remaining > len(marker):
                parts.append(segment[:remaining])
            truncated = True
            break
        parts.append(segment)
        total_chars += len(segment)

    if truncated:
        logger.warning(
            "llm_prompt_truncated", max_tokens=max_tokens, total_pages=len(pages), kept_chars=total_chars
        )

    return "\n\n".join(parts)


def _strict_json_schema(response_model: type[BaseModel], schema_name: str) -> dict:
    schema = response_model.model_json_schema()
    for definition in schema.get("$defs", {}).values():
        definition["additionalProperties"] = False
    schema["additionalProperties"] = False
    return {"name": schema_name, "strict": True, "schema": schema}


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, openai.RateLimitError):
        return True
    if isinstance(exc, openai.APIStatusError):
        return exc.status_code >= 500
    return isinstance(exc, (openai.APIConnectionError, openai.APITimeoutError))


def _read_prompt(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _system_prompt() -> str:
    return _read_prompt(_PROMPT_PATH)


def _call_llm_strict(
    client: openai.OpenAI,
    model: str,
    system_prompt: str,
    user_input: str,
    response_model: type[BaseModel],
    schema_name: str,
):
    return client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_input},
        ],
        response_format={
            "type": "json_schema",
            "json_schema": _strict_json_schema(response_model, schema_name),
        },
    )


def _call_llm_json_mode(
    client: openai.OpenAI, model: str, system_prompt: str, user_input: str, prior_error: str | None
):
    user_content = user_input
    if prior_error:
        user_content = (
            f"{user_input}\n\n---\nYour previous response was invalid: {prior_error}\n"
            "Respond again with ONLY a valid JSON object matching the required shape."
        )
    return client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        response_format={"type": "json_object"},
    )


@dataclass
class _AttemptResult:
    extraction: ResponseModelT | None
    input_tokens: int
    output_tokens: int
    parse_error: str | None  # set when the call succeeded but output didn't validate


def _attempt[T: BaseModel](
    call, response_model: type[T]
) -> tuple[_AttemptResult | None, openai.OpenAIError | None]:
    """Runs one LLM call attempt (already wrapped in tenacity retry by the
    caller). Returns (result, None) once the call itself succeeds
    (result.parse_error set if the content didn't validate), or
    (None, exc) if the call failed even after retries -- the caller
    switches on which element is None rather than catching exceptions."""
    try:
        response = call()
    except openai.OpenAIError as exc:
        return None, exc

    usage = response.usage
    input_tokens = usage.prompt_tokens if usage else 0
    output_tokens = usage.completion_tokens if usage else 0
    content = response.choices[0].message.content
    try:
        extraction = response_model.model_validate_json(content)
        return _AttemptResult(extraction, input_tokens, output_tokens, None), None
    except (ValidationError, json.JSONDecodeError) as exc:
        return _AttemptResult(None, input_tokens, output_tokens, str(exc)), None


def _run_cascade[T: BaseModel](
    client: openai.OpenAI,
    model: str,
    system_prompt: str,
    user_input: str,
    response_model: type[T],
    schema_name: str,
) -> LlmExtractionOutcome:
    """Tries strict structured-output mode first, falling back to JSON mode
    plus exactly one repair retry (the validation error from the prior
    attempt appended to the next prompt) on invalid output -- SPEC §6.3's
    required fallback. Verified live against this project's actual
    Ollama/model combo that this path is genuinely exercised: a "strict"
    request was accepted (200 OK) but returned content that didn't match
    the schema's intent, not just a hypothetical the fallback defends
    against on paper. Generic over `response_model` so both invoice
    extraction and header mapping share this exact cascade instead of two
    copies that could drift.
    """
    retrying = retry(
        retry=retry_if_exception(_is_retryable),
        wait=wait_random_exponential(multiplier=1, max=20),
        stop=stop_after_attempt(3),
        reraise=True,
    )

    def elapsed_ms() -> int:
        return int((time.monotonic() - start) * 1000)

    def ok_outcome(result: _AttemptResult) -> LlmExtractionOutcome:
        return LlmExtractionOutcome(
            extraction=result.extraction,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            latency_ms=elapsed_ms(),
            status="OK",
        )

    def error_outcome(exc: openai.OpenAIError) -> LlmExtractionOutcome:
        logger.warning("llm_call_failed", error=str(exc))
        return LlmExtractionOutcome(
            extraction=None,
            input_tokens=0,
            output_tokens=0,
            latency_ms=elapsed_ms(),
            status="ERROR",
            error=str(exc),
        )

    start = time.monotonic()
    attempts = [
        lambda: _call_llm_strict(client, model, system_prompt, user_input, response_model, schema_name),
        lambda: _call_llm_json_mode(client, model, system_prompt, user_input, None),
    ]

    last_parse_error: str | None = None
    for call in attempts:
        result, call_error = _attempt(retrying(call), response_model)
        if call_error is not None:
            return error_outcome(call_error)
        if result.extraction is not None:
            return ok_outcome(result)
        last_parse_error = result.parse_error

    # Both the strict attempt and the first JSON-mode attempt produced
    # invalid output -- one repair retry with the validation error
    # included, per SPEC §6.3. Verified live against this project's
    # actual Ollama/model combo that this path is genuinely exercised.
    def repair_call():
        return _call_llm_json_mode(client, model, system_prompt, user_input, last_parse_error)

    result, call_error = _attempt(retrying(repair_call), response_model)
    if call_error is not None:
        return error_outcome(call_error)
    if result.extraction is not None:
        return ok_outcome(result)

    logger.warning(
        "llm_invalid_output_after_repair", first_error=last_parse_error, repair_error=result.parse_error
    )
    return LlmExtractionOutcome(
        extraction=None,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        latency_ms=elapsed_ms(),
        status="INVALID_OUTPUT",
        error=result.parse_error,
    )


def _build_llm_client(settings: Settings) -> openai.OpenAI:
    return openai.OpenAI(
        base_url=settings.llm_base_url,
        # openai==3.65.0 raises at construction time if api_key resolves
        # falsy (verified live: it enforces non-empty credentials by
        # default even though the constructor's type hint allows None).
        # Ollama's OpenAI-compatible endpoint ignores the key entirely,
        # so any non-empty placeholder satisfies the SDK without being a
        # real secret.
        api_key=settings.llm_api_key or "not-required-by-this-provider",
        timeout=settings.llm_request_timeout_s,
    )


def extract_with_llm(
    pages: list, heuristic_result: HeuristicResult, settings: Settings
) -> LlmExtractionOutcome:
    """Calls the configured LLM provider to extract invoice fields from
    one segment's text. Does NOT call grounding.verify_field itself --
    the caller (extract_invoice) does, so there's exactly one call site
    for the grounding verifier on header fields."""
    client = _build_llm_client(settings)
    system_prompt = _system_prompt()
    user_input = build_prompt_input(pages, settings.max_llm_input_tokens)
    return _run_cascade(
        client, settings.llm_model, system_prompt, user_input, InvoiceExtraction, "invoice_extraction"
    )


_MAX_HEADER_MAPPING_SAMPLE_ROWS = 3


def _build_header_mapping_prompt_input(header_row: list[str], sample_rows: list[list]) -> str:
    """Header row + up to 3 sample rows, SPEC's own "<500 tokens" framing --
    small enough that no truncation logic is needed at this size."""
    lines = [f"Header row: {header_row!r}"]
    for row in sample_rows[:_MAX_HEADER_MAPPING_SAMPLE_ROWS]:
        lines.append(f"Sample row: {row!r}")
    return "\n".join(lines)


def map_headers_with_llm(
    header_row: list[str], sample_rows: list[list], settings: Settings
) -> LlmExtractionOutcome:
    """SPEC §7's LLM column-mapping fallback: maps a spreadsheet's header
    row cells to the fixed target field names, used only when the
    synonym+rapidfuzz mapping (extraction/labels.py) leaves required
    columns unmapped. Reuses extract_with_llm's exact cascade via
    _run_cascade rather than a second hand-rolled retry/fallback copy."""
    client = _build_llm_client(settings)
    system_prompt = _read_prompt(_HEADER_MAPPING_PROMPT_PATH)
    user_input = _build_header_mapping_prompt_input(header_row, sample_rows)
    return _run_cascade(
        client, settings.llm_model, system_prompt, user_input, HeaderMapping, "header_mapping"
    )
