"""Dedicated, identity-only transport for Postgres finalization."""

import os

from celery import Celery
from kombu import Queue


broker_url = os.environ.get("QUERIVUE_FINALIZATION_BROKER_URL")
if not broker_url or not broker_url.startswith(("redis://", "rediss://")):
    raise RuntimeError("QUERIVUE_FINALIZATION_BROKER_URL must be a private Redis URL")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("querivue-finalization", broker=broker_url,
             include=["storage.finalization_tasks"])
app.conf.update(
    accept_content=["json"],
    task_serializer="json",
    result_serializer="json",
    task_ignore_result=True,
    result_backend=None,
    task_acks_late=True,
    task_acks_on_failure_or_timeout=True,
    task_reject_on_worker_lost=False,
    worker_prefetch_multiplier=1,
    task_default_queue="finalization",
    task_queues=(Queue("finalization"),),
    task_create_missing_queues=False,
    broker_connection_retry_on_startup=True,
    broker_connection_max_retries=3,
    broker_transport_options={"max_retries": 3, "socket_connect_timeout": 3,
                              "socket_timeout": 5, "visibility_timeout": 900},
)
