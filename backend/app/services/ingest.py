"""Ingestion gatekeeper (SPEC §3): validates an uploaded file before any
pipeline work starts. Every rejected file still gets a `documents` row
with a clear `error_reason` so the dashboard can show it and offer retry.

Nothing here reads a whole file into memory — size is enforced while the
file streams to a temp path, and per-type checks below only open the file
far enough to confirm it is well-formed, never parse its full contents.
"""

import csv
import hashlib
import shutil
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path

import filetype
import openpyxl
import pymupdf
import xlrd
from charset_normalizer import from_path
from fastapi import UploadFile
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import Document, ProcessingAuditLog

# Decompression-bomb guard (SPEC §14): without this, Pillow raises on huge
# images by default past ~89 million pixels; we set an explicit, documented
# limit instead of relying on the library default.
Image.MAX_IMAGE_PIXELS = 200_000_000

CHUNK_SIZE = 1024 * 1024  # 1 MB, per SPEC §3 streaming requirement

STORAGE_ROOT = Path("/data/uploads")
TEMP_ROOT = STORAGE_ROOT / ".tmp"


class UploadTooLargeError(Exception):
    def __init__(self, max_bytes: int):
        super().__init__(f"File exceeds the {max_bytes} byte limit")
        self.max_bytes = max_bytes


@dataclass
class StreamResult:
    sha256: str
    temp_path: Path
    size_bytes: int


@dataclass
class ValidationResult:
    """Outcome of a per-type cheap-open check."""

    accepted: bool
    status: str  # "CORRUPTED" or "FAILED" when not accepted
    reason: str | None = None
    total_pages: int = 0


async def stream_to_temp_with_hash(upload: UploadFile, max_bytes: int) -> StreamResult:
    """Reads the upload in 1 MB chunks, hashing as it goes, and aborts the
    instant the cumulative size exceeds max_bytes — never buffers the
    whole file and never lets an oversized upload finish writing."""
    TEMP_ROOT.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    temp_path = TEMP_ROOT / f"{uuid.uuid4().hex}.part"

    try:
        with temp_path.open("wb") as out:
            while chunk := await upload.read(CHUNK_SIZE):
                size += len(chunk)
                if size > max_bytes:
                    raise UploadTooLargeError(max_bytes)
                digest.update(chunk)
                out.write(chunk)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise

    return StreamResult(sha256=digest.hexdigest(), temp_path=temp_path, size_bytes=size)


_ALLOWED_MAGIC_KINDS = {
    "pdf": "PDF",
    "png": "IMAGE",
    "jpg": "IMAGE",
    "jpeg": "IMAGE",
    "tif": "IMAGE",
    "tiff": "IMAGE",
    "xlsx": "XLSX",
    "xls": "XLS",
}


def _sniff_real_csv(temp_path: Path) -> bool:
    """`csv.Sniffer().sniff()` alone is too permissive — it happily calls a
    single line of prose "comma-delimited" because it just picks the most
    frequent candidate character. Require at least 2 lines that each split
    into the same number of fields on the sniffed delimiter, which plain
    text essentially never does by accident."""
    try:
        result = from_path(str(temp_path)).best()
        if result is None:
            return False
        with temp_path.open(encoding=str(result.encoding)) as f:
            sample = f.read(4096)
        if not sample.strip():
            return False
        dialect = csv.Sniffer().sniff(sample)
        lines = [line for line in sample.splitlines() if line.strip()]
        if len(lines) < 2:
            return False
        field_counts = {len(line.split(dialect.delimiter)) for line in lines[:10]}
        return len(field_counts) == 1 and next(iter(field_counts)) > 1
    except (csv.Error, UnicodeError, LookupError, OSError):
        return False


