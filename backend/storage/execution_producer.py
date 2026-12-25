"""Persist a verified same-Run execution success for chart finalization."""

from datetime import datetime
from hashlib import sha256
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from .finalization_worker import _codec, _scope_matches, _verified
from .artifact_download import _source_snapshot_live
from .r2 import ObjectRef
from .models import (Blob, BlobTransfer, Chat, ContentRecord, ExecutionOutcome,
                     OperationIncarnation, Project, RetirementRecord, Run, RunSource,
                     SourceDependency)
from .publication_service import PublicationRegistrationError


def _same_scope(row, run):
    return (row.project_id, row.chat_id, row.run_id) == (run.project_id, run.chat_id, run.id)


def _artifact(ref, run):
    try:
        blob_id = UUID(ref.storage_ref)
    except ValueError as exc:
        raise PublicationRegistrationError("artifact storage identity invalid") from exc
    blob = Blob.objects.filter(pk=blob_id, project_id=run.project_id,
        run_provenance__chat_id=run.chat_id, run_provenance__run_id=run.id,
        state=Blob.State.COMMITTED).select_related("run_provenance").first()
    if (blob is None or blob.sha256 is None or len(blob.sha256) != 32
            or bytes(blob.sha256).hex() != ref.sha256
            or blob.byte_size != ref.size_bytes or blob.media_type != ref.media_type
            or blob.storage_key != ObjectRef.object(run.project_id, blob_id).key
            or blob.revision != blob.run_provenance.staging_revision + 1
            or blob.uploads.exists() or blob.dataset_snapshots.exists()):
        raise PublicationRegistrationError("artifact blob differs")
    provenance = blob.run_provenance
    if not BlobTransfer.objects.filter(project_id=run.project_id, blob=blob,
        owner=provenance.staging_owner, generation=provenance.staging_generation,
        state=BlobTransfer.State.ACKNOWLEDGED, cleanup_intent__isnull=True).exists():
        raise PublicationRegistrationError("artifact transfer is unacknowledged")


