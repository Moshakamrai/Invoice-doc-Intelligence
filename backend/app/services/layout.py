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


def group_words_into_lines(words: list[WordBox]) -> list[list[WordBox]]:
    """Groups words into lines by vertical bbox overlap, sorts lines
    top-to-bottom and words left-to-right within a line, per SPEC §4.5.
    Returns the structured line groups -- callers that just want
    `raw_text` join each line's words with a space and the lines with
    "\\n" (see `join_lines_to_text`); callers that need row/column
    structure for line-item tables use the groups directly.
    """
    if not words:
        return []

    sorted_words = sorted(words, key=lambda w: (w.bbox[1], w.bbox[0]))
    lines: list[list[WordBox]] = []
    for word in sorted_words:
        placed = False
        for line in lines:
            last = line[-1]
            overlap = min(word.bbox[3], last.bbox[3]) - max(word.bbox[1], last.bbox[1])
            line_height = min(word.bbox[3] - word.bbox[1], last.bbox[3] - last.bbox[1])
            if line_height > 0 and overlap / line_height > 0.5:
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
