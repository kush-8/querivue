"""Durably prepare an admitted execution; the caller sends only after commit.

The matching tool/dispatch reservation producer is a required upstream writer.
This module neither admits budget nor contacts a sandbox.
"""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID, uuid4

from django.db import transaction
from django.utils import timezone

from .artifact_download import _source_snapshot_live
from .finalization_worker import _scope_matches, _verified
from .models import (ActionAttempt, Blob, BudgetReservation, Chat, ContentRecord,
                     Dataset, DatasetSnapshot,
                     ExecutionOperation, OperationIncarnation, Project, Run,
                     RunBudgetSnapshot, RunSource)
from .publication_service import PublicationRegistrationError
from .r2 import ObjectRef


@dataclass(frozen=True)
class PreparedExecution:
    operation_id: UUID
    incarnation_id: UUID
    request_bytes: bytes
    run_revision: int
    tool_reservation_id: UUID
    dispatch_reservation_id: UUID


def prepare_execution(*, run_id: UUID, action_attempt_id: UUID, request_bytes: bytes,
                      tool_reservation_id: UUID, dispatch_reservation_id: UUID,
                      owner: UUID, lease_generation: int, run_revision: int) -> PreparedExecution:
    """Persist exact operation identity after independently admitted capacity.

    Reservation producers bind purpose to operation with idempotency keys
    ``tool:<operation UUID>`` and ``dispatch:<operation UUID>``. Both typed
    ReservationRequest.request_id values equal the operation UUID.
    """
    from querivue_agent.codec import canonical_bytes, decode_record
    from querivue_agent.contracts.budgets import BudgetSnapshot, ReservationRequest
    from querivue_agent.contracts.records import OperationRequest

    if not isinstance(request_bytes, bytes) or len(request_bytes) > 2_000_000:
        raise PublicationRegistrationError("operation request bytes invalid")
    try:
        request = decode_record(request_bytes, OperationRequest)
        if canonical_bytes(dict(request)) != request_bytes:
            raise ValueError("noncanonical request")
        operation_id = UUID(request.operation_id)
        deadline = datetime.fromisoformat(request.deadline)
        if request.kind not in ("sql_query", "python_code"):
            raise ValueError("unsupported operation kind")
    except (TypeError, ValueError) as exc:
        raise PublicationRegistrationError("operation request invalid") from exc
    with transaction.atomic():
        initial = Run.objects.filter(pk=run_id).first()
        if initial is None:
            raise PublicationRegistrationError("Run unavailable")
        project = Project.objects.select_for_update().get(pk=initial.project_id)
        dataset_ids = RunSource.objects.filter(run_id=run_id).values_list("dataset_id", flat=True)
        for dataset_id in sorted(dataset_ids):
            Dataset.objects.select_for_update().get(pk=dataset_id, project=project)
        chat = Chat.objects.select_for_update().get(pk=initial.chat_id, project=project)
        run = Run.objects.select_for_update().get(pk=run_id, project=project, chat=chat)
        now = timezone.now()
        existing = ExecutionOperation.objects.filter(
            run=run, invocation_key=request.invocation_key.encode()).first()
        replay_after_latch = (existing is not None and run.analysis_started
            and run.revision == run_revision + 1)
        if (project.lifecycle != Project.Lifecycle.LIVE or chat.lifecycle != Chat.Lifecycle.LIVE
                or run.status != Run.Status.RUNNING or run.generated_content_revoked
                or run.owner != owner or run.lease_generation != lease_generation
                or (run.revision != run_revision and not replay_after_latch)
                or run.lease_expires_at is None
                or run.lease_expires_at <= now or now >= run.active_deadline
                or now >= run.hard_deadline or deadline <= now
                or deadline > run.active_deadline or deadline > run.hard_deadline):
            raise PublicationRegistrationError("Run authority is stale")
        attempt = ActionAttempt.objects.select_related("action", "task").filter(
            pk=action_attempt_id, project=project, chat=chat, run=run).first()
        if attempt is None:
            raise PublicationRegistrationError("action attempt unavailable")
        action = attempt.action
        if (action.run_id != run.id or action.task_id != attempt.task_id
                or attempt.task.run_id != run.id or action.type not in ("sql", "python")
                or request.kind != ("sql_query" if action.type == "sql" else "python_code")
                or attempt.attempt != action.current_attempt
                or attempt.execution_generation != action.execution_generation
                or request.task_id != str(attempt.task_id)
                or request.action_id != str(action.id)
                or request.attempt != attempt.attempt
                or request.execution_generation != attempt.execution_generation
                or not _scope_matches(request.scope, run)):
            raise PublicationRegistrationError("operation attempt or input scope differs")
        if sha256(canonical_bytes(request.request.model_dump(mode="json"))).hexdigest() != request.request_hash:
            raise PublicationRegistrationError("operation payload hash differs")
        for source in RunSource.objects.filter(run=run, project=project, chat=chat):
            if not _source_snapshot_live(project.id, source.dataset_id, source.snapshot_id):
                raise PublicationRegistrationError("frozen source unavailable")
        frozen_blob_ids = set(DatasetSnapshot.objects.filter(
            project=project, run_sources__run=run).values_list("prepared_blob_id", flat=True))
        for artifact in request.input_artifacts:
            blob_id = UUID(artifact.storage_ref)
            blob = Blob.objects.filter(pk=blob_id, project=project,
                state=Blob.State.COMMITTED).first()
            if (blob is None or blob.sha256 is None
                    or bytes(blob.sha256).hex() != artifact.sha256
                    or blob.byte_size != artifact.size_bytes
                    or blob.media_type != artifact.media_type
                    or blob.storage_key != ObjectRef.object(project.id, blob_id).key):
                raise PublicationRegistrationError("input artifact differs")
            if blob_id not in frozen_blob_ids:
                from .execution_producer import _artifact
                _artifact(artifact, run)
        latest = RunBudgetSnapshot.objects.select_related("canonical_record").filter(
            run=run, project=project, chat=chat).order_by("-revision").first()
        if latest is None:
            raise PublicationRegistrationError("budget snapshot unavailable")
        snapshot = _verified(latest.canonical_record, BudgetSnapshot, canonical_bytes, decode_record)
        if (latest.canonical_record.run_id != run.id or snapshot.revision != latest.revision
                or not _scope_matches(snapshot.scope, run)):
            raise PublicationRegistrationError("budget snapshot differs")
        for purpose, reservation_id in (("tool", tool_reservation_id),
                                        ("dispatch", dispatch_reservation_id)):
            row = BudgetReservation.objects.select_related("canonical_record").filter(
                pk=reservation_id, project=project, chat=chat, run=run,
                intake__isnull=True).first()
            if row is None or row.phase != "reserved" or row.expires_at <= now:
                raise PublicationRegistrationError("execution reservation unavailable")
            typed = _verified(row.canonical_record, ReservationRequest,
                              canonical_bytes, decode_record)
            key = f"{purpose}:{operation_id}"
            if (row.canonical_record.run_id != run.id or typed.purpose != purpose
                    or typed.request_id != str(operation_id)
                    or typed.idempotency_key != key or bytes(row.reservation_key) != key.encode()
                    or not _scope_matches(typed.scope, run)
                    or typed.expected_revision >= latest.revision):
                raise PublicationRegistrationError("execution admission proof differs")
            counter = "tool_calls" if purpose == "tool" else "dispatch_attempts"
            if (getattr(typed.counters, counter) < 1
                    or getattr(snapshot.counters, counter).reserved < getattr(typed.counters, counter)):
                raise PublicationRegistrationError("execution capacity not held")
            if (purpose == "tool" and request.kind == "sql_query"
                    and (typed.counters.query_executions < 1
                         or snapshot.counters.query_executions.reserved
                         < typed.counters.query_executions)):
                raise PublicationRegistrationError("query capacity not held")
        if existing is not None:
            if existing.id != operation_id or existing.action_attempt_id != attempt.id:
                raise PublicationRegistrationError("invocation identity conflicts")
            record = existing.request_record
            _verified(record, OperationRequest, canonical_bytes, decode_record)
            if bytes(record.canonical_bytes) != request_bytes:
                raise PublicationRegistrationError("conflicting operation replay")
            incarnation = OperationIncarnation.objects.select_related("canonical_record").filter(
                operation=existing).order_by("ordinal").first()
            if (incarnation is None or incarnation.ordinal != 1
                    or incarnation.execution_generation != attempt.execution_generation
                    or incarnation.status != "prepared"):
                raise PublicationRegistrationError("operation already dispatched or unresolved")
            identity_bytes = canonical_bytes(dict(incarnation_id=str(incarnation.id),
                operation_id=str(existing.id), ordinal=1,
                execution_generation=attempt.execution_generation, status="prepared"))
            identity = incarnation.canonical_record
            if (identity.lifecycle != ContentRecord.Lifecycle.LIVE
                    or identity.run_id != run.id or identity.kind != "operation_incarnation"
                    or bytes(identity.canonical_bytes or b"") != identity_bytes
                    or bytes(identity.digest) != sha256(identity_bytes).digest()):
                raise PublicationRegistrationError("incarnation identity differs")
            return PreparedExecution(existing.id, incarnation.id, request_bytes, run.revision,
                                     tool_reservation_id, dispatch_reservation_id)
        if ExecutionOperation.objects.filter(pk=operation_id).exists():
            raise PublicationRegistrationError("operation identity conflicts")
        record = ContentRecord.objects.create(project=project, chat=chat, run=run,
            kind="operation_request", schema_version=1, canonical_bytes=request_bytes,
            digest=sha256(request_bytes).digest())
        operation = ExecutionOperation.objects.create(id=operation_id, project=project,
            chat=chat, run=run, action_attempt=attempt,
            invocation_key=request.invocation_key.encode(),
            request_hash=bytes.fromhex(request.request_hash), request_record=record,
            deadline=deadline, kind=request.kind)
        incarnation_id = uuid4()
        identity_bytes = canonical_bytes(dict(incarnation_id=str(incarnation_id),
            operation_id=str(operation_id), ordinal=1,
            execution_generation=attempt.execution_generation, status="prepared"))
        identity = ContentRecord.objects.create(project=project, chat=chat, run=run,
            kind="operation_incarnation", schema_version=1,
            canonical_bytes=identity_bytes, digest=sha256(identity_bytes).digest())
        OperationIncarnation.objects.create(id=incarnation_id, project=project,
            chat=chat, run=run, operation=operation, ordinal=1,
            execution_generation=attempt.execution_generation,
            canonical_record=identity, status="prepared")
        if not run.analysis_started:
            run.analysis_started = True
            run.revision += 1
            run.save(update_fields=("analysis_started", "revision"))
        return PreparedExecution(operation_id, incarnation_id, request_bytes, run.revision,
                                 tool_reservation_id, dispatch_reservation_id)