def detect_file_kind(temp_path: Path) -> tuple[str, str]:
    """Returns (file_kind, mime_type) from magic bytes. Extension is never
    consulted here — it is only compared afterward to flag a mismatch."""
    kind = filetype.guess(str(temp_path))
    if kind is not None:
        file_kind = _ALLOWED_MAGIC_KINDS.get(kind.extension)
        if file_kind:
            return file_kind, kind.mime
        # A real, known file type that just isn't one we accept (e.g. DOCX) —
        # report its real name rather than lumping it in with "no idea".
        return f"UNKNOWN:{kind.extension}", kind.mime

    if _sniff_real_csv(temp_path):
        return "CSV", "text/csv"

    return "UNKNOWN", "application/octet-stream"


def validate_pdf(temp_path: Path, max_pages: int) -> ValidationResult:
    try:
        # filetype="pdf" is required: temp files are named "{uuid}.part",
        # an extension PyMuPDF doesn't recognize, so it needs an explicit
        # hint instead of guessing (wrongly) from the filename.
        doc = pymupdf.open(temp_path, filetype="pdf")
    except Exception as exc:
        return ValidationResult(False, "CORRUPTED", f"Truncated/malformed PDF: {exc}")

    try:
        if doc.needs_pass:
            return ValidationResult(False, "FAILED", "Password-protected PDF. Upload an unlocked copy.")
        if doc.page_count == 0:
            return ValidationResult(False, "CORRUPTED", "PDF has zero pages")
        if doc.page_count > max_pages:
            return ValidationResult(False, "FAILED", f"PDF exceeds the {max_pages}-page limit")
        return ValidationResult(True, "", total_pages=doc.page_count)
    finally:
        doc.close()


def validate_image(temp_path: Path) -> ValidationResult:
    try:
        with Image.open(temp_path) as im:
            im.verify()
        # verify() invalidates the handle; reopen to read page count safely.
        with Image.open(temp_path) as im:
            total_pages = getattr(im, "n_frames", 1)
        return ValidationResult(True, "", total_pages=total_pages)
    except Exception as exc:
        return ValidationResult(False, "CORRUPTED", f"Invalid or corrupt image: {exc}")


def validate_xlsx(temp_path: Path, max_unzipped_mb: int) -> ValidationResult:
    try:
        with zipfile.ZipFile(temp_path) as zf:
            if zf.testzip() is not None:
                return ValidationResult(False, "CORRUPTED", "Broken ZIP archive (not a valid XLSX)")
            total_uncompressed = sum(info.file_size for info in zf.infolist())
            if total_uncompressed > max_unzipped_mb * 1024 * 1024:
                reason = f"XLSX exceeds the {max_unzipped_mb} MB unzipped limit"
                return ValidationResult(False, "FAILED", reason)
    except zipfile.BadZipFile as exc:
        return ValidationResult(False, "CORRUPTED", f"Broken ZIP archive (not a valid XLSX): {exc}")

    try:
        # openpyxl rejects a path by its filename suffix alone, before
        # even looking at the content -- temp files are named
        # "{uuid}.part", an extension it doesn't recognize. Passing an
        # open binary file object instead of the path sidesteps that
        # suffix check entirely (verified live: identical bytes, ".xlsx"
        # vs ".part" name, only the path form fails).
        with temp_path.open("rb") as f:
            wb = openpyxl.load_workbook(f, read_only=True)
            total_pages = len(wb.sheetnames)
            wb.close()
    except Exception as exc:
        return ValidationResult(False, "CORRUPTED", f"Unreadable XLSX workbook: {exc}")

    return ValidationResult(True, "", total_pages=total_pages)


def validate_xls(temp_path: Path) -> ValidationResult:
    try:
        wb = xlrd.open_workbook(str(temp_path), on_demand=True)
        total_pages = wb.nsheets
        wb.release_resources()
        return ValidationResult(True, "", total_pages=total_pages)
    except Exception as exc:
        return ValidationResult(False, "CORRUPTED", f"Unreadable XLS workbook: {exc}")


