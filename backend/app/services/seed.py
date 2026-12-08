"""Demo seed (SPEC §16): when SEED_DEMO=true and no documents exist yet,
ingest 7 named synthetic files through the real pipeline -- same
ingest_document + process_document.delay sequence a real upload goes
through, no direct inserts. Files themselves are pre-generated static
fixtures (eval/generate_demo_seed.py, run once, committed to
backend/seed/) since Playwright/Chromium (needed to render them) is
deliberately never part of the backend image.
"""

import io
import uuid
from pathlib import Path

import structlog
from fastapi import UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers

from app.config import Settings
from app.models import Document
from app.services.ingest import ingest_document
from app.workers.tasks import process_document

logger = structlog.get_logger()

SEED_DIR = Path(__file__).parent.parent.parent / "seed"

# Order matters for human-readable demo narration (clean first, duplicate
# right after the invoice it duplicates) but not for correctness -- every
# file ingests independently.
SEED_FILENAME_MIME_TYPES: dict[str, str] = {
    "clean_invoice_medsupply.pdf": "application/pdf",
    "invoice_math_error.pdf": "application/pdf",
    "scanned_invoice_noisy.png": "image/png",
    "vendor_ledger_q3.xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "duplicate_of_clean_invoice.pdf": "application/pdf",
    "corrupted.pdf": "application/pdf",
    "locked.pdf": "application/pdf",
}


async def seed_demo_data(session: AsyncSession, settings: Settings) -> None:
    if not settings.seed_demo:
        return

    existing_count = (await session.execute(select(func.count()).select_from(Document))).scalar_one()
    if existing_count > 0:
        return

    if not SEED_DIR.is_dir():
        logger.warning("seed_demo_skipped", reason="backend/seed directory not found")
        return

    batch_id = uuid.uuid4()
    to_enqueue: list[str] = []

    for filename, mime_type in SEED_FILENAME_MIME_TYPES.items():
        path = SEED_DIR / filename
        if not path.is_file():
            logger.warning("seed_demo_file_missing", filename=filename)
            continue

        content = path.read_bytes()
        upload = UploadFile(
            file=io.BytesIO(content),
            filename=filename,
            headers=Headers({"content-type": mime_type}),
        )
        document = await ingest_document(session, upload, batch_id, settings)
        if document.status == "QUEUED":
            to_enqueue.append(str(document.id))

    await session.commit()

    # Dispatch only after commit: the worker reads via a separate sync
    # connection and must not see a document_id before Postgres does
    # (same cross-connection-visibility rule M4 established for the real
    # upload endpoint).
    for document_id in to_enqueue:
        process_document.delay(document_id)

    logger.info("seed_demo_completed", files_ingested=len(SEED_FILENAME_MIME_TYPES), queued=len(to_enqueue))
