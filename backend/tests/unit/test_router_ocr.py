"""Tier-routing unit tests (SPEC §4). No RapidOCR/pytesseract calls here --
those are exercised against real fixtures in the integration tests, where
the full compose stack (and its baked OCR models) is available."""

import pymupdf

from app.services.router_ocr import (
    MIN_DIGITAL_CHAR_COUNT,
    MIN_TEXT_QUALITY,
    WordBox,
    _group_words_into_lines,
    _quad_to_bbox,
    extract_digital_page,
    text_quality,
)


def test_text_quality_normal_text_scores_high():
    assert text_quality("Invoice Number: INV-1023, Total: $482.50") > 0.95


def test_text_quality_garbage_scores_low():
    garbage = "".join(chr(1) for _ in range(50))
    assert text_quality(garbage) == 0.0


def test_text_quality_empty_string_is_zero():
    assert text_quality("") == 0.0


def test_quad_to_bbox_normalizes_to_0_1_range():
    quad = [[10.0, 20.0], [110.0, 20.0], [110.0, 70.0], [10.0, 70.0]]
    bbox = _quad_to_bbox(quad, width=200.0, height=100.0)
    assert bbox == (0.05, 0.2, 0.55, 0.7)
    assert all(0.0 <= v <= 1.0 for v in bbox)


def test_quad_to_bbox_handles_unordered_points():
    # A quad whose points aren't in a consistent clockwise/ccw order should
    # still produce a correct min/max bounding box.
    quad = [[110.0, 70.0], [10.0, 20.0], [110.0, 20.0], [10.0, 70.0]]
    bbox = _quad_to_bbox(quad, width=200.0, height=100.0)
    assert bbox == (0.05, 0.2, 0.55, 0.7)


def test_group_words_into_lines_orders_top_to_bottom_left_to_right():
    # Word gap here is realistic ordinary prose spacing (~0.3x word
    # height, matching real measured gaps -- see layout.py's docstring),
    # not an arbitrary large gap: this module's own prose-reconstruction
    # call site now applies a real horizontal-proximity limit (M15:
    # two-column invoice bleed fix), so an artificially wide gap between
    # "Hello" and "World" would legitimately split them into two lines.
    words = [
        WordBox(text="World", bbox=(0.23, 0.0, 0.33, 0.1)),
        WordBox(text="Hello", bbox=(0.1, 0.0, 0.2, 0.1)),
        WordBox(text="Line2", bbox=(0.1, 0.2, 0.2, 0.3)),
    ]
    assert _group_words_into_lines(words) == "Hello World\nLine2"


def test_group_words_into_lines_empty_input():
    assert _group_words_into_lines([]) == ""


def test_extract_digital_page_rejects_sparse_text(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "short")  # well under MIN_DIGITAL_CHAR_COUNT
    assert len("short") < MIN_DIGITAL_CHAR_COUNT

    result = extract_digital_page(page)
    assert result is None  # signals "fall back to Tier 2 (OCR)"
    doc.close()


def test_extract_digital_page_accepts_real_text():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text(
        (72, 72), "Invoice Number INV-1023 Supplier Acme Corp Total 482.50 Subtotal 450.00 Tax 32.50"
    )

    result = extract_digital_page(page)

    assert result is not None
    assert result.extraction_tier == "DIGITAL"
    assert result.status == "DONE"
    assert "INV-1023" in result.raw_text
    assert text_quality(result.raw_text) >= MIN_TEXT_QUALITY
    doc.close()


def test_extract_digital_page_bboxes_normalized():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text(
        (72, 72), "Invoice Number INV-1023 Supplier Acme Corp Total 482.50 Subtotal 450.00 Tax 32.50"
    )

    result = extract_digital_page(page)

    assert result is not None
    for block in result.layout_blocks:
        x1, y1, x2, y2 = block["bbox"]
        assert 0.0 <= x1 <= x2 <= 1.0
        assert 0.0 <= y1 <= y2 <= 1.0
    doc.close()
