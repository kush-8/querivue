"""Postgres acceptance for the trusted canonical-record finalization path."""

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
    from querivue_agent.contracts.records import AnswerResult, DirectCandidate, OperationSucceeded

from storage.finalization_worker import finalize_prepared_run
from storage.models import (
    Action, ActionAttempt, ArtifactBinding, Blob, BlobRunProvenance, BlobTransfer,
    ChatVisibility, ContentRecord, DeliveryRecord, ExecutionOperation,
    ExecutionOutcome, FinalCandidate, LogicalInvocation, OperationIncarnation,
    Publication, RetirementRecord, Run, RunBudgetSnapshot, RunSource,
    SourceDependency, Task,
)
from storage.publication_service import PublicationRegistrationError
from storage.r2 import ObjectRef
from storage.tests import test_runtime_schema as runtime_fixtures
from storage.models import Dataset


@skipUnless(HAS_AGENT, "agent codec is not installed in the ordinary backend environment")
class FinalizationWorkerPostgresTests(TransactionTestCase):
    def setUp(self):
        fixture = runtime_fixtures.RuntimeSchemaTests()
        self.project, self.chat, _, _, self.run = fixture.graph()
        self.dataset, self.snapshot = fixture.published_graph(self.project)
        source_blob = self.snapshot.prepared_blob
        source_blob.storage_key = ObjectRef.object(self.project.id, source_blob.id).key
        source_blob.save(update_fields=("storage_key",))
        Dataset.objects.filter(pk=self.dataset.pk).update(status=Dataset.Status.READY,
            ready_snapshot=self.snapshot, current_attempt=self.snapshot.attempt)
        RunSource.objects.create(project=self.project, chat=self.chat, run=self.run,
                                 dataset=self.dataset, snapshot=self.snapshot, ordinal=0)
        self.owner = uuid4()
        Run.objects.filter(pk=self.run.pk).update(status=Run.Status.FINALIZING,
            owner=self.owner, lease_generation=1,
            lease_expires_at=timezone.now() + timedelta(minutes=4))
        self.run.refresh_from_db()
        self.scope = dict(project_id=str(self.project.id), chat_id=str(self.chat.id),
                          run_id=str(self.run.id), eligible_dataset_ids=[str(self.dataset.id)])
        self.dependency = dict(dataset_id=str(self.dataset.id), snapshot_id=str(self.snapshot.id))

    def record(self, kind, payload):
        raw = canonical_bytes(payload)
        return ContentRecord.objects.create(project=self.project, chat=self.chat,
            run=self.run, kind=kind, schema_version=1, canonical_bytes=raw,
            digest=sha256(raw).digest())

    def prepare(self):
        evidence_id, chart_id, environment_id = str(uuid4()), str(uuid4()), str(uuid4())
        candidate_id, candidate_hash = uuid4(), sha256(b"answer").digest()
        request = self.record("request", {"text": "request"})
        invocation = LogicalInvocation.objects.create(project=self.project, chat=self.chat,
            run=self.run, role="answer", invocation_key=b"finalization-acceptance",
            canonical_request=request, request_digest=bytes(request.digest))
        typed_candidate = DirectCandidate.model_validate(dict(kind="direct",
            candidate_id=str(candidate_id), scope=self.scope,
            content_hash=candidate_hash.hex(), rendered_text="Answer",
            rendering_policy_version="v1", dependencies=[self.dependency],
            source_input_hash=bytes(request.digest).hex(),
            valid_until=(timezone.now() + timedelta(hours=1)).isoformat(),
            originating_invocation_id=str(invocation.id),
            action=dict(type="direct_answer", basis="evidence",
                evidence_ids=[evidence_id], chart_artifact_ids=[chart_id],
                context_refs=[], blocks=[dict(block_id="direct",
                    kind="general_explanation", spans=[dict(kind="text", text="Answer")],
                    supports=[])], action_id=str(uuid4())),
            completeness="complete", review_status="not_required_direct"))
        candidate_record = self.record("candidate", typed_candidate.model_dump(mode="json"))
        SourceDependency.objects.create(project=self.project, record=candidate_record,
            dataset=self.dataset, snapshot=self.snapshot)
        candidate = FinalCandidate.objects.create(id=candidate_id, project=self.project, chat=self.chat,
            run=self.run, kind="direct", canonical_record=candidate_record,
            originating_invocation=invocation, content_hash=candidate_hash,
            source_input_hash=bytes(request.digest), rendering_policy=b"v1",
            valid_until=timezone.now() + timedelta(hours=1))
        Run.objects.filter(pk=self.run.pk).update(final_candidate=candidate)
        self.run.refresh_from_db()

        blob_bytes = b"\x89PNG\r\n\x1a\nchart"
        blob = Blob.objects.create(project=self.project, storage_key="objects/chart",
            byte_size=len(blob_bytes), sha256=sha256(blob_bytes).digest(),
            media_type="image/png", state=Blob.State.COMMITTED, revision=1)
        blob.storage_key = ObjectRef.object(self.project.id, blob.id).key
        blob.save(update_fields=("storage_key",))
        BlobTransfer.objects.create(project=self.project, blob=blob, owner=self.owner,
            generation=1, state=BlobTransfer.State.ACKNOWLEDGED)
        BlobRunProvenance.objects.create(project=self.project, chat=self.chat,
            run=self.run, blob=blob, staging_owner=self.owner,
            staging_generation=1, staging_revision=0, run_lease_generation=1)

        task = Task.objects.create(project=self.project, chat=self.chat, run=self.run,
            type="analysis", ordinal=0)
        action = Action.objects.create(project=self.project, chat=self.chat, run=self.run,
            task=task, type="python", ordinal=0)
        attempt_record = self.record("attempt", {"attempt": 1})
        attempt = ActionAttempt.objects.create(project=self.project, chat=self.chat,
            run=self.run, task=task, action=action, attempt=1, execution_generation=1,
            record=attempt_record)
        operation = ExecutionOperation.objects.create(project=self.project, chat=self.chat,
            run=self.run, action_attempt=attempt, invocation_key=b"chart-op",
            request_hash=sha256(b"chart-op").digest(), request_record=request,
            deadline=timezone.now() + timedelta(minutes=2), kind="python_code")
        incarnation = OperationIncarnation.objects.create(project=self.project,
            chat=self.chat, run=self.run, operation=operation, ordinal=1,
            execution_generation=1, canonical_record=request, status="completed")
        RetirementRecord.objects.create(project=self.project, chat=self.chat,
            run=self.run, incarnation=incarnation, canonical_proof=request,
            confirmed_at=timezone.now())

        evidence = dict(evidence_id=evidence_id, content_hash="b" * 64,
            artifact=dict(artifact_id=str(uuid4()), storage_ref=str(uuid4()),
                media_type="application/vnd.apache.parquet", size_bytes=1,
                sha256="b" * 64, environment_manifest_id=environment_id),
            columns=[dict(ordinal=0, name="value", original_label="value",
                original_ordinal=0, type=dict(tag="string"), nullable=False)],
            row_count=1, preview=dict(columns=[dict(ordinal=0, name="value",
                original_label="value", original_ordinal=0, type=dict(tag="string"),
                nullable=False)], rows=[["1"]], row_locators=[0], full_row_count=1,
                returned_row_count=1, effective_limit=1, ordering="unspecified",
                truncated=False, shortened_cells=[]),
            producer=dict(kind="sql", run_id=str(self.run.id), action_id=str(action.id),
                operation_id=str(operation.id), attempt=1, sql="SELECT 1", parameters={},
                table_ids=[], input_evidence_ids=[], constraints=dict(metric_definitions={},
                    filters=[], date_windows=[], analysis_timezone="UTC", grain="day", units={}),
                environment_manifest_id=environment_id, policy_version="v1"),
            dependencies=[self.dependency])
        chart = dict(chart_artifact_id=chart_id, artifact=dict(artifact_id=chart_id,
            storage_ref=str(blob.id), media_type="image/png", size_bytes=len(blob_bytes),
            sha256=sha256(blob_bytes).hexdigest(), environment_manifest_id=environment_id),
            declaration=dict(name="chart", kind="chart", title="Chart",
                description="Result chart", series=[dict(label="values", evidence_id=evidence_id,
                    ordering=[], scales={}, columns={"value": "value"})], units={},
                analysis_timezone="UTC", limitations=[]),
            producer=dict(kind="python", run_id=str(self.run.id), action_id=str(action.id),
                operation_id=str(operation.id), attempt=1, script_ref=str(uuid4()),
                script_hash="a" * 64, input_evidence_ids=[evidence_id],
                action_input_evidence_ids=[evidence_id],
                constraints=dict(metric_definitions={}, filters=[], date_windows=[],
                    analysis_timezone="UTC", grain="day", units={}), random_seed=None,
                method_parameters={}, environment_manifest_id=environment_id,
                policy_version="v1"), pixel_width=320, pixel_height=200,
            encoder_version="v1", normalization_version="v1",
            backing_evidence_ids=[evidence_id], dependencies=[self.dependency])
        outcome = OperationSucceeded.model_validate(dict(operation_id=str(operation.id),
            attempt=1, execution_generation=1, request_hash=bytes(operation.request_hash).hex(),
            evidence=[evidence], charts=[chart], diagnostics=dict(stdout="", stderr="",
                stdout_truncated=False, stderr_truncated=False,
                source_dependencies=[self.dependency]),
            completed_at=timezone.now().isoformat(), status="succeeded"))
        outcome_record = self.record("operation_outcome", outcome.model_dump(mode="json"))
        ExecutionOutcome.objects.create(project=self.project, chat=self.chat, run=self.run,
            incarnation=incarnation, canonical_payload=outcome_record, status="succeeded",
            completed_at=timezone.now())

        result = AnswerResult.model_validate(dict(kind="answer", result_id=str(uuid4()),
            scope=self.scope, route="direct", candidate_id=str(candidate.id),
            content_hash=bytes(candidate.content_hash).hex(), completeness="complete",
            rendered_text="Answer", rendering_policy_version="v1", evidence_ids=[evidence_id],
            chart_artifact_ids=[chart_id], dependencies=[self.dependency],
            published_at=timezone.now().isoformat(), review_status="not_required_direct"))
        result_record = self.record("answer", result.model_dump(mode="json"))
        SourceDependency.objects.create(project=self.project, record=result_record,
            dataset=self.dataset, snapshot=self.snapshot)
        counter = dict(limit=10, used=0, reserved=0, unknown_reserved=0)
        counters = {name: dict(counter) for name in (
            "physical_requests", "logical_invocations", "input_tokens", "output_tokens",
            "tool_calls", "query_executions", "dispatch_attempts", "active_milliseconds",
            "wall_milliseconds", "output_bytes", "output_files")}
        budget = BudgetSnapshot.model_validate(dict(scope=self.scope, revision=0,
            counters=counters, cost=dict(limit="10", used="0", reserved="0",
                unknown_reserved="0", currency="USD"), protected_reserves=[]))
        budget_record = self.record("budget_snapshot", budget.model_dump(mode="json"))
        RunBudgetSnapshot.objects.create(project=self.project, chat=self.chat,
            run=self.run, revision=0, canonical_record=budget_record)
        return result_record, blob, budget_record

    def finish(self, result):
        return finalize_prepared_run(run_id=self.run.id, result_record_id=result.id,
            owner=self.owner, lease_generation=1, run_revision=self.run.revision,
            delivery_consumer="web")

    def test_canonical_chart_finalization_and_exact_replay(self):
        result, blob, _ = self.prepare()
        first = self.finish(result)
        self.assertEqual(first.publication.canonical_result_record_id, result.id)
        self.assertEqual(first.bindings[0].blob_id, blob.id)
        self.assertEqual(first.bindings[0].role, "chart")
        self.assertEqual(first.visibility.record_id, result.id)
        self.assertEqual(first.delivery.consumer, "web")
        self.assertEqual(self.finish(result).publication.id, first.publication.id)
        self.assertEqual(Publication.objects.count(), 1)
        self.assertEqual(ArtifactBinding.objects.count(), 1)
        self.assertEqual(ChatVisibility.objects.count(), 1)
        self.assertEqual(DeliveryRecord.objects.count(), 1)

    def test_unresolved_canonical_budget_rejected_atomically(self):
        result, _, budget_record = self.prepare()
        import json
        payload = json.loads(bytes(budget_record.canonical_bytes))
        payload["counters"]["output_files"]["reserved"] = 1
        raw = canonical_bytes(payload)
        budget_record.canonical_bytes = raw
        budget_record.digest = sha256(raw).digest()
        budget_record.save(update_fields=("canonical_bytes", "digest"))
        with self.assertRaisesRegex(PublicationRegistrationError, "budget snapshot is unresolved"):
            self.finish(result)
        self.assertFalse(Publication.objects.exists())
        self.assertFalse(ArtifactBinding.objects.exists())
        self.assertFalse(ChatVisibility.objects.exists())
