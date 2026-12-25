"""The preparation boundary stays closed without admitted capacity."""

from importlib.util import find_spec
from hashlib import sha256
import json
from datetime import timedelta
from unittest import skipUnless
from uuid import uuid4

from django.utils import timezone
from django.test import TransactionTestCase

from storage.execution_dispatch import claim_execution, prepare_execution
from storage.models import (BudgetReservation, Dataset, ExecutionOperation, ExecutionOutcome,
                            OperationIncarnation, Run, RunBudgetSnapshot)
from storage.publication_service import PublicationRegistrationError
from storage.tests import test_finalization_worker_postgres as finalization_fixtures

if find_spec("querivue_agent") is not None:
    from querivue_agent.codec import canonical_bytes
    from querivue_agent.contracts.budgets import BudgetSnapshot, ReservationRequest
    from querivue_agent.contracts.records import OperationRequest


@skipUnless(find_spec("querivue_agent") is not None, "agent codec is not installed")
class ExecutionDispatchPostgresTests(TransactionTestCase):
    setUp = finalization_fixtures.FinalizationWorkerPostgresTests.setUp
    record = finalization_fixtures.FinalizationWorkerPostgresTests.record
    prepare = finalization_fixtures.FinalizationWorkerPostgresTests.prepare

    def admitted_request(self):
        self.prepare()
        Run.objects.filter(pk=self.run.pk).update(status=Run.Status.RUNNING)
        self.run.refresh_from_db()
        prior = ExecutionOperation.objects.get(run=self.run)
        attempt = prior.action_attempt
        outcome = ExecutionOutcome.objects.get(incarnation__operation=prior)
        chart = json.loads(bytes(outcome.canonical_payload.canonical_bytes))["charts"][0]
        payload = dict(code="print('safe')", input_evidence_ids=[
            chart["declaration"]["series"][0]["evidence_id"]],
            outputs=[chart["declaration"]])
        request = OperationRequest.model_validate(dict(
            operation_id=str(uuid4()), scope=self.scope,
            task_id=str(attempt.task_id), action_id=str(attempt.action_id),
            attempt=attempt.attempt, execution_generation=attempt.execution_generation,
            invocation_key="admitted-tool",
            request_hash=sha256(canonical_bytes(payload)).hexdigest(),
            kind="python_code", request=payload,
            input_artifacts=[], deadline=prior.deadline.isoformat(),
            environment_manifest_id=str(uuid4())))
        return attempt, request, canonical_bytes(request.model_dump(mode="json"))

    def admit(self, request):
        counter = dict(limit=10, used=0, reserved=0, unknown_reserved=0)
        counters = {name: dict(counter) for name in (
            "physical_requests", "logical_invocations", "input_tokens", "output_tokens",
            "tool_calls", "query_executions", "dispatch_attempts", "active_milliseconds",
            "wall_milliseconds", "output_bytes", "output_files")}
        counters["tool_calls"]["reserved"] = 1
        counters["dispatch_attempts"]["reserved"] = 1
        budget = BudgetSnapshot.model_validate(dict(scope=self.scope, revision=1,
            counters=counters, cost=dict(limit="10", used="0", reserved="0",
                unknown_reserved="0", currency="USD"), protected_reserves=[]))
        RunBudgetSnapshot.objects.create(project=self.project, chat=self.chat,
            run=self.run, revision=1,
            canonical_record=self.record("budget_snapshot", budget.model_dump(mode="json")))
        amounts = {name: 0 for name in counters}
        ids = []
        for purpose, counter_name in (("tool", "tool_calls"), ("dispatch", "dispatch_attempts")):
            amounts[counter_name] = 1
            typed = ReservationRequest.model_validate(dict(request_id=request.operation_id,
                scope=self.scope, purpose=purpose, counters=amounts,
                cost_usd="0", expected_revision=0,
                idempotency_key=f"{purpose}:{request.operation_id}"))
            ids.append(BudgetReservation.objects.create(project=self.project,
                chat=self.chat, run=self.run,
                reservation_key=typed.idempotency_key.encode(),
                canonical_record=self.record("reservation", typed.model_dump(mode="json")),
                created_at=timezone.now(), expires_at=timezone.now() + timedelta(minutes=4)).id)
            amounts[counter_name] = 0
        return ids

    def test_claim_is_one_use_and_first_latch_returns_current_fence(self):
        attempt, request, raw = self.admitted_request()
        tool_id, dispatch_id = self.admit(request)
        args = dict(run_id=self.run.id, action_attempt_id=attempt.id,
            request_bytes=raw, tool_reservation_id=tool_id,
            dispatch_reservation_id=dispatch_id, owner=self.owner,
            lease_generation=1, run_revision=self.run.revision)
        prepared = prepare_execution(**args)
        self.assertEqual(prepared.run_revision, self.run.revision + 1)
        self.assertEqual(prepare_execution(**args), prepared)
        with self.assertRaises(PublicationRegistrationError):
            claim_execution(incarnation_id=prepared.incarnation_id, **args)
        args["run_revision"] = prepared.run_revision
        self.assertEqual(claim_execution(incarnation_id=prepared.incarnation_id,
            **args), prepared)
        self.assertEqual(OperationIncarnation.objects.get(pk=prepared.incarnation_id).status,
                         "running")
        with self.assertRaises(PublicationRegistrationError):
            claim_execution(incarnation_id=prepared.incarnation_id, **args)

    def test_claim_rechecks_source_and_owner_before_effect(self):
        attempt, request, raw = self.admitted_request()
        tool_id, dispatch_id = self.admit(request)
        args = dict(run_id=self.run.id, action_attempt_id=attempt.id,
            request_bytes=raw, tool_reservation_id=tool_id,
            dispatch_reservation_id=dispatch_id, owner=self.owner,
            lease_generation=1, run_revision=self.run.revision)
        prepared = prepare_execution(**args)
        args["run_revision"] = prepared.run_revision
        Dataset.objects.filter(pk=self.dataset.pk).update(lifecycle=Dataset.Lifecycle.DELETING)
        with self.assertRaises(PublicationRegistrationError):
            claim_execution(incarnation_id=prepared.incarnation_id, **args)
        Dataset.objects.filter(pk=self.dataset.pk).update(lifecycle=Dataset.Lifecycle.LIVE)
        Run.objects.filter(pk=self.run.pk).update(owner=uuid4())
        with self.assertRaises(PublicationRegistrationError):
            claim_execution(incarnation_id=prepared.incarnation_id, **args)
        self.assertEqual(OperationIncarnation.objects.get(pk=prepared.incarnation_id).status,
                         "prepared")

    def test_unadmitted_operation_cannot_be_prepared(self):
        self.prepare()
        prior = ExecutionOperation.objects.get(run=self.run)
        attempt = prior.action_attempt
        outcome = ExecutionOutcome.objects.get(incarnation__operation=prior)
        chart = json.loads(bytes(outcome.canonical_payload.canonical_bytes))["charts"][0]
        payload = dict(code="print('safe')", input_evidence_ids=[
            chart["declaration"]["series"][0]["evidence_id"]],
            outputs=[chart["declaration"]])
        request = OperationRequest.model_validate(dict(
            operation_id=str(uuid4()), scope=self.scope,
            task_id=str(attempt.task_id), action_id=str(attempt.action_id),
            attempt=attempt.attempt, execution_generation=attempt.execution_generation,
            invocation_key="unadmitted-tool",
            request_hash=sha256(canonical_bytes(payload)).hexdigest(),
            kind="python_code", request=payload,
            input_artifacts=[], deadline=prior.deadline.isoformat(),
            environment_manifest_id=str(uuid4())))
        raw = canonical_bytes(request.model_dump(mode="json"))
        before = ExecutionOperation.objects.count()
        with self.assertRaises(PublicationRegistrationError):
            prepare_execution(run_id=self.run.id, action_attempt_id=attempt.id,
                request_bytes=raw, tool_reservation_id=uuid4(),
                dispatch_reservation_id=uuid4(), owner=self.owner,
                lease_generation=1, run_revision=self.run.revision)
        self.assertEqual(ExecutionOperation.objects.count(), before)