def validate_csv(temp_path: Path) -> ValidationResult:
    result = from_path(str(temp_path)).best()
    if result is None:
        return ValidationResult(False, "CORRUPTED", "Could not determine CSV text encoding")
    with temp_path.open(encoding=str(result.encoding)) as f:
        sample = f.read(4096)
    if not sample.strip():
        return ValidationResult(False, "CORRUPTED", "File is empty (0 bytes)")
    if not _sniff_real_csv(temp_path):
        return ValidationResult(False, "CORRUPTED", "Could not detect a consistent CSV delimiter")
    return ValidationResult(True, "", total_pages=1)


def validate_by_kind(file_kind: str, temp_path: Path, settings: Settings) -> ValidationResult:
    if file_kind == "PDF":
        return validate_pdf(temp_path, settings.max_pages)
    if file_kind == "IMAGE":
        return validate_image(temp_path)
    if file_kind == "XLSX":
        return validate_xlsx(temp_path, settings.max_unzipped_mb)
    if file_kind == "XLS":
        return validate_xls(temp_path)
    if file_kind == "CSV":
        return validate_csv(temp_path)
    return ValidationResult(False, "FAILED", f"Unsupported file type (detected: {file_kind})")


async def find_duplicate(session: AsyncSession, sha256: str) -> Document | None:
    """A duplicate is the same bytes as a document that wasn't itself
    rejected — a duplicate of a CORRUPTED/FAILED upload is not flagged as
    a duplicate, since that original never represented real content."""
    stmt = select(Document).where(
        Document.file_hash_sha256 == sha256,
        Document.status.notin_(["FAILED", "CORRUPTED"]),
    )
    result = await session.execute(stmt)
    return result.scalars().first()


_FILENAME_DISPLAY_MAX_LENGTH = 255  # matches Document.filename's VARCHAR(512) headroom

# SPEC §14: "filenames sanitized for display only." Storage itself is
# content-addressed by sha256 (final_storage_path, below) -- this is purely
# about what a client that renders the stored filename sees, not a
# path-traversal fix (there is no path-traversal surface here at all).
_FILENAME_DISPLAY_UNSAFE_CHARS = str.maketrans(
    {c: "" for c in "<>&\"'"} | {chr(i): "" for i in range(0x20)}
)


def sanitize_filename_for_display(filename: str) -> str:
    cleaned = filename.translate(_FILENAME_DISPLAY_UNSAFE_CHARS)
    return cleaned[:_FILENAME_DISPLAY_MAX_LENGTH]


def extension_mismatch(filename: str, file_kind: str) -> bool:
    ext = Path(filename).suffix.lower().lstrip(".")
    expected = {
        "PDF": {"pdf"},
        "IMAGE": {"png", "jpg", "jpeg", "tif", "tiff"},
        "XLSX": {"xlsx"},
        "XLS": {"xls"},
        "CSV": {"csv"},
    }.get(file_kind, set())
    return bool(expected) and ext not in expected


def final_storage_path(sha256: str, file_kind: str, original_filename: str) -> Path:
    ext = Path(original_filename).suffix.lower() or {
        "PDF": ".pdf",
        "IMAGE": ".bin",
        "XLSX": ".xlsx",
        "XLS": ".xls",
        "CSV": ".csv",
    }.get(file_kind, ".bin")
    return STORAGE_ROOT / sha256[:2] / f"{sha256}{ext}"


async def _persist(session: AsyncSession, doc: Document, event_type: str, notes: str | None) -> Document:
    session.add(doc)
    await session.flush()
    session.add(ProcessingAuditLog(document_id=doc.id, event_type=event_type, notes=notes))
    return doc


