"""Progress-hash integration tests (SPEC §12). Needs the real Redis
container. Covers the M11 fix: every hset'd mapping must include
document_id -- a batch-level SSE subscriber has no other way to tell
which document a given pub/sub payload is about, since the Redis key
and channel names aren't part of the JSON payload itself.
"""

import uuid

from app.services import progress


def _unique_id() -> str:
    return str(uuid.uuid4())


def test_init_progress_includes_document_id():
    document_id = _unique_id()
    progress.init_progress(document_id, total_pages=10)
    snapshot = progress.get_snapshot(document_id)
    assert snapshot["document_id"] == document_id


def test_increment_page_preserves_document_id():
    document_id = _unique_id()
    progress.init_progress(document_id, total_pages=10)
    progress.increment_page(document_id, failed=False)
    snapshot = progress.get_snapshot(document_id)
    assert snapshot["document_id"] == document_id


def test_set_stage_includes_document_id_even_without_prior_init_progress():
    """Spreadsheet documents (parse_spreadsheet) never call init_progress
    -- set_stage can be the very first write for a given document_id."""
    document_id = _unique_id()
    progress.set_stage(document_id, "FIELD_EXTRACTION", message="Extracting invoice fields")
    snapshot = progress.get_snapshot(document_id)
    assert snapshot["document_id"] == document_id
    assert snapshot["stage"] == "FIELD_EXTRACTION"


def test_finalize_includes_document_id_even_without_prior_init_progress():
    document_id = _unique_id()
    progress.finalize(document_id, "FAILED", message="Parse failed")
    snapshot = progress.get_snapshot(document_id)
    assert snapshot["document_id"] == document_id
    assert snapshot["status"] == "FAILED"
