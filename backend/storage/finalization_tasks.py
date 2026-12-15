"""Celery message validation and handoff into durable Postgres authority."""

import os
from uuid import UUID

from config.celery import app
from storage.finalization_dispatch import process_finalization_delivery


TASK_NAME = "querivue.finalization.chart"


def validate_envelope(envelope):
    if (not isinstance(envelope, dict)
            or set(envelope) != {"version", "kind", "work_id", "delivery_id"}
            or type(envelope["version"]) is not int or envelope["version"] != 1
            or envelope["kind"] != "finalize_chart"):
        raise ValueError("invalid finalization envelope")
    try:
        work_id = UUID(envelope["work_id"])
        delivery_id = UUID(envelope["delivery_id"])
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("invalid finalization identity") from exc
    if str(work_id) != envelope["work_id"] or str(delivery_id) != envelope["delivery_id"]:
        raise ValueError("noncanonical finalization identity")
    return work_id, delivery_id


@app.task(name=TASK_NAME, ignore_result=True, acks_late=True,
          acks_on_failure_or_timeout=True, reject_on_worker_lost=False)
def finalize_chart(envelope):
    work_id, delivery_id = validate_envelope(envelope)
    return process_finalization_delivery(
        work_id=work_id, delivery_id=delivery_id,
        consumer=f"celery:{os.getpid()}")
