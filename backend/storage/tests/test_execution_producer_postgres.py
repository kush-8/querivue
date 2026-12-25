"""The trusted producer rejects the acceptance fixture's placeholder operation records."""

from importlib.util import find_spec
from unittest import skipUnless

HAS_AGENT = find_spec("querivue_agent") is not None

import json
from hashlib import sha256
from uuid import uuid4

if HAS_AGENT:
    from querivue_agent.codec import canonical_bytes
    from querivue_agent.contracts.records import OperationRequest, OperationSucceeded, RetirementProof
from storage.execution_producer import persist_execution_success
from storage.finalization_worker import finalize_prepared_run
from storage.models import (Blob, BlobRunProvenance, BlobTransfer, ContentRecord,
                            ExecutionOutcome, RetirementRecord, SourceDependency)
from storage.publication_service import PublicationRegistrationError
from storage.r2 import ObjectRef
from storage.tests.test_finalization_worker_postgres import FinalizationWorkerPostgresTests


@skipUnless(HAS_AGENT, "agent codec is not installed in the ordinary backend environment")
class ExecutionProducerPostgresTests(FinalizationWorkerPostgresTests):
    def test_persists_real_operation_and_replays_then_finalizes(self):
        result, _, _ = self.prepare()
        old = ExecutionOutcome.objects.get(run=self.run)
        incarnation = old.incarnation
        operation = incarnation.operation
        attempt = operation.action_attempt
        payload = json.loads(bytes(old.canonical_payload.canonical_bytes))
        old.delete()
        payload["evidence"][0]["producer"] = payload["charts"][0]["producer"]
        evidence_ref = payload["evidence"][0]["artifact"]
        evidence_blob = Blob.objects.create(project=self.project, storage_key="temporary-evidence",
            byte_size=evidence_ref["size_bytes"], sha256=bytes.fromhex(evidence_ref["sha256"]),
            media_type=evidence_ref["media_type"], state=Blob.State.COMMITTED, revision=1)
        evidence_blob.storage_key = ObjectRef.object(self.project.id, evidence_blob.id).key
        evidence_blob.save(update_fields=("storage_key",))
        evidence_ref["storage_ref"] = str(evidence_blob.id)
        BlobTransfer.objects.create(project=self.project, blob=evidence_blob, owner=self.owner,
            generation=1, state=BlobTransfer.State.ACKNOWLEDGED)
        BlobRunProvenance.objects.create(project=self.project, chat=self.chat, run=self.run,
            blob=evidence_blob, staging_owner=self.owner, staging_generation=1,
            staging_revision=0, run_lease_generation=1)
        request = OperationRequest.model_validate(dict(operation_id=str(operation.id),
            scope=self.scope, task_id=str(attempt.task_id), action_id=str(attempt.action_id),
            attempt=1, execution_generation=1, invocation_key="chart-op",
            request_hash=bytes(operation.request_hash).hex(), kind="python_code",
            request=dict(code="print('chart')", input_evidence_ids=[payload["evidence"][0]["evidence_id"]],
                outputs=[payload["charts"][0]["declaration"]]), input_artifacts=[],
            deadline=operation.deadline.isoformat(),
            environment_manifest_id=payload["charts"][0]["producer"]["environment_manifest_id"]))
        request_raw = canonical_bytes(request.model_dump(mode="json"))
        request_record = ContentRecord.objects.create(project=self.project, chat=self.chat,
            run=self.run, kind="operation_request", schema_version=1,
            canonical_bytes=request_raw, digest=sha256(request_raw).digest())
        operation.request_record = request_record
        operation.save(update_fields=("request_record",))
        proof_row = RetirementRecord.objects.get(incarnation=incarnation)
        proof = RetirementProof.model_validate(dict(retirement_id=str(uuid4()),
            sandbox_id="sandbox", incarnation_id=str(incarnation.id),
            confirmed_at=proof_row.confirmed_at.isoformat(), method="process_tree_reaped",
            process_tree_terminated=True, proof_ref=str(uuid4()),
            environment_manifest_id=request.environment_manifest_id))
        proof_raw = canonical_bytes(proof.model_dump(mode="json"))
        proof_record = ContentRecord.objects.create(project=self.project, chat=self.chat,
            run=self.run, kind="retirement_proof", schema_version=1,
            canonical_bytes=proof_raw, digest=sha256(proof_raw).digest())
        proof_row.canonical_proof = proof_record
        proof_row.save(update_fields=("canonical_proof",))
        outcome_raw = canonical_bytes(OperationSucceeded.model_validate(payload).model_dump(mode="json"))
        adopted = persist_execution_success(run_id=self.run.id, incarnation_id=incarnation.id,
            outcome_bytes=outcome_raw, owner=self.owner, lease_generation=1,
            run_revision=self.run.revision)
        self.assertEqual(persist_execution_success(run_id=self.run.id,
            incarnation_id=incarnation.id, outcome_bytes=outcome_raw, owner=self.owner,
            lease_generation=1, run_revision=self.run.revision).id, adopted.id)
        self.assertEqual(SourceDependency.objects.filter(record=adopted.canonical_payload).count(), 1)
        publication = finalize_prepared_run(run_id=self.run.id, result_record_id=result.id,
            owner=self.owner, lease_generation=1, run_revision=self.run.revision,
            delivery_consumer="test")
        self.assertIsNotNone(publication)

    def test_placeholder_request_and_retirement_are_not_adopted(self):
        self.prepare()
        existing = ExecutionOutcome.objects.get(run=self.run)
        with self.assertRaises(PublicationRegistrationError):
            persist_execution_success(run_id=self.run.id,
                incarnation_id=existing.incarnation_id,
                outcome_bytes=bytes(existing.canonical_payload.canonical_bytes),
                owner=self.owner, lease_generation=1, run_revision=self.run.revision)
        self.assertEqual(ExecutionOutcome.objects.filter(run=self.run).count(), 1)

    def test_noncanonical_bytes_are_rejected_before_storage(self):
        with self.assertRaises(PublicationRegistrationError):
            persist_execution_success(run_id=self.run.id, incarnation_id=self.run.id,
                outcome_bytes=b'{"status":"succeeded"}', owner=self.owner,
                lease_generation=1, run_revision=self.run.revision)
        self.assertFalse(ExecutionOutcome.objects.filter(run=self.run).exists())
