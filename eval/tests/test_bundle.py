"""Correctness of eval/bundle.py's merged-PDF bundle generator. Uses its
own session-scoped small bundle fixture (not small_dataset_dir --
bundle generation is a different, heavier operation with its own
--small-equivalent knob) so the real suite doesn't pay for a full
1,000-page bundle on every run.
"""

import json
import shutil
from pathlib import Path

import openpyxl
import pymupdf
import pytest

from eval.bundle import build_bundle
from eval.labels_schema import BundleLabels


@pytest.fixture(scope="session")
def small_bundle_dir(tmp_path_factory):
    out_dir = tmp_path_factory.mktemp("eval_bundle_small")
    build_bundle(seed=42, out_dir=out_dir, small=True)
    yield out_dir
    shutil.rmtree(out_dir, ignore_errors=True)


def test_same_seed_produces_identical_labels(tmp_path):
    out_a = tmp_path / "a"
    out_b = tmp_path / "b"
    build_bundle(seed=7, out_dir=out_a, small=True)
    build_bundle(seed=7, out_dir=out_b, small=True)

    labels_a = (out_a / "bundle_labels.json").read_text(encoding="utf-8")
    labels_b = (out_b / "bundle_labels.json").read_text(encoding="utf-8")
    assert labels_a == labels_b


def test_bundle_labels_validates_against_schema(small_bundle_dir: Path):
    data = json.loads((small_bundle_dir / "bundle_labels.json").read_text(encoding="utf-8"))
    labels = BundleLabels.model_validate(data)
    assert len(labels.invoices) > 0
    assert len(labels.blank_pages) > 0


def test_merged_pdf_page_count_matches_labels(small_bundle_dir: Path):
    data = json.loads((small_bundle_dir / "bundle_labels.json").read_text(encoding="utf-8"))
    labels = BundleLabels.model_validate(data)
    doc = pymupdf.open(small_bundle_dir / "bundle.pdf")
    try:
        assert doc.page_count == labels.total_pages
    finally:
        doc.close()


def test_every_invoice_page_range_is_within_the_merged_pdf(small_bundle_dir: Path):
    data = json.loads((small_bundle_dir / "bundle_labels.json").read_text(encoding="utf-8"))
    labels = BundleLabels.model_validate(data)
    for invoice in labels.invoices:
        assert 1 <= invoice.page_start <= invoice.page_end <= labels.total_pages


def test_invoice_page_ranges_and_blank_pages_do_not_overlap(small_bundle_dir: Path):
    data = json.loads((small_bundle_dir / "bundle_labels.json").read_text(encoding="utf-8"))
    labels = BundleLabels.model_validate(data)
    invoice_pages = set()
    for invoice in labels.invoices:
        page_range = set(range(invoice.page_start, invoice.page_end + 1))
        assert not (page_range & invoice_pages), f"overlapping page range for {invoice.record_id}"
        invoice_pages |= page_range
    assert not (invoice_pages & set(labels.blank_pages))


def test_blank_pages_are_genuinely_empty(small_bundle_dir: Path):
    data = json.loads((small_bundle_dir / "bundle_labels.json").read_text(encoding="utf-8"))
    labels = BundleLabels.model_validate(data)
    doc = pymupdf.open(small_bundle_dir / "bundle.pdf")
    try:
        for page_number in labels.blank_pages:
            assert doc[page_number - 1].get_text().strip() == ""
    finally:
        doc.close()


def test_digital_invoice_pages_have_extractable_invoice_number(small_bundle_dir: Path):
    data = json.loads((small_bundle_dir / "bundle_labels.json").read_text(encoding="utf-8"))
    labels = BundleLabels.model_validate(data)
    digital = [inv for inv in labels.invoices if not inv.is_scanned]
    assert digital
    doc = pymupdf.open(small_bundle_dir / "bundle.pdf")
    try:
        for invoice in digital:
            text = doc[invoice.page_start - 1].get_text()
            if invoice.invoice_number:
                assert invoice.invoice_number in text
    finally:
        doc.close()


def test_scanned_invoice_pages_have_no_extractable_text(small_bundle_dir: Path):
    data = json.loads((small_bundle_dir / "bundle_labels.json").read_text(encoding="utf-8"))
    labels = BundleLabels.model_validate(data)
    scanned = [inv for inv in labels.invoices if inv.is_scanned]
    assert scanned
    doc = pymupdf.open(small_bundle_dir / "bundle.pdf")
    try:
        for invoice in scanned:
            text = doc[invoice.page_start - 1].get_text().strip()
            assert text == ""
    finally:
        doc.close()


def test_ledger_has_a_row_per_invoice_and_at_least_one_planted_mismatch(small_bundle_dir: Path):
    data = json.loads((small_bundle_dir / "bundle_labels.json").read_text(encoding="utf-8"))
    labels = BundleLabels.model_validate(data)
    wb = openpyxl.load_workbook(small_bundle_dir / labels.ledger_relative_path)
    ledger_ws = wb["AP Ledger"]
    row_count = ledger_ws.max_row - 1  # minus header
    assert row_count == len(labels.invoices)
    # write_ap_ledger_xlsx also appends one synthetic "Caregiver Timesheets"
    # label alongside the per-invoice AP Ledger labels (eval/spreadsheets.py).
    ap_ledger_labels = [inv for inv in labels.ledger_invoices if inv.sheet_name == "AP Ledger"]
    assert len(ap_ledger_labels) == len(labels.invoices)

    planted = [inv for inv in labels.invoices if inv.planted_errors]
    assert len(planted) >= 1
    for invoice in planted:
        assert "TOTAL_MISMATCH" in invoice.planted_errors
