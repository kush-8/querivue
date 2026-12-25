"""Identity-only transport checks; no broker or external provider is contacted."""

import os
from unittest import TestCase, mock
from uuid import uuid4

os.environ.setdefault("QUERIVUE_FINALIZATION_BROKER_URL", "redis://localhost:6379/5")

from storage.finalization_tasks import finalize_chart, validate_envelope
from storage.management.commands.dispatch_finalization import Command


class FinalizationTransportTests(TestCase):
    def test_envelope_rejects_extra_authority_and_malformed_identity(self):
        envelope = {"version": 1, "kind": "finalize_chart",
                    "work_id": str(uuid4()), "delivery_id": str(uuid4())}
        self.assertEqual(validate_envelope(envelope)[0],
                         __import__("uuid").UUID(envelope["work_id"]))
        for bad in ({**envelope, "owner": str(uuid4())},
                    {**envelope, "version": True},
                    {**envelope, "work_id": "invalid"},
                    {**envelope, "kind": "other"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_envelope(bad)

    @mock.patch("storage.finalization_tasks.process_finalization_delivery")
    def test_task_passes_only_durable_identity(self, process):
        envelope = {"version": 1, "kind": "finalize_chart",
                    "work_id": str(uuid4()), "delivery_id": str(uuid4())}
        process.return_value = "completed"
        self.assertEqual(finalize_chart(envelope), "completed")
        kwargs = process.call_args.kwargs
        self.assertEqual(kwargs["work_id"].hex, envelope["work_id"].replace("-", ""))
        self.assertEqual(kwargs["delivery_id"].hex, envelope["delivery_id"].replace("-", ""))
        self.assertEqual(set(kwargs), {"work_id", "delivery_id", "consumer"})
        self.assertEqual(kwargs["consumer"], "web")

    @mock.patch("storage.management.commands.dispatch_finalization.time.sleep")
    @mock.patch("storage.management.commands.dispatch_finalization.claim_due_deliveries")
    def test_watch_retries_a_failed_claim(self, claim, sleep):
        claim.side_effect = [RuntimeError("temporary"), ()]
        sleep.side_effect = [None, KeyboardInterrupt]
        with self.assertRaises(KeyboardInterrupt):
            Command().handle(limit=1, watch=True, interval=1)
        self.assertEqual(claim.call_count, 2)

    @mock.patch("storage.management.commands.dispatch_finalization.mark_delivery_sent")
    @mock.patch("storage.management.commands.dispatch_finalization.claim_due_deliveries")
    @mock.patch("config.celery.app.send_task")
    def test_receipt_failure_does_not_stop_batch(self, send, claim, mark):
        from storage.finalization_dispatch import DeliveryEnvelope
        claim.return_value = (DeliveryEnvelope(uuid4(), uuid4(), 1),
                              DeliveryEnvelope(uuid4(), uuid4(), 1))
        mark.side_effect = [RuntimeError("temporary"), True]
        Command().handle(limit=2, watch=False, interval=1)
        self.assertEqual(send.call_count, 2)
