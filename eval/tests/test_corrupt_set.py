"""Each corrupt-set file must actually trigger the failure mode its label
claims, opened the same way the real gatekeeper (M3) will open it."""

import zipfile

import filetype
import pymupdf

from eval.corrupt_set import build_corrupt_set


def _label_by_name(labels, name: str):
    return next(label for label in labels if label.relative_path == name)


def test_zero_byte_pdf_is_empty(tmp_path):
    labels = build_corrupt_set(tmp_path)
    label = _label_by_name(labels, "zero_byte.pdf")
    assert label.expected_status == "CORRUPTED"
    assert (tmp_path / label.relative_path).stat().st_size == 0


def test_truncated_pdf_fails_to_open(tmp_path):
    labels = build_corrupt_set(tmp_path)
    label = _label_by_name(labels, "truncated.pdf")
    try:
        pymupdf.open(tmp_path / label.relative_path)
        raise AssertionError("truncated.pdf should not open successfully")
    except RuntimeError:
        pass  # pymupdf raises a RuntimeError subclass (FileDataError) here


def test_random_bytes_pdf_fails_to_open(tmp_path):
    labels = build_corrupt_set(tmp_path)
    label = _label_by_name(labels, "random_bytes.pdf")
    try:
        pymupdf.open(tmp_path / label.relative_path)
        raise AssertionError("random_bytes.pdf should not open successfully")
    except RuntimeError:
        pass


def test_locked_pdf_needs_password(tmp_path):
    labels = build_corrupt_set(tmp_path)
    label = _label_by_name(labels, "locked.pdf")
    doc = pymupdf.open(tmp_path / label.relative_path)
    assert doc.needs_pass
    assert label.expected_status == "FAILED"


def test_fake_png_is_not_detected_as_image(tmp_path):
    labels = build_corrupt_set(tmp_path)
    label = _label_by_name(labels, "fake_image.png")
    kind = filetype.guess(str(tmp_path / label.relative_path))
    assert kind is None


def test_empty_csv_has_zero_bytes(tmp_path):
    labels = build_corrupt_set(tmp_path)
    label = _label_by_name(labels, "empty.csv")
    assert (tmp_path / label.relative_path).stat().st_size == 0


def test_broken_zip_xlsx_is_not_a_valid_zip(tmp_path):
    labels = build_corrupt_set(tmp_path)
    label = _label_by_name(labels, "broken_zip.xlsx")
    try:
        with zipfile.ZipFile(tmp_path / label.relative_path):
            pass
        raise AssertionError("broken_zip.xlsx should not open as a valid zip")
    except zipfile.BadZipFile:
        pass


def test_docx_is_detected_as_docx_not_an_allowed_type(tmp_path):
    labels = build_corrupt_set(tmp_path)
    label = _label_by_name(labels, "unsupported.docx")
    kind = filetype.guess(str(tmp_path / label.relative_path))
    assert kind is not None
    assert kind.extension == "docx"
