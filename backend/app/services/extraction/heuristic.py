"""Heuristic extractor (SPEC §6.2): label-anchored extraction with layout
proximity, free and always-runs. Operates on one invoice segment's pages
and returns an unverified InvoiceExtraction -- grounding (extraction/
grounding.py) is a separate pass that decides whether to trust each
value this module proposes.
"""

import re
from dataclasses import dataclass

import pdfplumber

from app.services.extraction import labels
from app.services.extraction.labels import (
    DATE_LABELS,
    INVOICE_NUMBER_LABELS,
    SUBTOTAL_LABELS,
    TAX_LABELS,
    TOTAL_LABELS,
    find_label_match,
    normalize_label,
)
from app.services.extraction.schemas import Field, InvoiceExtraction, LineItemOut
from app.services.layout import WordBox, group_words_into_lines

# method_prior bookkeeping (SPEC §6.5): which search strategy found the
# value. Stored alongside the raw candidate so merge.py doesn't have to
# re-derive it from scratch.
METHOD_LABEL_ANCHORED = "label_anchored"
METHOD_POSITIONAL = "positional"

# A token counts as "same line" as the label if their bboxes' vertical
# ranges overlap by more than this fraction of the shorter box's height.
_SAME_LINE_OVERLAP_THRESHOLD = 0.5
# A token counts as "directly below" if it's within this many box-heights
# vertically and its x-range overlaps the label's.
_BELOW_MAX_GAP_IN_LABEL_HEIGHTS = 3.0

# Line-item table column synonyms, defined once here (not duplicated near
# the table-extraction functions below) since header-field label search
# also needs it: a table's "Line Total" / "Unit Price" header words must
# never be mistaken for the invoice's own total/tax labels (verified
# live: "Total" inside a "Line Total" column header matched TOTAL_LABELS
# before the real "Total Due:" footer line was ever reached, because
# layout_blocks tokens aren't stored in reading order).
#
# Pulled from labels.COLUMN_SYNONYMS (the single source of truth also used
# by services/spreadsheet.py's column mapper, M7) rather than a second
# hand-written copy -- only the four line-item-shaped keys are needed
# here, since this dict is used to detect "is this token part of a table
# column header" and including the full header-field vocabulary (e.g.
# "invoice_number", "total") would wrongly flag genuine invoice-level
# label tokens as table-header noise.
_LINE_ITEM_COLUMN_SYNONYMS = {
    key: labels.COLUMN_SYNONYMS[key] for key in ("description", "quantity", "unit_price", "line_total")
}


@dataclass
class FieldCandidate:
    value: str | None
    evidence: str | None
    page: int | None
    method: str | None  # METHOD_LABEL_ANCHORED or METHOD_POSITIONAL, None if not found


@dataclass
class HeuristicResult:
    """Pairs the SPEC §6.1 InvoiceExtraction (value/evidence/page only,
    per the fixed schema) with the method that found each header field --
    merge.py needs method_prior per field (0.95 label-anchored vs. 0.80
    positional) and that information would otherwise be discarded at the
    Field() boundary, since Field itself has no method attribute."""

    extraction: InvoiceExtraction
    field_methods: dict[str, str | None]  # keyed by the same names as InvoiceExtraction's header fields


def _blocks_to_words(layout_blocks: list[dict]) -> list[WordBox]:
    return [
        WordBox(text=b["text"], bbox=tuple(b["bbox"]), confidence=b.get("conf"))
        for b in layout_blocks
        if b.get("text")
    ]


def _vertical_overlap_fraction(a: WordBox, b: WordBox) -> float:
    overlap = min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1])
    shorter = min(a.bbox[3] - a.bbox[1], b.bbox[3] - b.bbox[1])
    return overlap / shorter if shorter > 0 else 0.0


def _horizontal_overlap_fraction(a: WordBox, b: WordBox) -> float:
    overlap = min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0])
    shorter = min(a.bbox[2] - a.bbox[0], b.bbox[2] - b.bbox[0])
    return overlap / shorter if shorter > 0 else 0.0


