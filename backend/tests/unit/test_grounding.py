"""Unit tests for extraction/grounding.py (SPEC §6.4) -- the
anti-hallucination gate. CLAUDE.md priority #2: grounded or null.
"""

from dataclasses import dataclass, field

import pytest

from app.config import Settings
from app.services.extraction.grounding import verify_field
from app.services.extraction.schemas import Field


@dataclass
class FakePage:
    page_number: int
    raw_text: str
    layout_blocks: list[dict] = field(default_factory=list)


@pytest.fixture
def settings():
    return Settings()


def _block(text: str, x1: float, y1: float, x2: float, y2: float, conf: float | None = None) -> dict:
    d = {"text": text, "bbox": [x1, y1, x2, y2]}
    if conf is not None:
        d["conf"] = conf
    return d


def test_exact_substring_match_is_accepted(settings):
    page = FakePage(
        1,
        "Total Due: $482.50",
        layout_blocks=[
            _block("$482.50", 0.70, 0.80, 0.80, 0.83),
        ],
    )
    result = verify_field("total", Field(value="482.50", evidence="$482.50", page=1), [page], settings)
    assert result.rejected is False
    assert result.value == "482.50"
    assert result.match_score == 100.0


def test_whitespace_normalized_match_is_accepted(settings):
    page = FakePage(1, "Total Due:   $482.50  ", layout_blocks=[_block("$482.50", 0.70, 0.80, 0.80, 0.83)])
    result = verify_field("total", Field(value="482.50", evidence="$482.50", page=1), [page], settings)
    assert result.rejected is False


def test_fuzzy_match_accepted_for_ocr_noise(settings):
    # "lNV-1O23" (OCR-mangled) is close enough to the proposed evidence.
    page = FakePage(1, "Invoice Number: INV-1O23", layout_blocks=[_block("INV-1O23", 0.1, 0.1, 0.2, 0.13)])
    result = verify_field(
        "invoice_number", Field(value="INV-1O23", evidence="INV-1O23", page=1), [page], settings
    )
    assert result.rejected is False


def test_evidence_not_found_anywhere_is_rejected(settings):
    page = FakePage(1, "This text does not contain the proposed evidence at all.")
    result = verify_field(
        "invoice_number", Field(value="INV-9999", evidence="INV-9999", page=1), [page], settings
    )
    assert result.rejected is True
    assert result.value is None
    assert result.proposed == "INV-9999"


def test_value_does_not_match_evidence_is_rejected(settings):
    # Evidence text is present verbatim, but the proposed numeric value
    # doesn't match what that evidence actually says.
    page = FakePage(1, "Total Due: $482.50")
    result = verify_field("total", Field(value="999.99", evidence="$482.50", page=1), [page], settings)
    assert result.rejected is True
    assert result.value is None
    assert result.proposed == "999.99"


def test_amount_with_thousands_separator_comma_is_accepted(settings):
    # A bare Decimal(value) raises InvalidOperation on the comma in
    # "4,817.87" and was silently caught, rejecting every correctly
    # extracted amount >= 1000. parse_amount must be used for the
    # proposed value, the same way it's already used for evidence.
    page = FakePage(1, "Total Due: $4,817.87", layout_blocks=[_block("$4,817.87", 0.70, 0.80, 0.85, 0.83)])
    result = verify_field("total", Field(value="4,817.87", evidence="$4,817.87", page=1), [page], settings)
    assert result.rejected is False
    assert result.value == "4,817.87"
    assert result.match_score == 100.0


def test_date_value_must_match_evidence_date():
    settings = Settings(date_order="MDY")
    page = FakePage(1, "Date: 03/04/2026")
    result = verify_field(
        "invoice_date", Field(value="2026-03-04", evidence="03/04/2026", page=1), [page], settings
    )
    assert result.rejected is False
    result_wrong = verify_field(
        "invoice_date", Field(value="2026-04-03", evidence="03/04/2026", page=1), [page], settings
    )
    assert result_wrong.rejected is True


def test_null_field_passes_through_as_not_rejected(settings):
    result = verify_field("total", Field(value=None, evidence=None, page=None), [], settings)
    assert result.rejected is False
    assert result.value is None


def test_evidence_page_not_in_segment_is_rejected(settings):
    page = FakePage(1, "Total Due: $482.50")
    result = verify_field("total", Field(value="482.50", evidence="$482.50", page=2), [page], settings)
    assert result.rejected is True


def test_bbox_union_for_multi_token_evidence_span(settings):
    page = FakePage(
        1,
        "Lakeside Home Care Supplies",
        layout_blocks=[
            _block("Lakeside", 0.10, 0.05, 0.20, 0.08),
            _block("Home", 0.205, 0.05, 0.26, 0.08),
            _block("Care", 0.265, 0.05, 0.31, 0.08),
            _block("Supplies", 0.315, 0.05, 0.40, 0.08),
        ],
    )
    result = verify_field(
        "supplier_name",
        Field(value="Lakeside Home Care Supplies", evidence="Lakeside Home Care Supplies", page=1),
        [page],
        settings,
    )
    assert result.rejected is False
    assert result.bbox is not None
    x1, y1, x2, y2 = result.bbox
    assert x1 == pytest.approx(0.10)
    assert x2 == pytest.approx(0.40)


def test_source_quality_is_one_for_digital_page_with_no_conf():
    settings = Settings()
    page = FakePage(1, "Total Due: $482.50", layout_blocks=[_block("$482.50", 0.70, 0.80, 0.80, 0.83)])
    result = verify_field("total", Field(value="482.50", evidence="$482.50", page=1), [page], settings)
    assert result.source_quality == 1.0


def test_source_quality_is_mean_ocr_confidence_for_ocr_page():
    settings = Settings()
    page = FakePage(
        1,
        "Total Due: 482.50",
        layout_blocks=[_block("482.50", 0.70, 0.80, 0.80, 0.83, conf=0.87)],
    )
    result = verify_field("total", Field(value="482.50", evidence="482.50", page=1), [page], settings)
    assert result.source_quality == pytest.approx(0.87)
