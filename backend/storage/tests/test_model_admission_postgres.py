"""Postgres admission and exposure checks for prepared model requests."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.db import close_old_connections
from django.db import transaction
from django.test import TransactionTestCase
from django.utils import timezone

from storage.model_admission import (PreparedModelEvidence, admit_model_request,
                                     claim_model_request)
from storage.admission_accounting import assert_spend_headroom
from storage.accounting_service import reconcile_model_completion
from storage.intake_admission import lock_operator_guard
from storage.models import (BudgetReservation, ContentRecord,
                            ModelCompletion, OperatorGuard, PhysicalRequest, Run,
                            RunBudgetSnapshot)
from storage.publication_service import PublicationRegistrationError
from storage.tests import test_runtime_schema as runtime_fixtures

HAS_AGENT = find_spec("querivue_agent") is not None


@skipUnless(HAS_AGENT, "agent codec unavailable")
class ModelAdmissionPostgresTests(TransactionTestCase):
    def setUp(self):
        from querivue_agent.codec import canonical_bytes
        from querivue_agent.config import RunConfig, load_config
        from querivue_agent.contracts.budgets import BudgetSnapshot

        OperatorGuard.objects.get_or_create(pk=1)
        self.project, self.chat, _, _, self.run = runtime_fixtures.RuntimeSchemaTests().graph()
        self.owner = uuid4()
        now = timezone.now()
        Run.objects.filter(pk=self.run.pk).update(status=Run.Status.RUNNING,
            owner=self.owner, lease_generation=1,
            lease_expires_at=now + timedelta(minutes=4))
        self.run.refresh_from_db()
        self.scope = dict(project_id=str(self.project.id), chat_id=str(self.chat.id),
                          run_id=str(self.run.id), eligible_dataset_ids=[])
        config_path = Path(__file__).parents[3] / "agent" / "config" / "development.toml"
        base = load_config(config_path, {}).model_dump(mode="json")
        for name in base["spend_caps"]:
            base["spend_caps"][name] = "0.3" if name in ("operator", "project") else "1"
        self.provider = dict(provider="openrouter", model_id="model",
            endpoint="https://models.example.test/v1", route="primary",
            account_tier="paid", region="global", quota_identity="quota-v1",
            sdk_name="sdk", sdk_version="1", protocol_version="v1",
            tokenizer_version="tok-v1", tokenizer_build_hash="a" * 64,
            rate_manifest_hash="b" * 64, observed_revision=None,
            max_context_tokens=32768, rates=[
                dict(meter="input_token", unit_size=1, usd_per_unit="0.01"),
                dict(meter="output_token", unit_size=1, usd_per_unit="0.025")],
            free_tier_enforced=False, accounting_verified=True, privacy_verified=True)
        self.inference = dict(reasoning=None, temperature=None, seed=None,
            max_generated_tokens=8, sampling_overrides_verified=False,
            reasoning_in_output_budget=True)
        base["models"] = {"answer": dict(identity=self.provider,
            inference=self.inference, prompt_hash=None, schema_hash=None,
            credential_env="PROVIDER_TOKEN", route_policy=None)}
        self.config = RunConfig.model_validate(base)
        self.config_record = self.record("configuration", self.config.model_dump(mode="json"), run=False)
        self.run.configuration_record = self.config_record
        self.run.save(update_fields=("configuration_record",))
        counter = dict(limit=100, used=0, reserved=0, unknown_reserved=0)
        counters = {name: dict(counter) for name in (
            "physical_requests", "logical_invocations", "input_tokens", "output_tokens",
            "tool_calls", "query_executions", "dispatch_attempts", "active_milliseconds",
            "wall_milliseconds", "output_bytes", "output_files")}
        self.initial = BudgetSnapshot.model_validate(dict(scope=self.scope, revision=0,
            counters=counters, cost=dict(limit="1", used="0", reserved="0",
                                unknown_reserved="0", currency="USD"),
            protected_reserves=[]))
        RunBudgetSnapshot.objects.create(project=self.project, chat=self.chat,
            run=self.run, revision=0,
            canonical_record=self.record("budget_snapshot", self.initial.model_dump(mode="json")))

    def record(self, kind, payload, *, run=True):
        from querivue_agent.codec import canonical_bytes
        raw = canonical_bytes(payload)
        return ContentRecord.objects.create(project=self.project,
            chat=self.chat if run else None, run=self.run if run else None,
            kind=kind, schema_version=1, canonical_bytes=raw, digest=sha256(raw).digest())

    def prepared(self):
        from querivue_agent.codec import canonical_bytes, record_digest
        from querivue_agent.contracts.budgets import BudgetSnapshot
        from querivue_agent.contracts.records import ModelRequest, ModelReservation

        request_id, invocation_id, reservation_id = uuid4(), uuid4(), uuid4()
        artifact = dict(artifact_id=str(uuid4()), storage_ref=str(uuid4()),
            media_type="application/json", size_bytes=2, sha256="a" * 64,
            environment_manifest_id=None)
        request = ModelRequest.model_validate(dict(request_id=str(request_id),
            invocation_id=str(invocation_id), scope=self.scope, role="answer",
            action_id=None, intake_id=None, attempt=1, invocation_key=str(invocation_id),
            packet_id=str(uuid4()), packet_hash="a" * 64,
            configuration_hash=record_digest("configuration", 1,
                self.config.model_dump(mode="json")), provider=self.provider,
            inference=self.inference, messages=[dict(role="user", content="Question",
                tool_calls=[], tool_call_id=None)], tools=[],
            terminal_schema=dict(name="terminal", version="v1", sha256="a" * 64,
                                 artifact=artifact), application_request=artifact,
            max_input_tokens=10, created_at=timezone.now().isoformat()))
        admitted = timezone.now() - timedelta(seconds=1)
        reservation = ModelReservation.model_validate(dict(reservation_id=str(reservation_id),
            scope=self.scope, request_id=str(request_id), invocation_id=str(invocation_id),
            role="answer", max_input_tokens=10, max_output_tokens=8,
            cost_usd="0.3", admitted_at=admitted.isoformat(),
            expires_at=(admitted + timedelta(seconds=20)).isoformat()))
        data = self.initial.model_dump(mode="json")
        data["revision"] = 1
        data["counters"]["physical_requests"]["used"] = 1
        data["counters"]["logical_invocations"]["used"] = 1
        data["counters"]["input_tokens"]["reserved"] = 10
        data["counters"]["output_tokens"]["reserved"] = 8
        data["cost"]["reserved"] = "0.3"
        snapshot = BudgetSnapshot.model_validate(data)
        evidence = PreparedModelEvidence("a" * 64, "a" * 64, "b" * 64, 10)
        return dict(run_id=self.run.id, owner=self.owner, lease_generation=1,
            run_revision=self.run.revision, request_bytes=canonical_bytes(dict(request)),
            reservation_bytes=canonical_bytes(dict(reservation)),
            snapshot_bytes=canonical_bytes(dict(snapshot)), expected_snapshot_revision=0,
            prepared=evidence)

    def test_atomic_admission_and_exact_replay(self):
        kwargs = self.prepared()
        first = admit_model_request(**kwargs)
        self.assertEqual(admit_model_request(**kwargs).id, first.id)
        self.assertEqual(PhysicalRequest.objects.count(), 1)
        self.assertEqual(BudgetReservation.objects.count(), 1)
        self.assertEqual(RunBudgetSnapshot.objects.count(), 2)
        with self.assertRaises(PublicationRegistrationError):
            admit_model_request(**{**kwargs, "prepared": PreparedModelEvidence(
                "c" * 64, "a" * 64, "b" * 64, 10)})

    def test_claim_is_one_use_and_stale_fence_cannot_send(self):
        physical = admit_model_request(**self.prepared())
        claim = dict(run_id=self.run.id, request_id=physical.id, owner=self.owner,
                     lease_generation=1, run_revision=self.run.revision)
        with self.assertRaisesRegex(PublicationRegistrationError, "stale"):
            claim_model_request(**{**claim, "lease_generation": 2})
        original_config = self.run.configuration_record
        changed = self.config.model_dump(mode="json")
        changed["spend_caps"]["operator"] = "0.4"
        self.run.configuration_record = self.record("configuration", changed, run=False)
        self.run.save(update_fields=("configuration_record",))
        with self.assertRaisesRegex(PublicationRegistrationError, "configuration changed"):
            claim_model_request(**claim)
        self.run.configuration_record = original_config
        self.run.save(update_fields=("configuration_record",))
        self.assertEqual(claim_model_request(**claim).id, physical.id)
        with self.assertRaisesRegex(PublicationRegistrationError, "already claimed"):
            claim_model_request(**claim)

    def test_competing_admissions_cannot_spend_last_operator_cap_twice(self):
        first = self.prepared()
        self.project, self.chat, _, _, self.run = runtime_fixtures.RuntimeSchemaTests().graph(
            suffix="second")
        Run.objects.filter(pk=self.run.pk).update(status=Run.Status.RUNNING,
            owner=self.owner, lease_generation=1,
            lease_expires_at=timezone.now() + timedelta(minutes=4))
        self.run.refresh_from_db()
        self.scope = dict(project_id=str(self.project.id), chat_id=str(self.chat.id),
                          run_id=str(self.run.id), eligible_dataset_ids=[])
        self.run.configuration_record = self.record("configuration",
            self.config.model_dump(mode="json"), run=False)
        self.run.save(update_fields=("configuration_record",))
        budget = self.initial.model_dump(mode="json")
        budget["scope"] = self.scope
        RunBudgetSnapshot.objects.create(project=self.project, chat=self.chat,
            run=self.run, revision=0,
            canonical_record=self.record("budget_snapshot", budget))
        from querivue_agent.contracts.budgets import BudgetSnapshot
        self.initial = BudgetSnapshot.model_validate(budget)
        second = self.prepared()
        start = Barrier(2)

        def attempt(kwargs):
            close_old_connections()
            try:
                start.wait(timeout=10)
                admit_model_request(**kwargs)
                return "admitted"
            except PublicationRegistrationError as exc:
                return str(exc)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, (first, second)))
        self.assertCountEqual(results, ["admitted", "Cumulative spend cap exhausted"])
        self.assertEqual(BudgetReservation.objects.count(), 1)

    def test_unknown_expired_hold_still_consumes_cumulative_cap(self):
        from decimal import Decimal

        admit_model_request(**self.prepared())
        BudgetReservation.objects.update(phase="unknown",
            expires_at=timezone.now() - timedelta(seconds=1))
        with transaction.atomic():
            lock_operator_guard()
            with self.assertRaisesRegex(PublicationRegistrationError, "cap exhausted"):
                assert_spend_headroom(project_id=self.project.id,
                    operator_cap=Decimal("0.3"), project_cap=Decimal("0.3"),
                    additional_cost=Decimal("0.01"))

    def test_wrong_run_canonical_spend_scope_is_rejected(self):
        from decimal import Decimal
        from querivue_agent.codec import canonical_bytes, decode_record
        from querivue_agent.contracts.records import ModelReservation

        admit_model_request(**self.prepared())
        held = BudgetReservation.objects.get(run=self.run)
        record = held.canonical_record
        value = decode_record(bytes(record.canonical_bytes), ModelReservation).model_dump(mode="json")
        value["scope"]["run_id"] = str(uuid4())
        raw = canonical_bytes(value)
        record.canonical_bytes = raw
        record.digest = sha256(raw).digest()
        record.save(update_fields=("canonical_bytes", "digest"))
        with transaction.atomic():
            lock_operator_guard()
            with self.assertRaisesRegex(PublicationRegistrationError, "provenance differs"):
                assert_spend_headroom(project_id=self.project.id,
                    operator_cap=Decimal("1"), project_cap=Decimal("1"),
                    additional_cost=Decimal("0"))

    def test_wrong_scope_rolls_back_without_any_physical_row(self):
        from querivue_agent.codec import canonical_bytes, decode_record
        from querivue_agent.contracts.records import ModelRequest

        kwargs = self.prepared()
        request = decode_record(kwargs["request_bytes"], ModelRequest).model_dump(mode="json")
        request["scope"]["project_id"] = str(uuid4())
        with self.assertRaises(PublicationRegistrationError):
            admit_model_request(**{**kwargs, "request_bytes": canonical_bytes(request)})
        self.assertFalse(PhysicalRequest.objects.exists())
        self.assertEqual(RunBudgetSnapshot.objects.count(), 1)

    def test_model_settlement_preserves_typed_tool_hold(self):
        from querivue_agent.codec import decode_record
        from querivue_agent.contracts.budgets import BudgetSnapshot, ReservationRequest
        from querivue_agent.contracts.records import ModelCompletion as CompletionRecord
        from querivue_agent.contracts.records import ModelUsage

        physical = admit_model_request(**self.prepared())
        counters = dict.fromkeys(("physical_requests", "logical_invocations", "input_tokens",
            "output_tokens", "tool_calls", "query_executions", "dispatch_attempts",
            "active_milliseconds", "wall_milliseconds", "output_bytes", "output_files"), 0)
        counters["tool_calls"] = 1
        tool = ReservationRequest.model_validate(dict(request_id=str(uuid4()),
            scope=self.scope, purpose="tool", counters=counters, cost_usd="0.05",
            expected_revision=1, idempotency_key="tool:one"))
        BudgetReservation.objects.create(project=self.project, chat=self.chat,
            run=self.run, reservation_key=b"tool:one",
            canonical_record=self.record("budget_reservation_request", dict(tool)),
            phase="reserved", revision=1, created_at=timezone.now(),
            expires_at=timezone.now() + timedelta(minutes=1))
        latest = RunBudgetSnapshot.objects.get(run=self.run, revision=1)
        budget = decode_record(bytes(latest.canonical_record.canonical_bytes),
                               BudgetSnapshot).model_dump(mode="json")
        budget["revision"] = 2
        budget["counters"]["tool_calls"]["reserved"] = 1
        budget["cost"]["reserved"] = "0.35"
        RunBudgetSnapshot.objects.create(project=self.project, chat=self.chat,
            run=self.run, revision=2,
            canonical_record=self.record("budget_snapshot", budget))
        completion_id = uuid4()
        artifact = dict(artifact_id=str(uuid4()), storage_ref=str(uuid4()),
            media_type="application/json", size_bytes=2, sha256=sha256(b"{}").hexdigest(),
            environment_manifest_id=None)
        observed = CompletionRecord.model_validate(dict(completion_id=str(completion_id),
            request_id=str(physical.id), invocation_id=str(physical.invocation_id),
            request_hash=bytes(physical.request_hash).hex(), status="completed",
            response_artifact=artifact, provider_request_id=None,
            observed_model_revision=None, stop_reason=None,
            usage=ModelUsage(input_tokens=4, output_tokens=3,
                reasoning_tokens=None, cached_input_tokens=None, cost_usd="0.2",
                raw_usage_ref=None), error_ref=None, recorded_at=timezone.now().isoformat()))
        physical.status = "completed"
        physical.save(update_fields=("status",))
        ModelCompletion.objects.create(id=completion_id, project=self.project,
            chat=self.chat, run=self.run, invocation_id=physical.invocation_id,
            physical_request=physical, status="completed",
            recorded_at=timezone.now(),
            content_record=self.record("model_completion", observed.model_dump(mode="json")))
        model_hold = BudgetReservation.objects.get(run=self.run,
            reservation_key=physical.id.bytes)
        reconcile_model_completion(run_id=self.run.id, reservation_id=model_hold.id,
            owner=self.owner, lease_generation=1, run_revision=self.run.revision)
        updated = RunBudgetSnapshot.objects.get(run=self.run, revision=3)
        result = decode_record(bytes(updated.canonical_record.canonical_bytes), BudgetSnapshot)
        self.assertEqual(result.counters.tool_calls.reserved, 1)
        self.assertEqual(result.cost.reserved, "0.05")
        self.assertEqual(result.cost.used, "0.2")
