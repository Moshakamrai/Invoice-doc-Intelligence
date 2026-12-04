"""Builds the 8 corrupt/edge files SPEC §17 asks for, so M3's gatekeeper
has concrete fixtures to reject correctly against. Each file's expected
status/reason is recorded as a CorruptFileLabel.
"""

import zipfile
from pathlib import Path

import pymupdf

from eval.labels_schema import CorruptFileLabel


def _label(path: Path, expected_status: str, reason: str) -> CorruptFileLabel:
    return CorruptFileLabel(relative_path=path.name, expected_status=expected_status, reason=reason)


def build_corrupt_set(out_dir: Path) -> list[CorruptFileLabel]:
    out_dir.mkdir(parents=True, exist_ok=True)
    labels: list[CorruptFileLabel] = []

    # 1. Zero-byte file.
    path = out_dir / "zero_byte.pdf"
    path.write_bytes(b"")
    labels.append(_label(path, "CORRUPTED", "File is empty (0 bytes)"))

    # 2. Truncated PDF: a real PDF, cut off partway through.
    path = out_dir / "truncated.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "This PDF will be truncated")
    full_bytes = doc.tobytes()
    doc.close()
    path.write_bytes(full_bytes[: len(full_bytes) // 2])
    labels.append(_label(path, "CORRUPTED", "Truncated/malformed PDF"))

    # 3. Random bytes named .pdf (not a PDF at all).
    path = out_dir / "random_bytes.pdf"
    path.write_bytes(bytes((i * 37 + 11) % 256 for i in range(2048)))
    labels.append(_label(path, "CORRUPTED", "Not a valid PDF (magic bytes)"))

    # 4. Password-protected PDF.
    path = out_dir / "locked.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Locked test invoice")
    doc.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner-secret")
    doc.close()
    labels.append(_label(path, "FAILED", "Password-protected PDF. Upload an unlocked copy."))

    # 5. Text file named .png (extension lies about content).
    path = out_dir / "fake_image.png"
    path.write_text("This is plain text, not a PNG.", encoding="utf-8")
    labels.append(_label(path, "FAILED", "Unsupported file type (detected: text)"))

    # 6. Empty CSV (zero rows, not even a header).
    path = out_dir / "empty.csv"
    path.write_bytes(b"")
    labels.append(_label(path, "CORRUPTED", "File is empty (0 bytes)"))

    # 7. Broken-zip XLSX: valid zip local-file-header bytes, truncated so
    # the central directory is missing (zipfile.testzip()/open() fails).
    path = out_dir / "broken_zip.xlsx"
    good_zip_path = out_dir / "_tmp_valid.xlsx"
    with zipfile.ZipFile(good_zip_path, "w") as zf:
        zf.writestr("xl/workbook.xml", "<workbook/>")
    good_bytes = good_zip_path.read_bytes()
    good_zip_path.unlink()
    path.write_bytes(good_bytes[: len(good_bytes) - 10])  # chop off the central directory
    labels.append(_label(path, "CORRUPTED", "Broken ZIP archive (not a valid XLSX)"))

    # 8. Unsupported file type: a .docx (not in the accepted format list).
    path = out_dir / "unsupported.docx"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", "<document/>")
    labels.append(_label(path, "FAILED", "Unsupported file type (detected: DOCX)"))

    return labels
