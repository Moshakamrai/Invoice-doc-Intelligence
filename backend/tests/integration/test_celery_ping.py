"""Proves both Celery queues actually work end-to-end: a task enqueued on
`cpu` is picked up by worker-cpu, and on `io` by worker-io. Needs the
running compose stack (redis + the two worker containers)."""

from app.workers.tasks import ping_cpu, ping_io


def test_ping_cpu_round_trip():
    result = ping_cpu.apply_async(queue="cpu")
    assert result.get(timeout=10) == "pong_cpu"


def test_ping_io_round_trip():
    result = ping_io.apply_async(queue="io")
    assert result.get(timeout=10) == "pong_io"
