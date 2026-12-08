"""Shared layout primitives for anything working with page word-level
bboxes: `document_pages.layout_blocks` tokens on the way in
(router_ocr.py, M4), and line-item table row grouping on the way out
(extraction/heuristic.py, M5). Keeping this in one place means the same
vertical-overlap line-grouping algorithm is never reimplemented twice.
"""

from dataclasses import dataclass


@dataclass
class WordBox:
    text: str
    bbox: tuple[float, float, float, float]  # normalized x1, y1, x2, y2 in 0..1
    confidence: float | None = None  # OCR only; None for digital text


_SAME_LINE_OVERLAP_THRESHOLD = 0.5
# Default (no limit) preserves this function's original behavior for
# heuristic.py's OCR line-item table-row grouping, where a wide gap
# between table cells (e.g. "Description" ... "Amount" column headers)
# is normal and expected, not a sign of two unrelated page regions.
# router_ocr.py's prose raw_text reconstruction, and heuristic.py's own
# customer-name column matching, pass PROSE_MAX_HORIZONTAL_GAP_IN_WORD_HEIGHTS
# instead -- see max_horizontal_gap_in_word_heights.
DEFAULT_MAX_HORIZONTAL_GAP_IN_WORD_HEIGHTS = None

# Real gap threshold for reconstructing prose text lines (as opposed to
# table rows) -- real measured gaps on a genuine two-column invoice:
# ~0.3x word-height within a column, ~6-22x word-height across unrelated
# columns (see group_words_into_lines' own docstring for the live
# verification). Shared constant so router_ocr.py's raw_text
# reconstruction and heuristic.py's column-aware positional field
# matching use the exact same, once-calibrated value.
PROSE_MAX_HORIZONTAL_GAP_IN_WORD_HEIGHTS = 2.5


def group_words_into_lines(
    words: list[WordBox],
    max_horizontal_gap_in_word_heights: float | None = DEFAULT_MAX_HORIZONTAL_GAP_IN_WORD_HEIGHTS,
) -> list[list[WordBox]]:
    """Groups words into lines by vertical bbox overlap and, optionally,
    horizontal proximity, sorts lines top-to-bottom and words
    left-to-right within a line, per SPEC §4.5. Returns the structured
    line groups -- callers that just want `raw_text` join each line's
    words with a space and the lines with "\\n" (see
    `join_lines_to_text`); callers that need row/column structure for
    line-item tables use the groups directly.

    `max_horizontal_gap_in_word_heights`, when set, additionally
    requires a word's horizontal gap to its nearest same-line neighbor
    to stay within that many word-heights before joining a line --
    without this, two unrelated columns whose rows happen to vertically
    overlap (a common two-column invoice header: supplier block on the
    left, "INVOICE #..." on the right, same visual row) get merged into
    one run-on line purely because vertical overlap was the only check.
    Verified live against a real two-column invoice: "MERIDIAN
    LOGISTICS & SUPPLY" (left column) and "INVOICE #INV-2026-0915"
    (right column) vertically overlap and were merging into one line,
    corrupting supplier_name/customer_name downstream. Real measured
    gaps on that invoice: ~0.3x word-height within a column, ~6-22x
    word-height across unrelated columns -- left `None` (no limit) by
    default since line-item table cells can legitimately be 5x+
    word-height apart (confirmed against this project's own OCR
    line-item test fixture) and a universal threshold can't safely
    distinguish that from real column-bleed by geometry alone.
    """
    if not words:
        return []

    # Sorted by y only for the outer loop -- words are inserted into
    # lines in top-to-bottom, roughly-left-to-right order, but a line
    # can still receive a word whose x-position lands to the LEFT of
    # everything already in it (e.g. the right column of a two-column
    # row gets visited first because its y1 is marginally smaller).
    # Comparing only against the single rightmost word in the line so
    # far would then measure a meaningless negative "gap" and always
    # accept it -- the real check needs the line's *nearest* word to
    # this one in x, on whichever side, not just its rightmost word.
    sorted_words = sorted(words, key=lambda w: (w.bbox[1], w.bbox[0]))
    lines: list[list[WordBox]] = []
    for word in sorted_words:
        placed = False
        for line in lines:
            last = line[-1]
            overlap = min(word.bbox[3], last.bbox[3]) - max(word.bbox[1], last.bbox[1])
            line_height = min(word.bbox[3] - word.bbox[1], last.bbox[3] - last.bbox[1])
            if line_height <= 0 or overlap / line_height <= _SAME_LINE_OVERLAP_THRESHOLD:
                continue
            if max_horizontal_gap_in_word_heights is not None:
                nearest_gap = min(
                    max(word.bbox[0] - w.bbox[2], w.bbox[0] - word.bbox[2], 0) for w in line
                )
                max_gap = line_height * max_horizontal_gap_in_word_heights
                if nearest_gap > max_gap:
                    continue
            line.append(word)
            placed = True
            break
        if not placed:
            lines.append([word])

    lines.sort(key=lambda line: min(w.bbox[1] for w in line))
    for line in lines:
        line.sort(key=lambda w: w.bbox[0])

    return lines


def join_lines_to_text(lines: list[list[WordBox]]) -> str:
    return "\n".join(" ".join(w.text for w in line) for line in lines)
