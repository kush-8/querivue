"""Postgres acceptance for durable finalization dispatch."""

from importlib.util import find_spec
from unittest import skipUnless

HAS_AGENT = find_spec("querivue_agent") is not None

from datetime import timedelta
from hashlib import sha256
import json
from uuid import uuid4

from django.utils import timezone
if HAS_AGENT:
    from querivue_agent.codec import canonical_bytes

from storage.finalization_dispatch import (
    claim_due_deliveries, mark_delivery_sent, prepare_finalization_intent,
    process_finalization_delivery,
)
from storage.models import DeliveryAttempt, Publication, WorkIntent
from storage.tests.test_finalization_worker_postgres import FinalizationWorkerPostgresTests


@skipUnless(HAS_AGENT, "agent codec is not installed in the ordinary backend environment")
class FinalizationDispatchPostgresTests(FinalizationWorkerPostgresTests):
    def test_prepare_wait_claim_publish_and_duplicate_receipt(self):
        result, _, budget = self.prepare()
        raw = bytes(result.canonical_bytes)
        work = prepare_finalization_intent(run_id=self.run.id, result_bytes=raw,
            owner=self.owner, lease_generation=1, run_revision=self.run.revision)
        self.assertEqual(prepare_finalization_intent(run_id=self.run.id, result_bytes=raw,
            owner=self.owner, lease_generation=1, run_revision=self.run.revision).id, work.id)
        original = bytes(budget.canonical_bytes)
        payload = json.loads(original)
        payload["counters"]["output_files"]["reserved"] = 1
        budget.canonical_bytes = canonical_bytes(payload)
        budget.digest = sha256(bytes(budget.canonical_bytes)).digest()
        budget.save(update_fields=("canonical_bytes", "digest"))
        self.assertEqual(claim_due_deliveries(limit=1, publisher=uuid4()), ())
        work.refresh_from_db()
        self.assertEqual(work.state, "waiting_retry")
        budget.canonical_bytes = original
        budget.digest = sha256(original).digest()
        budget.save(update_fields=("canonical_bytes", "digest"))
        WorkIntent.objects.filter(pk=work.id).update(due_at=timezone.now())
        publisher = uuid4()
        envelope, = claim_due_deliveries(limit=1, publisher=publisher)
        self.assertTrue(mark_delivery_sent(delivery_id=envelope.delivery_id,
            publisher=publisher, generation=envelope.publisher_generation))
        self.assertEqual(process_finalization_delivery(work_id=work.id,
            delivery_id=envelope.delivery_id, consumer="web"), "done")
        self.assertEqual(process_finalization_delivery(work_id=work.id,
            delivery_id=envelope.delivery_id, consumer="web"), "done")
        self.assertEqual(Publication.objects.count(), 1)

    def test_expired_and_exhausted_delivery_cannot_revive_work(self):
        result, _, _ = self.prepare()
        work = prepare_finalization_intent(run_id=self.run.id,
            result_bytes=bytes(result.canonical_bytes), owner=self.owner,
            lease_generation=1, run_revision=self.run.revision)
        publisher = uuid4()
        envelope, = claim_due_deliveries(limit=1, publisher=publisher)
        DeliveryAttempt.objects.filter(pk=envelope.delivery_id).update(
            lease_expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(process_finalization_delivery(work_id=work.id,
            delivery_id=envelope.delivery_id, consumer="web"), "stale")
        WorkIntent.objects.filter(pk=work.id).update(state="blocked", publish_count=5)
        self.assertEqual(process_finalization_delivery(work_id=work.id,
            delivery_id=envelope.delivery_id, consumer="web"), "blocked")
        self.assertFalse(Publication.objects.exists())
