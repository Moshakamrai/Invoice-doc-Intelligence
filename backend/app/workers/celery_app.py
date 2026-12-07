"""Celery application: two queues, reliability settings per SPEC §13.

cpu: render, OCR, parsing, segmentation, validation, embeddings (CPU-bound).
io:  LLM calls (network-bound; must not be starved by slow OCR, and vice versa).
"""

from celery import Celery

from app.config import get_settings
from app.constants import QUEUE_CPU, QUEUE_IO

settings = get_settings()

celery_app = Celery(
    "docintel",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.workers.tasks"],
)

celery_app.conf.update(
    task_default_queue=QUEUE_CPU,
    task_queues={
        QUEUE_CPU: {"exchange": QUEUE_CPU, "routing_key": QUEUE_CPU},
        QUEUE_IO: {"exchange": QUEUE_IO, "routing_key": QUEUE_IO},
    },
    # Routes tasks to queues by name. The `queue=` kwarg on @task is
    # deprecated in Celery 5.7+ in favor of this centralized table.
    task_routes={
        "ping_cpu": {"queue": QUEUE_CPU},
        "ping_io": {"queue": QUEUE_IO},
        "process_document": {"queue": QUEUE_CPU},
        "extract_page_batch": {"queue": QUEUE_CPU},
        "after_pages": {"queue": QUEUE_CPU},
        # SPEC §2's pipeline diagram shows extract_invoice on the io queue,
        # but SPEC's own queue table (§1) defines io as "LLM calls"
        # specifically. extract_invoice now makes a real LLM call (M6,
        # when SPEC §6.3's gate fires) but stays on cpu anyway: the task
        # can't proceed to merge until that call returns either way, so a
        # separate dispatched Celery task on io would add a second
        # result-backend round trip and idempotency key for zero
        # concurrency gain over a plain synchronous call. The io queue
        # remains unused for now -- a deliberate decision, not an
        # oversight, documented in PROGRESS.md's M6 decisions log. If
        # real load ever shows cpu-queue starvation from LLM wait time,
        # this is a one-line queue reassignment, not an architecture change.
        "extract_invoice": {"queue": QUEUE_CPU},
        "after_fields": {"queue": QUEUE_CPU},
        "parse_spreadsheet": {"queue": QUEUE_CPU},
        "extract_spreadsheet_invoice": {"queue": QUEUE_CPU},
        "after_spreadsheet_fields": {"queue": QUEUE_CPU},
        "reprocess_failed_pages": {"queue": QUEUE_CPU},
        "after_reprocess_pages": {"queue": QUEUE_CPU},
        "after_reprocess_fields": {"queue": QUEUE_CPU},
        # A cheap periodic DB sweep -- no OCR, no LLM call, cpu is the
        # natural home (SPEC §1: cpu is the general catch-all queue).
        "watchdog_timeout_check": {"queue": QUEUE_CPU},
    },
    # SPEC §13: watchdog runs every 5 minutes via Celery Beat (worker-cpu's
    # command already runs with -B, see docker-compose.yml).
    beat_schedule={
        "watchdog-timeout-check": {
            "task": "watchdog_timeout_check",
            "schedule": 300.0,
        },
    },
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    worker_max_tasks_per_child=50,
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    # SPEC §13: page-batch soft time limit 300s. Hard limit follows shortly
    # after so a task that ignores the soft signal still gets killed.
    task_soft_time_limit=300,
    task_time_limit=330,
    # Redis transport defaults to a 3600s visibility_timeout: a task that
    # was delivered to a worker killed by SIGKILL (not a graceful shutdown)
    # sits in "unacked" and is only redelivered after this timeout elapses,
    # even though task_acks_late + task_reject_on_worker_lost are set.
    # Verified live (M4 chaos test): `docker compose kill worker-cpu` mid-run
    # left 2 extract_page_batch tasks unacked and NOT redelivered to a freshly
    # restarted worker for 3600s minus elapsed time. Set this just above the
    # hard task_time_limit so abandoned tasks recover promptly without
    # risking a false redelivery of a task that is still legitimately running.
    broker_transport_options={"visibility_timeout": 360},
)