def persist_execution_success(*, run_id: UUID, incarnation_id: UUID, outcome_bytes: bytes,
                              owner: UUID, lease_generation: int, run_revision: int) -> ExecutionOutcome:
    """Adopt exact canonical success bytes; a repeat must be byte identical."""
    canonical_bytes, decode_record, _, _, OperationSucceeded, _, _ = _codec()
    from querivue_agent.contracts.records import OperationRequest, RetirementProof

    if not isinstance(outcome_bytes, bytes) or len(outcome_bytes) > 2_000_000:
        raise PublicationRegistrationError("outcome bytes invalid")
    try:
        typed = decode_record(outcome_bytes, OperationSucceeded)
        if canonical_bytes(dict(typed)) != outcome_bytes:
            raise ValueError("noncanonical outcome")
    except (TypeError, ValueError) as exc:
        raise PublicationRegistrationError("outcome bytes invalid") from exc
    with transaction.atomic():
        run = Run.objects.filter(pk=run_id).first()
        if run is None:
            raise PublicationRegistrationError("Run unavailable")
        project = Project.objects.select_for_update().get(pk=run.project_id)
        chat = Chat.objects.select_for_update().get(pk=run.chat_id, project_id=project.id)
        run = Run.objects.select_for_update().get(pk=run_id, project_id=project.id,
                                                  chat_id=chat.id)
        now = timezone.now()
        if (project.lifecycle != Project.Lifecycle.LIVE or chat.lifecycle != Chat.Lifecycle.LIVE
                or run.generated_content_revoked or run.status not in (Run.Status.RUNNING, Run.Status.FINALIZING)
                or run.owner != owner or run.lease_generation != lease_generation
                or run.revision != run_revision or run.lease_expires_at is None
                or run.lease_expires_at <= now or now >= run.active_deadline
                or now >= run.hard_deadline):
            raise PublicationRegistrationError("Run authority is stale")
        incarnation = OperationIncarnation.objects.select_related(
            "operation__action_attempt__action", "operation__action_attempt__task",
            "operation__request_record").filter(pk=incarnation_id,
            project_id=project.id, chat_id=chat.id, run_id=run.id).first()
        if incarnation is None:
            raise PublicationRegistrationError("incarnation unavailable")
        operation = incarnation.operation
        attempt = operation.action_attempt
        action = attempt.action
        if (not all(_same_scope(row, run) for row in (operation, attempt, action, attempt.task))
                or attempt.task_id != action.task_id or attempt.attempt != action.current_attempt
                or attempt.execution_generation != action.execution_generation
                or incarnation.execution_generation != action.execution_generation
                or operation.kind != ("sql_query" if action.type == "sql" else "python_code")
                or action.type not in ("sql", "python")
                or typed.operation_id != str(operation.id) or typed.attempt != attempt.attempt
                or typed.execution_generation != incarnation.execution_generation
                or typed.request_hash != bytes(operation.request_hash).hex()
                or incarnation.status != "completed"):
            raise PublicationRegistrationError("operation identity differs")
        request_record = operation.request_record
        request = _verified(request_record, OperationRequest, canonical_bytes, decode_record)
        if (not _same_scope(request_record, run) or request.operation_id != str(operation.id)
                or not _scope_matches(request.scope, run) or request.task_id != str(attempt.task_id)
                or request.action_id != str(action.id) or request.attempt != attempt.attempt
                or request.execution_generation != incarnation.execution_generation
                or request.kind != operation.kind or request.request_hash != typed.request_hash
                or request.invocation_key.encode() != bytes(operation.invocation_key)
                or datetime.fromisoformat(request.deadline) != operation.deadline):
            raise PublicationRegistrationError("persisted request differs")
        if datetime.fromisoformat(typed.completed_at) > operation.deadline:
            raise PublicationRegistrationError("outcome exceeded operation deadline")
        proof_row = RetirementRecord.objects.select_related("canonical_proof").filter(
            incarnation=incarnation, project_id=project.id, chat_id=chat.id, run_id=run.id).first()
        if proof_row is None or not _same_scope(proof_row.canonical_proof, run):
            raise PublicationRegistrationError("retirement proof unavailable")
        proof = _verified(proof_row.canonical_proof, RetirementProof, canonical_bytes, decode_record)
        if (proof.incarnation_id != str(incarnation.id)
                or datetime.fromisoformat(proof.confirmed_at) != proof_row.confirmed_at
                or proof.environment_manifest_id != request.environment_manifest_id):
            raise PublicationRegistrationError("retirement proof differs")
        sources = set(RunSource.objects.filter(project_id=project.id, chat_id=chat.id,
            run_id=run.id).values_list("dataset_id", "snapshot_id"))
        dependencies = set()
        for item in (*typed.evidence, *typed.charts):
            producer = item.producer
            if (getattr(producer, "kind", None) not in ("sql", "python")
                    or producer.run_id != str(run.id) or producer.operation_id != str(operation.id)
                    or producer.action_id != str(action.id) or producer.attempt != attempt.attempt
                    or producer.kind != action.type or producer.environment_manifest_id != request.environment_manifest_id):
                raise PublicationRegistrationError("output producer differs")
            _artifact(item.artifact, run)
            dependencies.update((UUID(d.dataset_id), UUID(d.snapshot_id)) for d in item.dependencies)
        dependencies.update((UUID(d.dataset_id), UUID(d.snapshot_id)) for d in typed.diagnostics.source_dependencies)
        if not dependencies.issubset(sources):
            raise PublicationRegistrationError("output sources differ")
        for dataset_id, snapshot_id in dependencies:
            if not _source_snapshot_live(project.id, dataset_id, snapshot_id):
                raise PublicationRegistrationError("output source unavailable")
        previous = ExecutionOutcome.objects.select_related("canonical_payload").filter(
            incarnation=incarnation).first()
        if previous is not None:
            if (not _same_scope(previous, run) or previous.status != "succeeded"
                    or bytes(previous.canonical_payload.canonical_bytes or b"") != outcome_bytes):
                raise PublicationRegistrationError("conflicting outcome replay")
            _verified(previous.canonical_payload, OperationSucceeded, canonical_bytes, decode_record)
            return previous
        raw_hash = sha256(outcome_bytes).digest()
        record = ContentRecord.objects.create(project=project, chat=chat, run=run,
            kind="operation_outcome", schema_version=1, canonical_bytes=outcome_bytes,
            digest=raw_hash)
        for dataset_id, snapshot_id in sorted(dependencies):
            SourceDependency.objects.create(project=project, record=record,
                dataset_id=dataset_id, snapshot_id=snapshot_id)
        return ExecutionOutcome.objects.create(project=project, chat=chat, run=run,
            incarnation=incarnation, canonical_payload=record, status="succeeded",
            completed_at=datetime.fromisoformat(typed.completed_at))
