"""Invoice segmentation (SPEC §5): groups a document's pages into one or
more invoice segments. A 1,000-page PDF is a bundle of many invoices,
some multi-page -- one document becomes many `extracted_invoices` rows.

Pure functions over already-persisted DocumentPage data (no DB writes
here); the caller decides what to do with the returned segment bounds.
"""

import re
from dataclasses import dataclass

from app.services.extraction.labels import has_footer_signal, has_header_signal

# Loose, deliberately permissive candidate regex -- this is a segmentation
# *signal*, not the final extracted invoice number (that's heuristic.py's
# job, with proper label-anchored bbox proximity). "No candidate found"
# must always mean "consistent with the current segment" so a false
# negative (e.g. OCR dropping a digit on page 2 of a 3-page invoice) never
# wrongly splits a real multi-page invoice.
#
# The captured value must contain at least one digit: without that,
# a bare "INVOICE" header word matches its own `invoice\s*(?:no\.?|...)? ?`
# alternative as the label, then greedily captures the very next word as
# the "value" -- verified live, this made every single-word "INVOICE"
# header falsely look like an invoice-number candidate equal to whatever
# word followed it, and spuriously split or merged segments depending on
# what that word happened to be.
_INVOICE_NUMBER_CANDIDATE_RE = re.compile(
    r"(?:invoice\s*(?:no\.?|number|#)|inv\s*#?|no\.|reference|ref\.?)\s*[:#]?\s*"
    r"([A-Z0-9][A-Z0-9\-]*\d[A-Z0-9\-]*)",
    re.IGNORECASE,
)
_PAGE_OF_N_RE = re.compile(r"page\s+(\d+)\s+of\s+(\d+)", re.IGNORECASE)

# Top 25% of page height, per SPEC §5's header-signal definition.
_HEADER_ZONE_Y_FRACTION = 0.25


@dataclass
class PageFeatures:
    page_number: int
    invoice_number_candidate: str | None
    page_of_n: tuple[int, int] | None
    has_header_signal: bool
    has_footer_signal: bool
    is_blank: bool


@dataclass
class SegmentBounds:
    start_page: int
    end_page: int


def _invoice_number_candidate(raw_text: str) -> str | None:
    if not raw_text:
        return None
    match = _INVOICE_NUMBER_CANDIDATE_RE.search(raw_text)
    return match.group(1).upper() if match else None


def _page_of_n(raw_text: str) -> tuple[int, int] | None:
    if not raw_text:
        return None
    match = _PAGE_OF_N_RE.search(raw_text)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def _header_zone_text(raw_text: str, layout_blocks: list[dict]) -> str:
    """Text from tokens whose bbox falls in the top 25% of the page. Falls
    back to the full raw_text if layout_blocks has no usable bbox data
    (e.g. a hand-built test fixture) -- better to over-detect a header
    signal than silently never detect one."""
    if not layout_blocks:
        return raw_text or ""
    top_tokens = [
        block["text"]
        for block in layout_blocks
        if block.get("bbox", [0, 1, 0, 1])[1] <= _HEADER_ZONE_Y_FRACTION
    ]
    return " ".join(top_tokens) if top_tokens else (raw_text or "")


def _is_blank(raw_text: str) -> bool:
    return not raw_text or not raw_text.strip()


def _page_features(page_number: int, raw_text: str | None, layout_blocks: list[dict]) -> PageFeatures:
    raw_text = raw_text or ""
    return PageFeatures(
        page_number=page_number,
        invoice_number_candidate=_invoice_number_candidate(raw_text),
        page_of_n=_page_of_n(raw_text),
        has_header_signal=has_header_signal(_header_zone_text(raw_text, layout_blocks)),
        has_footer_signal=has_footer_signal(raw_text),
        is_blank=_is_blank(raw_text),
    )


def segment_document(pages: list) -> list[SegmentBounds]:
    """Applies SPEC §5's ordered rules to a document's pages (any object
    with `.page_number`, `.raw_text`, `.layout_blocks` attributes -- the
    real caller passes DocumentPage ORM rows; tests pass lightweight
    fakes). Single-page documents short-circuit to one segment trivially.
    """
    if len(pages) <= 1:
        non_blank = [p for p in pages if not _is_blank(getattr(p, "raw_text", None) or "")]
        if not non_blank:
            return [SegmentBounds(pages[0].page_number, pages[0].page_number)] if pages else []
        return [SegmentBounds(pages[0].page_number, pages[0].page_number)]

    sorted_pages = sorted(pages, key=lambda p: p.page_number)
    features = [_page_features(p.page_number, p.raw_text, p.layout_blocks or []) for p in sorted_pages]

    segments: list[SegmentBounds] = []
    current_start: int | None = None
    current_number: str | None = None
    pending_page_of_n_remaining = 0
    prev_had_footer_without_number = False

    for feat in features:
        if feat.is_blank:
            # Blank pages are skipped entirely: not their own segment, and
            # not folded into either neighbor's range.
            if current_start is not None and pending_page_of_n_remaining <= 0:
                segments.append(SegmentBounds(current_start, feat.page_number - 1))
                current_start = None
                current_number = None
            prev_had_footer_without_number = False
            continue

        if current_start is None:
            current_start = feat.page_number
            current_number = feat.invoice_number_candidate
            if feat.page_of_n is not None:
                _, total = feat.page_of_n
                pending_page_of_n_remaining = total - 1
            prev_had_footer_without_number = feat.has_footer_signal and feat.invoice_number_candidate is None
            continue

        starts_new_segment = False

        if pending_page_of_n_remaining > 0:
            # Still inside a "Page X of N" run. Only a genuine, non-empty
            # conflicting number is suspicious (logged, not split on) --
            # absence is never evidence of a new invoice (risk 3).
            pending_page_of_n_remaining -= 1
            if (
                feat.invoice_number_candidate is not None
                and current_number is not None
                and feat.invoice_number_candidate != current_number
            ):
                # Likely OCR noise on a genuine multi-page invoice rather
                # than two invoices sharing a "Page X of N" footer by
                # coincidence -- continue the segment, don't split.
                pending_page_of_n_remaining = 0
        elif feat.invoice_number_candidate is not None and current_number is not None:
            if feat.invoice_number_candidate != current_number:
                starts_new_segment = True
        elif (
            feat.has_header_signal
            and feat.invoice_number_candidate is None
            and prev_had_footer_without_number
        ):
            starts_new_segment = True

        if starts_new_segment:
            segments.append(SegmentBounds(current_start, feat.page_number - 1))
            current_start = feat.page_number
            current_number = feat.invoice_number_candidate
            if feat.page_of_n is not None:
                _, total = feat.page_of_n
                pending_page_of_n_remaining = total - 1
        elif feat.invoice_number_candidate is not None and current_number is None:
            current_number = feat.invoice_number_candidate

        prev_had_footer_without_number = feat.has_footer_signal and feat.invoice_number_candidate is None

    if current_start is not None:
        segments.append(SegmentBounds(current_start, sorted_pages[-1].page_number))

    return segments
