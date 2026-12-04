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
)
