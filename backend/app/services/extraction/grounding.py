"""Grounding verifier (SPEC §6.4) -- the anti-hallucination gate. For
every field proposed by any extraction stage: confirm its evidence
really appears in the source text, confirm the proposed value actually
follows from that evidence, locate a bbox, and null anything that fails
either check. CLAUDE.md priority #2: a value with no evidence in the
source is not a value.
"""

import re
from dataclasses import dataclass

from rapidfuzz import fuzz

from app.config import Settings
from app.services.extraction.parsing import parse_amount, parse_date
from app.services.extraction.schemas import Field
from app.services.layout import WordBox

EVIDENCE_EXACT_MATCH = "exact"
EVIDENCE_FUZZY_MATCH = "fuzzy"
EVIDENCE_NOT_FOUND = "not_found"

FUZZY_EVIDENCE_THRESHOLD = 90.0
FUZZY_STRING_VALUE_THRESHOLD = 90.0

AMOUNT_FIELDS = ("subtotal", "tax", "total")
DATE_FIELDS = ("invoice_date",)
_WHITESPACE_RE = re.compile(r"\s+")


@dataclass
class VerifiedField:
    value: str | None  # None if ungrounded
    evidence: str | None
    page: int | None
    bbox: tuple[float, float, float, float] | None
    match_score: float  # 0..100, the grounding similarity score
    source_quality: float  # 1.0 digital; mean OCR confidence of matched tokens otherwise
    rejected: bool
    proposed: str | None = None  # the original value, only set when rejected


def _normalize_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def _find_page(pages: list, page_number: int | None):
    if page_number is None:
        return None
    for page in pages:
        if page.page_number == page_number:
            return page
    return None


def _evidence_match(evidence: str, page_text: str) -> tuple[str, float]:
    normalized_evidence = _normalize_whitespace(evidence)
    normalized_text = _normalize_whitespace(page_text)
    if normalized_evidence and normalized_evidence in normalized_text:
        return EVIDENCE_EXACT_MATCH, 100.0
    score = fuzz.partial_ratio(normalized_evidence, normalized_text)
    if score >= FUZZY_EVIDENCE_THRESHOLD:
        return EVIDENCE_FUZZY_MATCH, score
    return EVIDENCE_NOT_FOUND, score


def _value_follows_from_evidence(
    field_name: str, value: str, evidence: str, date_order: str
) -> tuple[bool, float]:
    """Confirms the proposed value actually matches what the evidence
    says, not just that the evidence exists somewhere in the text."""
    if field_name in AMOUNT_FIELDS:
        evidence_value, _ = parse_amount(evidence)
        # `value` is the same kind of as-printed-in-the-document string as
        # `evidence` (e.g. "4,817.87") -- parse_amount, not a bare
        # Decimal(value), the same way evidence is parsed just above.
        # Found live: a bare Decimal() raises InvalidOperation on any
        # thousands-separator comma, caught by the broad except below and
        # silently rejecting every correctly-extracted amount >= 1000.
        proposed_value, _ = parse_amount(value)
        return (
            evidence_value is not None
            and proposed_value is not None
            and evidence_value == proposed_value,
            100.0,
        )
    if field_name in DATE_FIELDS:
        evidence_date, _ = parse_date(evidence, date_order)
        return evidence_date is not None and evidence_date.isoformat() == value, 100.0
    score = fuzz.ratio(value, evidence)
    return score >= FUZZY_STRING_VALUE_THRESHOLD, score


def _locate_bbox(evidence: str, words: list[WordBox]) -> tuple[float, float, float, float] | None:
    """Sliding window over the page's tokens to find the best-matching
    contiguous span for `evidence`, then unions that span's boxes."""
    if not words or not evidence:
        return None
    normalized_evidence = _normalize_whitespace(evidence)
    target_word_count = max(len(normalized_evidence.split()), 1)

    best_span: list[WordBox] | None = None
    best_score = -1.0
    max_window = min(target_word_count + 2, len(words))
    for window in range(1, max_window + 1):
        for start in range(0, len(words) - window + 1):
            span = words[start : start + window]
            span_text = " ".join(w.text for w in span)
            score = fuzz.ratio(normalized_evidence, span_text)
            if score > best_score:
                best_score = score
                best_span = span

    if best_span is None or best_score < FUZZY_EVIDENCE_THRESHOLD:
        return None

    x1 = min(w.bbox[0] for w in best_span)
    y1 = min(w.bbox[1] for w in best_span)
    x2 = max(w.bbox[2] for w in best_span)
    y2 = max(w.bbox[3] for w in best_span)
    return (x1, y1, x2, y2)


def _source_quality(evidence: str, words: list[WordBox]) -> float:
    """1.0 for digital-page evidence (no per-token confidence stored);
    mean OCR confidence of the tokens that make up the matched span for
    OCR-page evidence."""
    confidences = [w.confidence for w in words if w.confidence is not None]
    if not confidences:
        return 1.0
    normalized_evidence = _normalize_whitespace(evidence)
    matching = [w for w in words if w.text and w.text in normalized_evidence and w.confidence is not None]
    relevant = matching if matching else [w for w in words if w.confidence is not None]
    return sum(w.confidence for w in relevant) / len(relevant)


def verify_field(field_name: str, field: Field, pages: list, settings: Settings) -> VerifiedField:
    """Runs the full SPEC §6.4 check sequence for one field. `pages` is
    the invoice segment's pages (for locating the evidence page's text
    and layout_blocks)."""
    if field.value is None or field.evidence is None:
        return VerifiedField(
            value=None,
            evidence=None,
            page=None,
            bbox=None,
            match_score=0.0,
            source_quality=1.0,
            rejected=False,
        )

    page = _find_page(pages, field.page)
    if page is None:
        return VerifiedField(
            value=None,
            evidence=None,
            page=None,
            bbox=None,
            match_score=0.0,
            source_quality=1.0,
            rejected=True,
            proposed=field.value,
        )

    match_kind, evidence_score = _evidence_match(field.evidence, page.raw_text or "")
    if match_kind == EVIDENCE_NOT_FOUND:
        return VerifiedField(
            value=None,
            evidence=None,
            page=None,
            bbox=None,
            match_score=evidence_score,
            source_quality=1.0,
            rejected=True,
            proposed=field.value,
        )

    follows, follow_score = _value_follows_from_evidence(
        field_name, field.value, field.evidence, settings.date_order
    )
    if not follows:
        return VerifiedField(
            value=None,
            evidence=None,
            page=None,
            bbox=None,
            match_score=follow_score,
            source_quality=1.0,
            rejected=True,
            proposed=field.value,
        )

    words = [
        WordBox(text=b["text"], bbox=tuple(b["bbox"]), confidence=b.get("conf"))
        for b in (page.layout_blocks or [])
        if b.get("text")
    ]
    bbox = _locate_bbox(field.evidence, words)
    source_quality = _source_quality(field.evidence, words)
    match_score = min(evidence_score, follow_score)

    return VerifiedField(
        value=field.value,
        evidence=field.evidence,
        page=field.page,
        bbox=bbox,
        match_score=match_score,
        source_quality=source_quality,
        rejected=False,
    )
