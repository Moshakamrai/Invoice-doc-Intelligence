"""Merge and confidence (SPEC §6.5). M5 has only one extraction stage
(heuristic) -- `llm` is a real, exercised `None` path here, not a
hypothetical: M5's own extraction task always calls merge_fields with
llm=None. The two-stage branches below (both grounded+equal -> HYBRID;
both grounded+different -> higher confidence wins + FIELD_CONFLICT) are
implemented and unit-tested now with constructed fake LLM payloads, but
are not reachable from the real pipeline until M6 wires an actual LLM
call in -- getting field_metadata's shape right once now is cheaper than
reshaping already-persisted rows later.
"""

from dataclasses import dataclass

from rapidfuzz import fuzz

from app.constants import METHOD_PRIORS, REQUIRED_INVOICE_FIELDS
from app.services.extraction.grounding import VerifiedField

METHOD_HEURISTIC = "HEURISTIC"
METHOD_LLM = "LLM"
METHOD_HYBRID = "HYBRID"

STATUS_OK = "ok"
STATUS_REJECTED_UNGROUNDED = "rejected_ungrounded"

# How close two grounded values from different stages must be to count
# as "equal" for the HYBRID branch, rather than a genuine conflict.
_EQUAL_VALUE_FUZZY_THRESHOLD = 95.0


@dataclass
class MergedField:
    value: str | None
    confidence: float
    method: str | None  # HEURISTIC, LLM, or HYBRID; None if ungrounded with nothing to report
    page: int | None
    bbox: tuple[float, float, float, float] | None
    evidence: str | None
    status: str
    proposed: str | None = None
    conflict_values: tuple[str, str] | None = None  # (heuristic_value, llm_value) when FIELD_CONFLICT


@dataclass
class MergeResult:
    fields: dict[str, MergedField]
    overall_confidence: float
    warnings: list[str]  # rule codes: UNGROUNDED_VALUE, FIELD_CONFLICT


def _values_equal(a: str, b: str) -> bool:
    if a == b:
        return True
    return fuzz.ratio(a, b) >= _EQUAL_VALUE_FUZZY_THRESHOLD


def _field_confidence(method: str, verified: VerifiedField) -> float:
    method_prior = METHOD_PRIORS.get(method, 0.0)
    match_score = verified.match_score / 100.0
    return method_prior * match_score * verified.source_quality


def _merge_single_field(
    field_name: str,
    heuristic_verified: VerifiedField,
    heuristic_method: str | None,
    warnings: list[str],
) -> MergedField:
    """M5's real path: only the heuristic stage exists. A grounded value
    is used outright; an ungrounded one is nulled with rejection metadata
    (SPEC §6.4's own output shape)."""
    if heuristic_verified.rejected:
        warnings.append("UNGROUNDED_VALUE")
        return MergedField(
            value=None,
            confidence=0.0,
            method=None,
            page=None,
            bbox=None,
            evidence=None,
            status=STATUS_REJECTED_UNGROUNDED,
            proposed=heuristic_verified.proposed,
        )
    if heuristic_verified.value is None:
        # Nothing was ever proposed for this field -- not a rejection, just absent.
        return MergedField(
            value=None, confidence=0.0, method=None, page=None, bbox=None, evidence=None, status=STATUS_OK
        )

    confidence = _field_confidence(heuristic_method or "positional", heuristic_verified)
    return MergedField(
        value=heuristic_verified.value,
        confidence=confidence,
        method=METHOD_HEURISTIC,
        page=heuristic_verified.page,
        bbox=heuristic_verified.bbox,
        evidence=heuristic_verified.evidence,
        status=STATUS_OK,
    )


def _merge_two_stage_field(
    field_name: str,
    heuristic_verified: VerifiedField,
    heuristic_method: str | None,
    llm_verified: VerifiedField,
    warnings: list[str],
) -> MergedField:
    """SPEC §6.5's two-stage branches. Unit-tested with constructed fake
    LLM payloads; not reachable from the real pipeline until M6."""
    heuristic_ok = not heuristic_verified.rejected and heuristic_verified.value is not None
    llm_ok = not llm_verified.rejected and llm_verified.value is not None

    if heuristic_ok and not llm_ok:
        return _merge_single_field(field_name, heuristic_verified, heuristic_method, warnings)
    if llm_ok and not heuristic_ok:
        confidence = _field_confidence("llm", llm_verified)
        return MergedField(
            value=llm_verified.value,
            confidence=confidence,
            method=METHOD_LLM,
            page=llm_verified.page,
            bbox=llm_verified.bbox,
            evidence=llm_verified.evidence,
            status=STATUS_OK,
        )
    if not heuristic_ok and not llm_ok:
        if heuristic_verified.rejected or llm_verified.rejected:
            warnings.append("UNGROUNDED_VALUE")
        proposed = heuristic_verified.proposed or llm_verified.proposed
        return MergedField(
            value=None,
            confidence=0.0,
            method=None,
            page=None,
            bbox=None,
            evidence=None,
            status=STATUS_REJECTED_UNGROUNDED if proposed else STATUS_OK,
            proposed=proposed,
        )

    # Both grounded.
    heuristic_confidence = _field_confidence(heuristic_method or "positional", heuristic_verified)
    llm_confidence = _field_confidence("llm", llm_verified)

    if _values_equal(heuristic_verified.value, llm_verified.value):
        best = heuristic_verified if heuristic_confidence >= llm_confidence else llm_verified
        best_confidence = max(heuristic_confidence, llm_confidence)
        return MergedField(
            value=best.value,
            confidence=best_confidence,
            method=METHOD_HYBRID,
            page=best.page,
            bbox=best.bbox,
            evidence=best.evidence,
            status=STATUS_OK,
        )

    warnings.append("FIELD_CONFLICT")
    if heuristic_confidence >= llm_confidence:
        winner, winner_method, winner_confidence = heuristic_verified, METHOD_HEURISTIC, heuristic_confidence
    else:
        winner, winner_method, winner_confidence = llm_verified, METHOD_LLM, llm_confidence
    return MergedField(
        value=winner.value,
        confidence=winner_confidence,
        method=winner_method,
        page=winner.page,
        bbox=winner.bbox,
        evidence=winner.evidence,
        status=STATUS_OK,
        conflict_values=(heuristic_verified.value, llm_verified.value),
    )


def merge_fields(
    heuristic_fields: dict[str, VerifiedField],
    heuristic_methods: dict[str, str | None],
    llm_fields: dict[str, VerifiedField] | None,
) -> MergeResult:
    """`llm_fields=None` is M5's real, exercised path (no second stage
    exists yet). Each dict is keyed by header field name (invoice_number,
    invoice_date, supplier_name, customer_name, currency, subtotal, tax,
    total) -- line items are not part of this merge; they pass through
    from the heuristic stage directly since M5 has no LLM line-item
    extraction to merge against yet.
    """
    warnings: list[str] = []
    merged: dict[str, MergedField] = {}

    for field_name, heuristic_verified in heuristic_fields.items():
        heuristic_method = heuristic_methods.get(field_name)
        if llm_fields is None:
            merged[field_name] = _merge_single_field(
                field_name, heuristic_verified, heuristic_method, warnings
            )
        else:
            merged[field_name] = _merge_two_stage_field(
                field_name, heuristic_verified, heuristic_method, llm_fields[field_name], warnings
            )

    required_confidences = [
        merged[name].confidence for name in REQUIRED_INVOICE_FIELDS if name in merged
    ]
    overall_confidence = min(required_confidences) if required_confidences else 0.0

    return MergeResult(fields=merged, overall_confidence=overall_confidence, warnings=warnings)