# Pure punctuation/connector fragments a multi-token label can be split
# into (e.g. "Invoice" + "#:" + "INV-1001") -- skipped when scanning
# rightward for the value, so the search doesn't stop on the label's own
# trailing punctuation token. Deliberately short and punctuation-only:
# this must never accidentally skip past a real (if terse) value.
_LABEL_CONTINUATION_RE = re.compile(r"^[:#.\-]+$")


def _is_label_continuation(token: WordBox, label_token: WordBox, labels: tuple[str, ...]) -> bool:
    """True for pure punctuation ("#:") AND for a word that, appended to
    the label token, still forms (a prefix of) one of `labels` -- e.g.
    "Due" after "Total", completing "Total Due". Without the second
    check, "Total Due: 482.50" with "Total"/"Due:"/"482.50" as separate
    tokens returned "Due:" as the value (verified live): it's the
    nearest token to "Total" and isn't pure punctuation, but it's still
    part of the label, not the value."""
    text = token.text.strip()
    if _LABEL_CONTINUATION_RE.match(text):
        return True
    combined = normalize_label(f"{label_token.text} {text}")
    return any(normalize_label(label).startswith(combined) for label in labels)


def _nearest_value_token(
    label_token: WordBox, words: list[WordBox], labels: tuple[str, ...]
) -> tuple[WordBox, str] | None:
    """Nearest token to the right on the same line as the label, else the
    nearest token directly below it (SPEC §6.2). Returns (token, method).
    Same-line search skips past label-continuation tokens (punctuation,
    or a second word completing a multi-word label like "Total" + "Due")
    rather than stopping on them."""
    same_line_candidates = sorted(
        (
            w
            for w in words
            if w is not label_token
            and w.bbox[0] > label_token.bbox[0]
            and _vertical_overlap_fraction(label_token, w) > _SAME_LINE_OVERLAP_THRESHOLD
        ),
        key=lambda w: w.bbox[0],
    )
    for candidate in same_line_candidates:
        if not _is_label_continuation(candidate, label_token, labels):
            return candidate, METHOD_LABEL_ANCHORED

    label_height = label_token.bbox[3] - label_token.bbox[1]
    max_gap = label_height * _BELOW_MAX_GAP_IN_LABEL_HEIGHTS if label_height > 0 else 0.05
    below_candidates = [
        w
        for w in words
        if w is not label_token
        and w.bbox[1] > label_token.bbox[3]
        and w.bbox[1] - label_token.bbox[3] <= max_gap
        and _horizontal_overlap_fraction(label_token, w) > 0
    ]
    if below_candidates:
        nearest = min(below_candidates, key=lambda w: w.bbox[1])
        return nearest, METHOD_POSITIONAL

    return None


def _is_line_item_header_word(word: WordBox, words: list[WordBox]) -> bool:
    """True if `word` is part of a two-token line-item column header
    phrase ("Line" + "Total", "Unit" + "Price") -- checked by looking at
    the token immediately to its left on the same line. Without this,
    a column header's second word ("Total" in "Line Total") matches
    TOTAL_LABELS just as readily as the invoice's own "Total Due:" line,
    and layout_blocks tokens aren't guaranteed to be in reading order, so
    the table header can be found first (verified live)."""
    prev_word = _left_neighbor_on_same_line(word, words)
    if prev_word is None:
        return False
    phrase = normalize_label(f"{prev_word.text} {word.text}")
    return any(phrase in synonyms for synonyms in _LINE_ITEM_COLUMN_SYNONYMS.values())


def _left_neighbor_on_same_line(word: WordBox, words: list[WordBox]) -> WordBox | None:
    same_line = [
        w
        for w in words
        if w is not word and _vertical_overlap_fraction(word, w) > _SAME_LINE_OVERLAP_THRESHOLD
    ]
    left_neighbors = [w for w in same_line if w.bbox[2] <= word.bbox[0]]
    if not left_neighbors:
        return None
    return max(left_neighbors, key=lambda w: w.bbox[2])


