"""Per-page tier routing (SPEC §4): Tier 1 (digital text layer) when the
page has real, well-formed text; Tier 2 (OCR) otherwise. Routing happens
per page, not per document, since a mixed PDF is common (digital pages
plus a scanned receipt stapled in).
"""

import re
from dataclasses import dataclass

import numpy as np
import pymupdf
import pytesseract
from PIL import Image
from rapidocr import RapidOCR

from app.services.preprocess import preprocess_page

MIN_DIGITAL_CHAR_COUNT = 40
MIN_TEXT_QUALITY = 0.7
OCR_LOW_CONFIDENCE_THRESHOLD = 0.6

# "Normal" characters for the text-quality check: letters, digits, common
# punctuation/whitespace. A page whose font encoding is broken produces a
# high share of control/symbol garbage outside this set.
_NORMAL_CHAR_RE = re.compile(r"[A-Za-z0-9\s.,;:!?()\[\]{}\"'/\\\-+=*&%$#@_|<>~`]")

_rapidocr_engine: RapidOCR | None = None


def _get_rapidocr_engine() -> RapidOCR:
    global _rapidocr_engine
    if _rapidocr_engine is None:
        _rapidocr_engine = RapidOCR()
    return _rapidocr_engine


@dataclass
class WordBox:
    text: str
    bbox: tuple[float, float, float, float]  # normalized x1, y1, x2, y2 in 0..1
    confidence: float | None = None  # OCR only; None for digital text


@dataclass
class PageResult:
    extraction_tier: str  # "DIGITAL" or "OCR"
    raw_text: str
    layout_blocks: list[dict]
    ocr_confidence: float | None
    deskew_angle: float | None
    status: str  # "DONE" or "FAILED"
    error_reason: str | None = None
    display_image: np.ndarray | None = None  # set for OCR pages only


def text_quality(text: str) -> float:
    """Share of characters that look like normal text. Catches broken font
    encodings that produce garbage glyphs as a long string of symbols."""
    if not text:
        return 0.0
    normal_count = sum(1 for ch in text if _NORMAL_CHAR_RE.match(ch))
    return normal_count / len(text)


def _group_words_into_lines(words: list[WordBox]) -> str:
    """Groups words into lines by vertical bbox overlap, sorts lines
    top-to-bottom and words left-to-right within a line, per SPEC §4.5."""
    if not words:
        return ""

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

    return "\n".join(" ".join(w.text for w in line) for line in lines)


def extract_digital_page(page: pymupdf.Page) -> PageResult | None:
    """Tier 1: the PDF's own text layer. Returns None (signal to try Tier 2)
    if the page doesn't have enough well-formed text."""
    raw_words = page.get_text("words")
    full_text = "".join(w[4] for w in raw_words)
    char_count = len(full_text)

    if char_count < MIN_DIGITAL_CHAR_COUNT or text_quality(full_text) < MIN_TEXT_QUALITY:
        return None

    rect = page.rect
    words = [
        WordBox(
            text=w[4],
            bbox=(w[0] / rect.width, w[1] / rect.height, w[2] / rect.width, w[3] / rect.height),
        )
        for w in raw_words
    ]
    raw_text = _group_words_into_lines(words)
    layout_blocks = [{"text": w.text, "bbox": list(w.bbox)} for w in words]

    return PageResult(
        extraction_tier="DIGITAL",
        raw_text=raw_text,
        layout_blocks=layout_blocks,
        ocr_confidence=None,
        deskew_angle=None,
        status="DONE",
    )


def _quad_to_bbox(quad, width: float, height: float) -> tuple[float, float, float, float]:
    # quad coordinates are numpy.float32 (from RapidOCR's ndarray output);
    # cast to native float so the result is JSON-serializable once it ends
    # up in the JSONB layout_blocks column.
    xs = [float(p[0]) for p in quad]
    ys = [float(p[1]) for p in quad]
    return (min(xs) / width, min(ys) / height, max(xs) / width, max(ys) / height)


def _run_rapidocr(image: np.ndarray) -> tuple[list[WordBox], float]:
    engine = _get_rapidocr_engine()
    result = engine(image)
    if result.txts is None or len(result.txts) == 0:
        return [], 0.0
    height, width = image.shape[:2]
    words = [
        WordBox(text=text, bbox=_quad_to_bbox(box, width, height), confidence=float(score))
        for text, score, box in zip(result.txts, result.scores, result.boxes, strict=True)
    ]
    mean_confidence = sum(w.confidence for w in words) / len(words)
    return words, mean_confidence


def _run_pytesseract(image: np.ndarray) -> tuple[list[WordBox], float]:
    data = pytesseract.image_to_data(Image.fromarray(image), output_type=pytesseract.Output.DICT)
    height, width = image.shape[:2]
    words: list[WordBox] = []
    confidences: list[float] = []
    for i, text in enumerate(data["text"]):
        if not text.strip():
            continue
        conf = float(data["conf"][i])
        if conf < 0:  # pytesseract uses -1 for non-text regions
            continue
        x, y, w, h = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
        words.append(
            WordBox(
                text=text,
                bbox=(x / width, y / height, (x + w) / width, (y + h) / height),
                confidence=conf / 100.0,
            )
        )
        confidences.append(conf / 100.0)
    mean_confidence = sum(confidences) / len(confidences) if confidences else 0.0
    return words, mean_confidence


def extract_ocr_page(image: np.ndarray) -> PageResult:
    """Tier 2: preprocess, then RapidOCR; fall back to pytesseract (and
    keep whichever is better) only when RapidOCR's confidence is low."""
    preprocessed = preprocess_page(image)
    gray = preprocessed.image

    words, confidence = _run_rapidocr(gray)

    if confidence < OCR_LOW_CONFIDENCE_THRESHOLD:
        try:
            tess_words, tess_confidence = _run_pytesseract(gray)
            if tess_confidence > confidence:
                words, confidence = tess_words, tess_confidence
        except Exception:
            pass  # tesseract not available or failed; keep the RapidOCR result

    raw_text = _group_words_into_lines(words)
    layout_blocks = [{"text": w.text, "bbox": list(w.bbox), "conf": w.confidence} for w in words]

    return PageResult(
        extraction_tier="OCR",
        raw_text=raw_text,
        layout_blocks=layout_blocks,
        ocr_confidence=confidence,
        deskew_angle=preprocessed.deskew_angle,
        status="DONE",
        display_image=gray,
    )


def route_page(pdf_page: pymupdf.Page | None, image: np.ndarray, file_kind: str) -> PageResult:
    """`pdf_page` is the open PyMuPDF page object for PDFs (None for
    images/TIFF frames, which always go straight to Tier 2 -- there is no
    embedded text layer to even attempt Tier 1 against)."""
    if file_kind == "PDF" and pdf_page is not None:
        digital_result = extract_digital_page(pdf_page)
        if digital_result is not None:
            return digital_result
    return extract_ocr_page(image)
