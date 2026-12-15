"""RQ is a delivery mechanism. SQLite decides whether work can run."""

import logging
import os

from redis import Redis
from redis.exceptions import RedisError
from rq import Queue
from rq.exceptions import NoSuchJobError
from rq.serializers import JSONSerializer

from app.jobs import store

logger = logging.getLogger(__name__)
QUEUE_NAME = "legacy-repository"
JOB_TIMEOUT = 360


def connection():
    return Redis.from_url(os.getenv("JOB_REDIS_URL", "redis://127.0.0.1:6379/0"),
                          socket_connect_timeout=2, socket_timeout=10)


def get_queue(redis=None):
    return Queue(QUEUE_NAME, connection=redis if redis is not None else connection(), serializer=JSONSerializer)


def dispatch(job_id, queue=None):
    if not store.reserve_dispatch(job_id):
        return
    try:
        queue = queue if queue is not None else get_queue()
        try:
            delivery = queue.fetch_job(job_id)
        except NoSuchJobError:
            delivery = None
        if delivery is None or delivery.get_status(refresh=True) not in {"queued", "started"}:
            if delivery is not None:
                delivery.delete()
            queue.enqueue("app.jobs.worker.execute", job_id, job_id=job_id, job_timeout=JOB_TIMEOUT,
                          ttl=store.setting("QUEUE_TTL_SECONDS", 3600, 86400), result_ttl=60, failure_ttl=60)
        store.dispatch_result(job_id)
    except (RedisError, ValueError):
        logger.warning("Redis could not deliver a repository job.")
        store.dispatch_result(job_id, error=True)
