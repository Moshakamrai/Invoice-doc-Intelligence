"""Determinism and correctness of the full dataset generator pipeline.

Uses the session-scoped `small_dataset_dir` fixture (conftest.py) for most
checks; the determinism test regenerates once more on its own since it
needs two independent runs to compare.
"""

import json
from pathlib import Path

import openpyxl
import pandas as pd
import pymupdf
import xlrd
from PIL import Image

from eval.generate_dataset import generate_dataset
from eval.labels_schema import DatasetLabels


def test_same_seed_produces_identical_labels(tmp_path):
    out_a = tmp_path / "a"
    out_b = tmp_path / "b"
    generate_dataset(seed=7, small=True, out_dir=out_a)
    generate_dataset(seed=7, small=True, out_dir=out_b)

    labels_a = (out_a / "labels.json").read_text(encoding="utf-8")
    labels_b = (out_b / "labels.json").read_text(encoding="utf-8")
    assert labels_a == labels_b


def test_labels_json_validates_against_schema(small_dataset_dir: Path):
    data = json.loads((small_dataset_dir / "labels.json").read_text(encoding="utf-8"))
    dataset = DatasetLabels.model_validate(data)
    assert len(dataset.invoices) > 0
    assert len(dataset.corrupt_files) == 8


def test_every_invoice_file_referenced_in_labels_exists(small_dataset_dir: Path):
    data = json.loads((small_dataset_dir / "labels.json").read_text(encoding="utf-8"))
    dataset = DatasetLabels.model_validate(data)
    for invoice in dataset.invoices:
        assert (small_dataset_dir / invoice.relative_path).exists(), invoice.relative_path


def test_digital_pdfs_open_and_have_extractable_text(small_dataset_dir: Path):
    data = json.loads((small_dataset_dir / "labels.json").read_text(encoding="utf-8"))
    dataset = DatasetLabels.model_validate(data)
    digital = [inv for inv in dataset.invoices if inv.variant == "digital"]
    assert digital
    for invoice in digital:
        doc = pymupdf.open(small_dataset_dir / invoice.relative_path)
        try:
            assert doc.page_count == invoice.page_count
            text = doc[0].get_text()
            if invoice.supplier_name:
                assert invoice.supplier_name in text
        finally:
            doc.close()


def test_scanned_variants_open_in_their_format(small_dataset_dir: Path):
    data = json.loads((small_dataset_dir / "labels.json").read_text(encoding="utf-8"))
    dataset = DatasetLabels.model_validate(data)
    scanned = [inv for inv in dataset.invoices if inv.variant == "scanned"]
    assert scanned
    for invoice in scanned:
        path = small_dataset_dir / invoice.relative_path
        if invoice.file_format == "pdf":
            doc = pymupdf.open(path)
            assert doc.page_count >= 1
            doc.close()
        else:
            image = Image.open(path)
            if invoice.file_format == "tiff":
                assert image.n_frames == invoice.page_count


def test_spreadsheets_open_correctly(small_dataset_dir: Path):
    ss_dir = small_dataset_dir / "spreadsheets"
    wb = openpyxl.load_workbook(ss_dir / "ledger.xlsx")
    assert wb.sheetnames == ["AP Ledger", "Caregiver Timesheets", "Billing Summary"]

    xls_wb = xlrd.open_workbook(ss_dir / "ledger.xls")
    assert xls_wb.sheet_by_index(0).nrows > 1

    df_utf8 = pd.read_csv(ss_dir / "ledger_utf8.csv")
    assert "Invoice Number" in df_utf8.columns

    df_semicolon = pd.read_csv(ss_dir / "ledger_semicolon.csv", sep=";")
    assert "Invoice Number" in df_semicolon.columns

    df_latin1 = pd.read_csv(ss_dir / "ledger_latin1.csv", encoding="latin-1")
    assert "Invoice Number" in df_latin1.columns
