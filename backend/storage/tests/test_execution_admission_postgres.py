"""Run-budget admission and exact operation preparation share one transaction."""

from hashlib import sha256
from pathlib import Path
from unittest import skipUnless
from uuid import uuid4

from django.test import TransactionTestCase

from storage.execution_admission import admit_execution
from storage.models import (BudgetReservation, ContentRecord, OperatorGuard,
                            Run, RunBudgetSnapshot)
from storage.publication_service import PublicationRegistrationError
from storage.tests import test_execution_dispatch_postgres as dispatch_fixtures

try:
    from querivue_agent.codec import canonical_bytes
    from querivue_agent.config import RunConfig, load_config
    from querivue_agent.contracts.budgets import BudgetSnapshot
    from querivue_agent.contracts.records import OperationRequest
    HAS_AGENT = True
except ImportError:
    HAS_AGENT = False


@skipUnless(HAS_AGENT, "agent codec is not installed")
class ExecutionAdmissionPostgresTests(TransactionTestCase):
    record = dispatch_fixtures.ExecutionDispatchPostgresTests.record
    prepare = dispatch_fixtures.ExecutionDispatchPostgresTests.prepare
    admitted_request = dispatch_fixtures.ExecutionDispatchPostgresTests.admitted_request

    def setUp(self):
        dispatch_fixtures.ExecutionDispatchPostgresTests.setUp(self)
        OperatorGuard.objects.get_or_create(pk=1)

    def configure(self, action_cap="10"):
        path = Path(__file__).resolve().parents[3] / "agent/config/development.toml"
        data = load_config(path, {}).model_dump(mode="json")
        data["spend_caps"] = {name: "10" for name in data["spend_caps"]}
        data["spend_caps"]["action"] = action_cap
        config = RunConfig.model_validate(data)
        raw = canonical_bytes(dict(config))
        record = ContentRecord.objects.create(project=self.project, kind="configuration",
            schema_version=1, canonical_bytes=raw, digest=sha256(raw).digest())
        Run.objects.filter(pk=self.run.pk).update(configuration_record=record)

    def test_admission_reserves_once_and_prepares_exact_operation(self):
        attempt, _, raw = self.admitted_request()
        self.configure()
        args = dict(run_id=self.run.id, action_attempt_id=attempt.id,
            request_bytes=raw, max_cost_usd="1", owner=self.owner,
            lease_generation=1, run_revision=self.run.revision)
        prepared = admit_execution(**args)
        self.assertEqual(admit_execution(**args), prepared)
        with self.assertRaises(PublicationRegistrationError):
            admit_execution(**{**args, "max_cost_usd": "2"})
        self.assertEqual(BudgetReservation.objects.filter(run=self.run).count(), 2)
        self.assertEqual(RunBudgetSnapshot.objects.filter(run=self.run).count(), 2)
        latest = RunBudgetSnapshot.objects.get(run=self.run, revision=1)
        from querivue_agent.codec import decode_record
        budget = decode_record(bytes(latest.canonical_record.canonical_bytes), BudgetSnapshot)
        self.assertEqual(budget.counters.tool_calls.reserved, 1)
        self.assertEqual(budget.counters.dispatch_attempts.reserved, 1)
        self.assertEqual(budget.cost.reserved, "1")

    def test_action_cap_counts_prior_tool_hold(self):
        attempt, request, raw = self.admitted_request()
        self.configure(action_cap="1")
        args = dict(run_id=self.run.id, action_attempt_id=attempt.id,
            request_bytes=raw, max_cost_usd="0.6", owner=self.owner,
            lease_generation=1, run_revision=self.run.revision)
        prepared = admit_execution(**args)
        body = request.model_dump(mode="json")
        body["operation_id"] = str(uuid4())
        body["invocation_key"] = "second-tool"
        second = OperationRequest.model_validate(body)
        args["request_bytes"] = canonical_bytes(dict(second))
        args["run_revision"] = prepared.run_revision
        with self.assertRaisesRegex(PublicationRegistrationError, "Action cost capacity"):
            admit_execution(**args)
        self.assertEqual(BudgetReservation.objects.filter(run=self.run).count(), 2)

    def test_sql_reserves_query_execution_as_well_as_tool_call(self):
        attempt, request, _ = self.admitted_request()
        self.configure()
        attempt.action.type = "sql"
        attempt.action.save(update_fields=("type",))
        payload = dict(sql="SELECT 1", parameters={})
        body = request.model_dump(mode="json")
        body["kind"] = "sql_query"
        body["request"] = payload
        body["request_hash"] = sha256(canonical_bytes(payload)).hexdigest()
        request = OperationRequest.model_validate(body)
        admit_execution(run_id=self.run.id, action_attempt_id=attempt.id,
            request_bytes=canonical_bytes(dict(request)), max_cost_usd="0",
            owner=self.owner, lease_generation=1, run_revision=self.run.revision)
        latest = RunBudgetSnapshot.objects.get(run=self.run, revision=1)
        from querivue_agent.codec import decode_record
        budget = decode_record(bytes(latest.canonical_record.canonical_bytes), BudgetSnapshot)
        self.assertEqual(budget.counters.query_executions.reserved, 1)

    def test_protected_tool_capacity_blocks_entire_admission(self):
        attempt, _, raw = self.admitted_request()
        self.configure()
        old = RunBudgetSnapshot.objects.get(run=self.run)
        from querivue_agent.codec import decode_record
        budget = decode_record(bytes(old.canonical_record.canonical_bytes), BudgetSnapshot)
        data = budget.model_dump(mode="json")
        amounts = {name: 0 for name in data["counters"]}
        amounts["tool_calls"] = 10
        data["protected_reserves"] = [dict(purpose="cleanup", counters=amounts, cost_usd="0")]
        blocked = BudgetSnapshot.model_validate(data)
        old.canonical_record = self.record("budget_snapshot", blocked.model_dump(mode="json"))
        old.save(update_fields=("canonical_record",))
        with self.assertRaises(PublicationRegistrationError):
            admit_execution(run_id=self.run.id, action_attempt_id=attempt.id,
                request_bytes=raw, max_cost_usd="1", owner=self.owner,
                lease_generation=1, run_revision=self.run.revision)
        self.assertEqual(BudgetReservation.objects.filter(run=self.run).count(), 0)
        self.assertEqual(RunBudgetSnapshot.objects.filter(run=self.run).count(), 1)