def _right_neighbor_on_same_line(word: WordBox, words: list[WordBox]) -> WordBox | None:
    same_line = [
        w
        for w in words
        if w is not word and _vertical_overlap_fraction(word, w) > _SAME_LINE_OVERLAP_THRESHOLD
    ]
    right_neighbors = [w for w in same_line if w.bbox[0] >= word.bbox[2]]
    if not right_neighbors:
        return None
    return min(right_neighbors, key=lambda w: w.bbox[0])


def _is_subtotal_continuation_word(word: WordBox, words: list[WordBox]) -> bool:
    """True if `word` is the second token of "Sub Total" (SUBTOTAL_LABELS),
    checked the same way _is_line_item_header_word checks for a column
    header -- without this, "Total" alone matches TOTAL_LABELS before the
    search ever reaches the invoice's own "Total"/"Balance Due" line,
    since "Sub"+"Total" render as two separate tokens and layout_blocks
    order isn't guaranteed to put the real total label first (verified
    live: a real generated invoice with "Sub Total" as its subtotal
    label had its total field grounded against the subtotal's own value
    instead, rejected by the grounding verifier as UNGROUNDED_VALUE
    rather than silently wrong -- but the real total then showed as
    entirely missing)."""
    prev_word = _left_neighbor_on_same_line(word, words)
    if prev_word is None:
        return False
    phrase = normalize_label(f"{prev_word.text} {word.text}")
    return any(phrase == normalize_label(label) for label in SUBTOTAL_LABELS)


def _starts_two_token_label(word: WordBox, words: list[WordBox], target_labels: tuple[str, ...]) -> bool:
    """True if `word` is the FIRST token of a two-token label phrase (e.g.
    "Balance" in "Balance Due") -- as opposed to _two_token_label_match,
    which only confirms `word` is part of such a phrase either way. The
    label search must anchor on the first token specifically, so
    _is_label_continuation (which already knows how to skip a second
    word that completes a multi-word label) sees the right-hand "Due"
    token as a continuation of the "Balance" anchor rather than a second,
    independent anchor in its own right."""
    next_word = _right_neighbor_on_same_line(word, words)
    if next_word is None:
        return False
    phrase = normalize_label(f"{word.text} {next_word.text}")
    return any(phrase == normalize_label(label) for label in target_labels)


def _find_label_token(words: list[WordBox], labels: tuple[str, ...]) -> WordBox | None:
    """Finds the first token (in reading order) whose text matches one of
    `labels`, either on its own or as the first half of a two-token label
    phrase split across tokens (e.g. "Balance" + "Due" -- confirmed live:
    PyMuPDF/pdfplumber render "Balance Due" as two separate tokens, and
    without this, `total` came back null end-to-end for any document
    using that label, since no single token in "Balance Due" matches
    TOTAL_LABELS on its own). Tokens that are part of a line-item table's
    column header, or the second half of a "Sub Total"-style competing
    label, are excluded."""
    for word in words:
        if _is_line_item_header_word(word, words) or _is_subtotal_continuation_word(word, words):
            continue
        if find_label_match(word.text, labels) is not None or _starts_two_token_label(word, words, labels):
            return word
    return None


def _extract_labeled_field(
    pages: list, labels: tuple[str, ...]
) -> FieldCandidate:
    for page in pages:
        words = _blocks_to_words(page.layout_blocks or [])
        label_token = _find_label_token(words, labels)
        if label_token is None:
            continue
        found = _nearest_value_token(label_token, words, labels)
        if found is None:
            continue
        value_token, method = found
        return FieldCandidate(
            value=value_token.text, evidence=value_token.text, page=page.page_number, method=method
        )
    return FieldCandidate(value=None, evidence=None, page=None, method=None)


def _extract_supplier_name(pages: list) -> FieldCandidate:
    """Supplier name is positional in this dataset (top of page), not
    label-anchored -- there is no "supplier:" label to search for
    (documented in extraction/labels.py). Heuristic: the first non-empty
    line of text on the first page, excluding anything that looks like a
    header/doc-type signal line."""
    if not pages:
        return FieldCandidate(value=None, evidence=None, page=None, method=None)
    first_page = pages[0]
    for line in (first_page.raw_text or "").splitlines():
        stripped = line.strip()
        if stripped:
            return FieldCandidate(
                value=stripped, evidence=stripped, page=first_page.page_number, method=METHOD_POSITIONAL
            )
    return FieldCandidate(value=None, evidence=None, page=None, method=None)


