"""Celery tasks.

`ping_cpu` / `ping_io` exist only to prove the queue round-trip works
(M1 proof per the Playbook). Pipeline tasks (render, OCR, extraction, ...)
land in later milestones.
"""

import uuid

from app.database import SyncSessionLocal
from app.models import Document, ProcessingAuditLog
from app.workers.celery_app import celery_app

# Queue assignment lives in celery_app.conf.task_routes, not here.


@celery_app.task(name="ping_cpu")
def ping_cpu() -> str:
    return "pong_cpu"


@celery_app.task(name="ping_io")
def ping_io() -> str:
    return "pong_io"


@celery_app.task(name="process_document")
def process_document(document_id: str) -> None:
    """Entry point for the real pipeline (page extraction, segmentation,
    field extraction, validation, indexing — M4 through M9). Enqueued for
    real on every accepted upload so the accept -> queue -> worker path is
    proven end-to-end now, but deliberately does not mark anything
    COMPLETED: no pipeline stage exists yet to have actually completed,
    and CLAUDE.md forbids hardcoded fake results in production code.
    """
    with SyncSessionLocal() as session:
        doc = session.get(Document, uuid.UUID(document_id))
        if doc is None:
            return
        doc.status = "PROCESSING"
        doc.pipeline_stage = "INGEST"
        session.add(
            ProcessingAuditLog(
                document_id=doc.id,
                event_type="PIPELINE_NOT_YET_IMPLEMENTED",
                notes="Page extraction, segmentation, and field extraction land in M4+.",
            )
        )
        session.commit()
