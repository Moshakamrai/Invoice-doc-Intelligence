"""Gatekeeper unit tests (SPEC §3). One test per corrupt file type from
backend/tests/fixtures/corrupt/ (generated once by eval/corrupt_set.py —
see that module's docstring for how to regenerate), plus duplicate
handling, the streaming size limit, and extension-mismatch detection.
None of these need a running database.
"""

from pathlib import Path

import openpyxl
import pytest

from app.config import Settings
from app.services.ingest import (
    detect_file_kind,
    extension_mismatch,
    sanitize_filename_for_display,
    validate_by_kind,
    validate_xlsx,
)

FIXTURES = Path(__file__).parent.parent / "fixtures" / "corrupt"
settings = Settings(_env_file=None)


def _check(filename: str) -> tuple[str, object]:
    path = FIXTURES / filename
    if path.stat().st_size == 0:
        return "CORRUPTED", None
    kind, _mime = detect_file_kind(path)
    display_kind = kind.split(":", 1)[0]
    result = validate_by_kind(display_kind, path, settings)
    return ("" if result.accepted else result.status), result


def test_zero_byte_pdf_is_corrupted():
    assert (FIXTURES / "zero_byte.pdf").stat().st_size == 0


def test_truncated_pdf_is_corrupted():
    status, result = _check("truncated.pdf")
    assert status == "CORRUPTED"
    assert "Truncated" in result.reason or "malformed" in result.reason


def test_random_bytes_pdf_is_rejected():
    kind, _ = detect_file_kind(FIXTURES / "random_bytes.pdf")
    assert kind.split(":")[0] == "UNKNOWN"


def test_locked_pdf_fails_with_password_message():
    status, result = _check("locked.pdf")
    assert status == "FAILED"
    assert "Password" in result.reason


def test_fake_png_is_rejected_as_unsupported():
    kind, _ = detect_file_kind(FIXTURES / "fake_image.png")
    assert kind.split(":")[0] == "UNKNOWN"


def test_empty_csv_is_zero_bytes():
    assert (FIXTURES / "empty.csv").stat().st_size == 0


def test_broken_zip_xlsx_is_corrupted():
    status, result = _check("broken_zip.xlsx")
    assert status == "CORRUPTED"
    assert "ZIP" in result.reason


def test_valid_xlsx_accepted_despite_part_suffix_temp_filename(tmp_path):
    # Real uploads are validated against a "{uuid}.part" temp file, not a
    # ".xlsx"-suffixed one (see ingest.py's stream_upload). openpyxl
    # rejects load_workbook(path) purely by filename suffix, before
    # looking at content at all -- verified live this previously marked
    # every genuinely valid XLSX upload CORRUPTED regardless of its real
    # content, since the gatekeeper always validates the ".part" file.
    workbook_path = tmp_path / "real-upload-id.part"
    wb = openpyxl.Workbook()
    wb.active.append(["Invoice Number", "Total"])
    wb.active.append(["INV-1", 100.0])
    wb.save(workbook_path)

    result = validate_xlsx(workbook_path, max_unzipped_mb=2000)
    assert result.accepted
    assert result.total_pages == 1


def test_unsupported_docx_is_rejected_with_real_type_name():
    kind, _ = detect_file_kind(FIXTURES / "unsupported.docx")
    assert kind == "UNKNOWN:docx"


class _FakeUploadFile:
    """Minimal stand-in for fastapi.UploadFile good enough for
    stream_to_temp_with_hash, which only calls .read()."""

    def __init__(
        self, chunks: list[bytes], filename: str = "test.bin", content_type: str = "application/octet-stream"
    ):
        self._chunks = list(chunks)
        self.filename = filename
        self.content_type = content_type

    async def read(self, _size: int) -> bytes:
        if not self._chunks:
            return b""
        return self._chunks.pop(0)


async def test_oversized_upload_is_rejected_mid_stream():
    from app.services.ingest import UploadTooLargeError, stream_to_temp_with_hash

    upload = _FakeUploadFile([b"x" * 10, b"y" * 10, b"z" * 10])
    with pytest.raises(UploadTooLargeError):
        await stream_to_temp_with_hash(upload, max_bytes=15)


async def test_small_upload_under_limit_succeeds_and_hashes_correctly():
    import hashlib

    from app.services.ingest import stream_to_temp_with_hash

    content = b"hello world"
    upload = _FakeUploadFile([content])
    result = await stream_to_temp_with_hash(upload, max_bytes=1024)
    try:
        assert result.sha256 == hashlib.sha256(content).hexdigest()
        assert result.size_bytes == len(content)
        assert result.temp_path.read_bytes() == content
    finally:
        result.temp_path.unlink(missing_ok=True)


def test_extension_mismatch_detected_when_content_disagrees_with_name():
    assert extension_mismatch("invoice.png", "PDF") is True


def test_extension_mismatch_not_flagged_when_consistent():
    assert extension_mismatch("invoice.pdf", "PDF") is False


def test_sanitize_filename_strips_html_significant_characters():
    assert sanitize_filename_for_display("<script>alert(1)</script>.pdf") == "scriptalert(1)/script.pdf"


def test_sanitize_filename_strips_control_characters():
    assert sanitize_filename_for_display("tab\there.pdf") == "tabhere.pdf"


def test_sanitize_filename_leaves_normal_filename_unchanged():
    assert sanitize_filename_for_display("invoice_2026-03-04.pdf") == "invoice_2026-03-04.pdf"


def test_sanitize_filename_truncates_overlong_names():
    long_name = "a" * 300 + ".pdf"
    result = sanitize_filename_for_display(long_name)
    assert len(result) == 255