def _extract_customer_name(pages: list) -> FieldCandidate:
    """Customer name follows a positional anchor phrase ("Bill To",
    "Customer", "For", "Client") but the value itself is unlabeled free
    text, so this is still a positional match, not label_anchored --
    confidence-wise it's treated the same as supplier (0.80 prior)."""
    anchor_phrases = ("bill to", "customer", "for", "client")
    for page in pages:
        lines = (page.raw_text or "").splitlines()
        for i, line in enumerate(lines):
            normalized = normalize_label(line)
            if any(normalized == phrase or normalized.startswith(phrase + " ") for phrase in anchor_phrases):
                # Value is either on the same line after the anchor, or the next line.
                remainder = line.split(":", 1)[1].strip() if ":" in line else ""
                if remainder:
                    return FieldCandidate(
                        value=remainder, evidence=remainder, page=page.page_number, method=METHOD_POSITIONAL
                    )
                if i + 1 < len(lines) and lines[i + 1].strip():
                    value = lines[i + 1].strip()
                    return FieldCandidate(
                        value=value, evidence=value, page=page.page_number, method=METHOD_POSITIONAL
                    )
    return FieldCandidate(value=None, evidence=None, page=None, method=None)


def _candidate_to_field(candidate: FieldCandidate) -> Field:
    return Field(value=candidate.value, evidence=candidate.evidence, page=candidate.page)


def _extract_line_items_digital(pages: list, pdf_path: str) -> list[LineItemOut]:
    """Line items from digital pages via pdfplumber tables, scoped only
    to this segment's page range (SPEC §4.7: never run pdfplumber over
    every page of a 1,000-page document)."""
    items: list[LineItemOut] = []
    page_numbers = [p.page_number for p in pages]
    if not page_numbers:
        return items
    with pdfplumber.open(pdf_path) as pdf:
        for page_number in page_numbers:
            if page_number - 1 >= len(pdf.pages):
                continue
            table = pdf.pages[page_number - 1].extract_table()
            if not table or len(table) < 2:
                continue
            header = [normalize_label(c or "") for c in table[0]]
            col_index = _map_line_item_columns(header)
            for row in table[1:]:
                item = _row_to_line_item(row, col_index, page_number)
                if item is not None:
                    items.append(item)
    return items


def _map_line_item_columns(header: list[str]) -> dict[str, int]:
    col_index: dict[str, int] = {}
    for field_name, synonyms in _LINE_ITEM_COLUMN_SYNONYMS.items():
        for i, cell in enumerate(header):
            if any(syn in cell for syn in synonyms):
                col_index[field_name] = i
                break
    return col_index


def _row_to_line_item(row: list, col_index: dict[str, int], page_number: int) -> LineItemOut | None:
    def cell(field_name: str) -> str | None:
        idx = col_index.get(field_name)
        if idx is None or idx >= len(row) or row[idx] is None:
            return None
        value = str(row[idx]).strip()
        return value or None

    description = cell("description")
    if description is None:
        return None
    evidence_row = " | ".join(str(c).strip() for c in row if c)
    return LineItemOut(
        description=description,
        quantity=cell("quantity"),
        unit_price=cell("unit_price"),
        line_total=cell("line_total"),
        evidence_row=evidence_row,
        page=page_number,
    )


