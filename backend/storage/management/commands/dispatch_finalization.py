"""Bounded outbox publisher; schedule this command independently of Celery workers."""

import time
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError

from storage.finalization_dispatch import (claim_due_deliveries,
    mark_delivery_sent, mark_delivery_unknown)


class Command(BaseCommand):
    help = "Publish a bounded batch of due finalization delivery identities"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=20)
        parser.add_argument("--watch", action="store_true")
        parser.add_argument("--interval", type=float, default=5.0)

    def handle(self, *args, **options):
        if not 1 <= options["limit"] <= 100 or not 1 <= options["interval"] <= 60:
            raise CommandError("limit or interval outside bounded range")
        from config.celery import app
        from storage.finalization_tasks import TASK_NAME

        publisher = uuid4()
        while True:
            deliveries = claim_due_deliveries(limit=options["limit"], publisher=publisher)
            for delivery in deliveries:
                envelope = {"version": 1, "kind": "finalize_chart",
                            "work_id": str(delivery.work_id),
                            "delivery_id": str(delivery.delivery_id)}
                try:
                    app.send_task(TASK_NAME, args=[envelope], queue="finalization",
                                  serializer="json", retry=False)
                except Exception:
                    mark_delivery_unknown(delivery_id=delivery.delivery_id,
                        publisher=publisher, generation=delivery.publisher_generation)
                    continue
                mark_delivery_sent(delivery_id=delivery.delivery_id,
                    publisher=publisher, generation=delivery.publisher_generation)
            if not options["watch"]:
                self.stdout.write(str(len(deliveries)))
                return
            time.sleep(options["interval"])
