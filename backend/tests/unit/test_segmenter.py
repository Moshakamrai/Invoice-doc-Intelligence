"""Unit tests for services/segmenter.py (SPEC §5). Uses lightweight fake
page objects (page_number/raw_text/layout_blocks) rather than real
DocumentPage ORM rows or a running pipeline -- segmentation rules are
pure functions over that shape.
"""

from dataclasses import dataclass, field

from app.services.segmenter import segment_document


@dataclass
class FakePage:
    page_number: int
    raw_text: str
    layout_blocks: list[dict] = field(default_factory=list)


def _bounds(segments):
    return [(s.start_page, s.end_page) for s in segments]


def test_single_page_document_is_one_segment():
    pages = [FakePage(1, "INVOICE\nInvoice #: INV-1001\nTotal: 100.00")]
    assert _bounds(segment_document(pages)) == [(1, 1)]


def test_page_x_of_n_with_consistent_number_is_one_segment():
    pages = [
        FakePage(1, "INVOICE\nInvoice #: INV-2001\nPage 1 of 3"),
        FakePage(2, "Invoice #: INV-2001\nPage 2 of 3"),
        FakePage(3, "Invoice #: INV-2001\nTotal Due: 500.00\nPage 3 of 3"),
    ]
    assert _bounds(segment_document(pages)) == [(1, 3)]


def test_page_x_of_n_with_dropped_number_on_middle_page_stays_one_segment():
    # Simulated OCR noise: page 2's invoice-number regex fails to match at
    # all. Absence must never split a genuine multi-page invoice (risk 3).
    pages = [
        FakePage(1, "INVOICE\nInvoice #: INV-2002\nPage 1 of 3"),
        FakePage(2, "some unrelated OCR garbage with no number\nPage 2 of 3"),
        FakePage(3, "Invoice #: INV-2002\nTotal Due: 500.00\nPage 3 of 3"),
    ]
    assert _bounds(segment_document(pages)) == [(1, 3)]


def test_invoice_number_changing_with_no_page_markers_splits():
    pages = [
        FakePage(1, "INVOICE\nInvoice #: INV-3001\nTotal Due: 100.00"),
        FakePage(2, "INVOICE\nInvoice #: INV-3002\nTotal Due: 200.00"),
    ]
    assert _bounds(segment_document(pages)) == [(1, 1), (2, 2)]


def test_header_after_footer_without_number_splits():
    pages = [
        FakePage(1, "INVOICE\nsome content\nBalance Due: 50.00"),
        FakePage(2, "INVOICE\nsome more content\nBalance Due: 75.00"),
    ]
    assert _bounds(segment_document(pages)) == [(1, 1), (2, 2)]


def test_blank_page_is_skipped_not_merged_into_either_neighbor():
    pages = [
        FakePage(1, "INVOICE\nInvoice #: INV-4001\nTotal Due: 100.00"),
        FakePage(2, ""),
        FakePage(3, "INVOICE\nInvoice #: INV-4002\nTotal Due: 200.00"),
    ]
    segments = segment_document(pages)
    assert _bounds(segments) == [(1, 1), (3, 3)]
    # page 2 must not appear in either segment's range.
    for s in segments:
        assert not (s.start_page <= 2 <= s.end_page)


def test_blank_page_whitespace_only_is_also_blank():
    pages = [
        FakePage(1, "INVOICE\nInvoice #: INV-5001\nTotal Due: 100.00"),
        FakePage(2, "   \n  \n"),
    ]
    segments = segment_document(pages)
    assert _bounds(segments) == [(1, 1)]


def test_same_invoice_number_repeated_with_no_page_markers_stays_one_segment():
    # Continuation pages of one invoice (e.g. a long line-item table)
    # repeating the same invoice number should not split.
    pages = [
        FakePage(1, "INVOICE\nInvoice #: INV-6001\nitem 1"),
        FakePage(2, "Invoice #: INV-6001\nitem 2\nTotal Due: 900.00"),
    ]
    assert _bounds(segment_document(pages)) == [(1, 2)]


def test_images_and_single_page_short_circuit_without_running_full_rules():
    pages = [FakePage(1, "")]
    assert _bounds(segment_document(pages)) == [(1, 1)]


def test_header_signal_detected_from_top_of_page_layout_blocks():
    pages = [
        FakePage(
            1,
            "INVOICE\nInvoice #: INV-7001\nTotal Due: 100.00",
            layout_blocks=[{"text": "INVOICE", "bbox": [0.1, 0.02, 0.3, 0.06]}],
        ),
        FakePage(
            2,
            "INVOICE\nInvoice #: INV-7002\nTotal Due: 200.00",
            layout_blocks=[{"text": "INVOICE", "bbox": [0.1, 0.02, 0.3, 0.06]}],
        ),
    ]
    assert _bounds(segment_document(pages)) == [(1, 1), (2, 2)]