def claim_execution(*, incarnation_id: UUID, run_id: UUID, action_attempt_id: UUID,
                    request_bytes: bytes, tool_reservation_id: UUID,
                    dispatch_reservation_id: UUID, owner: UUID,
                    lease_generation: int, run_revision: int) -> PreparedExecution:
    """Consume one prepared incarnation before any sandbox or provider effect.

    A running incarnation is unresolved after a lost acknowledgment; callers
    must reconcile it and cannot claim it again.
    """
    with transaction.atomic():
        prepared = prepare_execution(run_id=run_id, action_attempt_id=action_attempt_id,
            request_bytes=request_bytes, tool_reservation_id=tool_reservation_id,
            dispatch_reservation_id=dispatch_reservation_id, owner=owner,
            lease_generation=lease_generation, run_revision=run_revision)
        if prepared.run_revision != run_revision:
            raise PublicationRegistrationError("Run authority is stale")
        if prepared.incarnation_id != incarnation_id:
            raise PublicationRegistrationError("prepared incarnation differs")
        claimed = OperationIncarnation.objects.filter(
            pk=incarnation_id, operation_id=prepared.operation_id,
            run_id=run_id, status="prepared").update(status="running")
        if claimed != 1:
            raise PublicationRegistrationError("operation already claimed")
        return prepared
