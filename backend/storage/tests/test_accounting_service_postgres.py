"""Trusted model settlement against a real Postgres ledger."""

from importlib.util import find_spec
from unittest import skipUnless

HAS_AGENT = find_spec("querivue_agent") is not None

from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

from django.test import TransactionTestCase
from django.utils import timezone

if HAS_AGENT:
    from querivue_agent.codec import canonical_bytes
    from querivue_agent.contracts.budgets import BudgetSnapshot
    from querivue_agent.contracts.records import ModelCompletion as CompletionRecord
    from querivue_agent.contracts.records import ModelReservation, ModelUsage

from storage.accounting_service import reconcile_model_completion
from storage.finalization_dispatch import _accounting_ready
from storage.models import (BudgetReservation, BudgetSettlement, ContentRecord,
                            LogicalInvocation, ModelCompletion, OperatorGuard, PhysicalRequest,
                            Run, RunBudgetSnapshot)
from storage.publication_service import PublicationRegistrationError
from storage.tests import test_runtime_schema as runtime_fixtures


@skipUnless(HAS_AGENT, "agent codec is not installed in the ordinary backend environment")
class ModelAccountingPostgresTests(TransactionTestCase):
    def setUp(self):
        OperatorGuard.objects.get_or_create(pk=1)
        self.project, self.chat, _, _, self.run = runtime_fixtures.RuntimeSchemaTests().graph()
        self.owner = uuid4()
        Run.objects.filter(pk=self.run.pk).update(status=Run.Status.RUNNING,
            owner=self.owner, lease_generation=1,
            lease_expires_at=timezone.now() + timedelta(minutes=4))
        self.run.refresh_from_db()
        self.scope = dict(project_id=str(self.project.id), chat_id=str(self.chat.id),
                          run_id=str(self.run.id), eligible_dataset_ids=[])

    def record(self, kind, payload):
        raw = canonical_bytes(payload)
        return ContentRecord.objects.create(project=self.project, chat=self.chat,
            run=self.run, kind=kind, schema_version=1, canonical_bytes=raw,
            digest=sha256(raw).digest())

    def seed(self, *, usage=True, reservation_count=1):
        counter = dict(limit=100, used=0, reserved=0, unknown_reserved=0)
        counters = {name: dict(counter) for name in (
            "physical_requests", "logical_invocations", "input_tokens",
            "output_tokens", "tool_calls", "query_executions", "dispatch_attempts",
            "active_milliseconds", "wall_milliseconds", "output_bytes", "output_files")}
        counters["physical_requests"]["used"] = 1
        counters["logical_invocations"]["used"] = 1
        counters["input_tokens"]["reserved"] = 10 * reservation_count
        counters["output_tokens"]["reserved"] = 8 * reservation_count
        budget = BudgetSnapshot.model_validate(dict(scope=self.scope, revision=1,
            counters=counters, cost=dict(limit="100", used="0",
                reserved=str(reservation_count), unknown_reserved="0", currency="USD"),
            protected_reserves=[]))
        row = self.record("budget_snapshot", budget.model_dump(mode="json"))
        RunBudgetSnapshot.objects.create(project=self.project, chat=self.chat,
            run=self.run, revision=1, canonical_record=row)
        request_record = self.record("request", {"text": "model"})
        invocation = LogicalInvocation.objects.create(project=self.project,
            chat=self.chat, run=self.run, role="answer", invocation_key=b"answer",
            canonical_request=request_record, request_digest=bytes(request_record.digest))
        physical = PhysicalRequest.objects.create(project=self.project, chat=self.chat,
            run=self.run, invocation=invocation, physical_ordinal=1, request_key=b"physical",
            request_hash=sha256(b"physical").digest(), request_record=request_record,
            status="completed")
        admitted = timezone.now() - timedelta(minutes=1)
        expires = timezone.now() + timedelta(minutes=5)
        reservation = BudgetReservation.objects.create(project=self.project,
            chat=self.chat, run=self.run, reservation_key=b"model",
            canonical_record=self.record("model_reservation", ModelReservation.model_validate(
                dict(reservation_id=str(uuid4()), scope=self.scope,
                    request_id=str(physical.id), invocation_id=str(invocation.id),
                    role="answer", max_input_tokens=10, max_output_tokens=8,
                    cost_usd="1", admitted_at=admitted.isoformat(),
                    expires_at=expires.isoformat())).model_dump(mode="json")),
            created_at=admitted, expires_at=expires, revision=1)
        # Canonical identity is fixed after the database allocates its UUID.
        typed = ModelReservation.model_validate(dict(reservation_id=str(reservation.id),
            scope=self.scope, request_id=str(physical.id), invocation_id=str(invocation.id),
            role="answer", max_input_tokens=10, max_output_tokens=8,
            cost_usd="1", admitted_at=admitted.isoformat(), expires_at=expires.isoformat()))
        reservation.canonical_record = self.record("model_reservation", typed.model_dump(mode="json"))
        reservation.save(update_fields=("canonical_record",))
        if usage:
            completion_id = uuid4()
            observed = CompletionRecord.model_validate(dict(completion_id=str(completion_id),
                request_id=str(physical.id), invocation_id=str(invocation.id),
                request_hash=bytes(physical.request_hash).hex(), status="completed",
                response_artifact=dict(artifact_id=str(uuid4()), storage_ref=str(uuid4()),
                    media_type="application/json", size_bytes=2,
                    sha256=sha256(b"{}").hexdigest(), environment_manifest_id=None),
                provider_request_id=None, observed_model_revision=None,
                stop_reason=None, usage=ModelUsage(input_tokens=4, output_tokens=3,
                    reasoning_tokens=None, cached_input_tokens=None,
                    cost_usd="0.4", raw_usage_ref=None), error_ref=None,
                recorded_at=timezone.now().isoformat()))
            ModelCompletion.objects.create(id=completion_id, project=self.project,
                chat=self.chat, run=self.run, invocation=invocation,
                physical_request=physical, content_record=self.record("model_completion",
                    observed.model_dump(mode="json")), status="completed",
                recorded_at=timezone.now())
        return reservation

    def settle(self, reservation):
        return reconcile_model_completion(run_id=self.run.id,
            reservation_id=reservation.id, owner=self.owner,
            lease_generation=1, run_revision=self.run.revision)

    def test_known_usage_reconciles_once(self):
        reservation = self.seed()
        self.assertFalse(_accounting_ready(self.run))
        settlement = self.settle(reservation)
        self.assertEqual(self.settle(reservation).id, settlement.id)
        self.assertEqual(BudgetSettlement.objects.count(), 1)
        self.assertEqual(RunBudgetSnapshot.objects.count(), 2)
        budget = RunBudgetSnapshot.objects.get(revision=2)
        from querivue_agent.codec import decode_record
        parsed = decode_record(bytes(budget.canonical_record.canonical_bytes), BudgetSnapshot)
        self.assertEqual(parsed.counters.input_tokens.used, 4)
        self.assertEqual(parsed.counters.input_tokens.reserved, 0)
        self.assertEqual(parsed.counters.physical_requests.used, 1)
        self.assertTrue(_accounting_ready(self.run))

    def test_missing_completion_holds_reservation(self):
        reservation = self.seed(usage=False)
        self.assertIsNone(self.settle(reservation))
        self.assertEqual(RunBudgetSnapshot.objects.count(), 1)

    def test_unproven_exposure_fails_closed(self):
        reservation = self.seed(reservation_count=2)
        with self.assertRaisesRegex(PublicationRegistrationError, "maximum exposure"):
            self.settle(reservation)

    def test_wrong_completion_binding_fails_closed(self):
        reservation = self.seed()
        completion = ModelCompletion.objects.get(run=self.run)
        from querivue_agent.codec import decode_record
        observed = decode_record(bytes(completion.content_record.canonical_bytes),
                                 CompletionRecord)
        data = observed.model_dump(mode="json")
        data["request_id"] = str(uuid4())
        completion.content_record = self.record("model_completion", data)
        completion.save(update_fields=("content_record",))
        with self.assertRaisesRegex(PublicationRegistrationError, "Completion binding"):
            self.settle(reservation)
        self.assertEqual(BudgetSettlement.objects.count(), 0)

    def test_usage_above_reservation_fails_closed(self):
        reservation = self.seed()
        completion = ModelCompletion.objects.get(run=self.run)
        from querivue_agent.codec import decode_record
        observed = decode_record(bytes(completion.content_record.canonical_bytes),
                                 CompletionRecord)
        data = observed.model_dump(mode="json")
        data["usage"]["input_tokens"] = 11
        completion.content_record = self.record("model_completion", data)
        completion.save(update_fields=("content_record",))
        with self.assertRaisesRegex(PublicationRegistrationError, "exceeds admitted"):
            self.settle(reservation)