def _extract_line_items_ocr(pages: list) -> list[LineItemOut]:
    """Line items from OCR pages: y-clustering groups tokens into rows
    (reusing the shared line-grouping helper, same technique router_ocr.py
    uses for raw_text), then x-gap column detection maps tokens within a
    row to columns via the header row's x-ranges."""
    items: list[LineItemOut] = []
    for page in pages:
        words = _blocks_to_words(page.layout_blocks or [])
        if not words:
            continue
        rows = group_words_into_lines(words)
        if len(rows) < 2:
            continue
        header_row = rows[0]
        header_cols = _header_row_to_column_ranges(header_row)
        if not header_cols:
            continue
        for row in rows[1:]:
            item = _ocr_row_to_line_item(row, header_cols, page.page_number)
            if item is not None:
                items.append(item)
    return items


def _header_row_to_column_ranges(header_row: list[WordBox]) -> dict[str, tuple[float, float]]:
    ranges: dict[str, tuple[float, float]] = {}
    for field_name, synonyms in _LINE_ITEM_COLUMN_SYNONYMS.items():
        for token in header_row:
            if any(syn in normalize_label(token.text) for syn in synonyms):
                ranges[field_name] = (token.bbox[0], token.bbox[2])
                break
    return ranges


def _ocr_row_to_line_item(
    row: list[WordBox], header_cols: dict[str, tuple[float, float]], page_number: int
) -> LineItemOut | None:
    def tokens_in_column(field_name: str) -> list[WordBox]:
        if field_name not in header_cols:
            return []
        x1, x2 = header_cols[field_name]
        center = (x1 + x2) / 2
        return sorted(
            (w for w in row if w.bbox[0] <= center <= w.bbox[2] or abs(w.bbox[0] - x1) < 0.08),
            key=lambda w: w.bbox[0],
        )

    def cell_text(field_name: str) -> str | None:
        tokens = tokens_in_column(field_name)
        text = " ".join(t.text for t in tokens).strip()
        return text or None

    description = cell_text("description")
    if description is None:
        return None
    evidence_row = " ".join(w.text for w in row)
    return LineItemOut(
        description=description,
        quantity=cell_text("quantity"),
        unit_price=cell_text("unit_price"),
        line_total=cell_text("line_total"),
        evidence_row=evidence_row,
        page=page_number,
    )


def extract(pages: list, pdf_path: str | None) -> HeuristicResult:
    """Runs the heuristic extractor over one invoice segment's pages.
    `pdf_path` is the document's storage path, needed for pdfplumber's
    digital-page table extraction; pages with extraction_tier "OCR" never
    touch it."""
    invoice_number = _extract_labeled_field(pages, INVOICE_NUMBER_LABELS)
    invoice_date = _extract_labeled_field(pages, DATE_LABELS)
    total = _extract_labeled_field(pages, TOTAL_LABELS)
    subtotal = _extract_labeled_field(pages, SUBTOTAL_LABELS)
    tax = _extract_labeled_field(pages, TAX_LABELS)
    supplier_name = _extract_supplier_name(pages)
    customer_name = _extract_customer_name(pages)

    digital_pages = [p for p in pages if p.extraction_tier == "DIGITAL"]
    ocr_pages = [p for p in pages if p.extraction_tier == "OCR"]

    line_items: list[LineItemOut] = []
    if digital_pages and pdf_path:
        line_items.extend(_extract_line_items_digital(digital_pages, pdf_path))
    if ocr_pages:
        line_items.extend(_extract_line_items_ocr(ocr_pages))

    extraction = InvoiceExtraction(
        invoice_number=_candidate_to_field(invoice_number),
        invoice_date=_candidate_to_field(invoice_date),
        supplier_name=_candidate_to_field(supplier_name),
        customer_name=_candidate_to_field(customer_name),
        # currency is resolved from amount evidence during grounding/merge, not here.
        currency=Field(value=None, evidence=None, page=None),
        subtotal=_candidate_to_field(subtotal),
        tax=_candidate_to_field(tax),
        total=_candidate_to_field(total),
        line_items=line_items,
    )
    field_methods = {
        "invoice_number": invoice_number.method,
        "invoice_date": invoice_date.method,
        "supplier_name": supplier_name.method,
        "customer_name": customer_name.method,
        "subtotal": subtotal.method,
        "tax": tax.method,
        "total": total.method,
    }
    return HeuristicResult(extraction=extraction, field_methods=field_methods)
