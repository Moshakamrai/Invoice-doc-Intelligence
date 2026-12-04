"""Celery tasks.

`ping_cpu` / `ping_io` exist only to prove the queue round-trip works
(M1 proof per the Playbook). Pipeline tasks (render, OCR, extraction, ...)
land in later milestones.
"""

from app.workers.celery_app import celery_app

# Queue assignment lives in celery_app.conf.task_routes, not here.


@celery_app.task(name="ping_cpu")
def ping_cpu() -> str:
    return "pong_cpu"


@celery_app.task(name="ping_io")
def ping_io() -> str:
    return "pong_io"