async def ingest_document(
    session: AsyncSession,
    upload: UploadFile,
    batch_id,
    settings: Settings,
) -> Document:
    """Runs the full gatekeeper for one uploaded file and persists the
    resulting `documents` row (accepted or rejected). Does not enqueue
    pipeline processing itself -- the caller must do that only after
    committing, since the Celery worker reads via a separate connection
    and must not see a document_id before Postgres does (verified live:
    dispatching here raced the commit and silently dropped every job)."""
    max_bytes = settings.max_file_mb * 1024 * 1024
    filename = upload.filename or "unknown"
    mime_type = upload.content_type or "application/octet-stream"

    try:
        stream_result = await stream_to_temp_with_hash(upload, max_bytes)
    except UploadTooLargeError:
        reason = f"File exceeds the {settings.max_file_mb} MB limit"
        doc = Document(
            batch_id=batch_id, filename=filename, mime_type=mime_type, file_kind="UNKNOWN",
            file_size_bytes=max_bytes, file_hash_sha256="0" * 64, storage_path="",
            status="FAILED", error_reason=reason,
        )
        return await _persist(session, doc, "INGEST_REJECTED", reason)

    if stream_result.size_bytes == 0:
        stream_result.temp_path.unlink(missing_ok=True)
        reason = "File is empty (0 bytes)"
        doc = Document(
            batch_id=batch_id, filename=filename, mime_type=mime_type, file_kind="UNKNOWN",
            file_size_bytes=0, file_hash_sha256=stream_result.sha256, storage_path="",
            status="CORRUPTED", error_reason=reason,
        )
        return await _persist(session, doc, "INGEST_REJECTED", reason)

    duplicate = await find_duplicate(session, stream_result.sha256)
    if duplicate is not None:
        stream_result.temp_path.unlink(missing_ok=True)
        doc = Document(
            batch_id=batch_id, filename=filename, mime_type=mime_type, file_kind=duplicate.file_kind,
            file_size_bytes=stream_result.size_bytes, file_hash_sha256=stream_result.sha256,
            storage_path=duplicate.storage_path, duplicate_of=duplicate.id,
            status="DUPLICATE", total_pages=duplicate.total_pages,
        )
        return await _persist(session, doc, "INGESTED", f"Duplicate of {duplicate.id}")

    file_kind, detected_mime = detect_file_kind(stream_result.temp_path)
    if file_kind.startswith("UNKNOWN"):
        stream_result.temp_path.unlink(missing_ok=True)
        detected_name = file_kind.split(":", 1)[1] if ":" in file_kind else "unknown"
        reason = f"Unsupported file type (detected: {detected_name})"
        doc = Document(
            batch_id=batch_id, filename=filename, mime_type=mime_type, file_kind="UNKNOWN",
            file_size_bytes=stream_result.size_bytes, file_hash_sha256=stream_result.sha256,
            storage_path="", status="FAILED", error_reason=reason,
        )
        return await _persist(session, doc, "INGEST_REJECTED", reason)

    validation = validate_by_kind(file_kind, stream_result.temp_path, settings)
    if not validation.accepted:
        stream_result.temp_path.unlink(missing_ok=True)
        doc = Document(
            batch_id=batch_id, filename=filename, mime_type=detected_mime, file_kind=file_kind,
            file_size_bytes=stream_result.size_bytes, file_hash_sha256=stream_result.sha256,
            storage_path="", status=validation.status, error_reason=validation.reason,
        )
        return await _persist(session, doc, "INGEST_REJECTED", validation.reason)

    final_path = final_storage_path(stream_result.sha256, file_kind, filename)
    final_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(stream_result.temp_path), str(final_path))

    doc = Document(
        batch_id=batch_id, filename=filename, mime_type=detected_mime, file_kind=file_kind,
        file_size_bytes=stream_result.size_bytes, file_hash_sha256=stream_result.sha256,
        storage_path=str(final_path), status="QUEUED", pipeline_stage="INGEST",
        total_pages=validation.total_pages,
    )
    notes = "EXTENSION_MISMATCH" if extension_mismatch(filename, file_kind) else None
    return await _persist(session, doc, "INGESTED", notes)
