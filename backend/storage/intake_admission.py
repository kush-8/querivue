"""Trusted Postgres coordination for new-run intake admission.

The guard is operational only; the existing intake and model ledgers are the
authoritative facts used for every admission decision.
"""

import json
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID, uuid4

from django.db import connection, transaction
from django.utils import timezone

from .blob_service import _source_snapshot_live
from .finalization_worker import _verified
from .models import (Chat, ChatVisibility, ContentRecord, Dataset, DatasetAttempt, Intake,
                     IntakeAdmissionEvidence, Message, OperatorGuard, Project,
                     Run, RunBudgetSnapshot, RunSource)


def lock_operator_guard():
    """Lock the singleton before Project, Dataset, Chat, and Run locks.

    Callers must hold a transaction and compute all operator-wide allocations
    from authoritative ledgers while this lock remains held.
    """
    if not connection.in_atomic_block:
        raise ValueError("operator admission requires an atomic transaction")
    return OperatorGuard.objects.select_for_update().get(pk=1)


class IntakeAdmissionError(ValueError):
    pass


def _codec():
    from querivue_agent.codec import canonical_bytes, decode_record
    return canonical_bytes, decode_record


def _verified_record(record, model=None):
    canonical_bytes, decode_record = _codec()
    if record is None or record.lifecycle != ContentRecord.Lifecycle.LIVE or record.canonical_bytes is None:
        raise IntakeAdmissionError("canonical evidence unavailable")
    raw = bytes(record.canonical_bytes)
    if len(raw) > 2_000_000 or sha256(raw).digest() != bytes(record.digest):
        raise IntakeAdmissionError("canonical evidence digest differs")
    if model is None:
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise IntakeAdmissionError("duplicate canonical key")
                result[key] = value
            return result
        try:
            parsed = json.loads(raw, object_pairs_hook=unique)
            if not isinstance(parsed, dict) or canonical_bytes(parsed) != raw:
                raise ValueError("noncanonical evidence")
        except (TypeError, ValueError) as exc:
            raise IntakeAdmissionError("canonical evidence invalid") from exc
        return raw
    return _verified(record, model, canonical_bytes, decode_record)


def _config(record, project_id):
    from querivue_agent.config import RunConfig
    if record is None or record.project_id != project_id or record.chat_id is not None or record.run_id is not None:
        raise IntakeAdmissionError("trusted Project configuration unavailable")
    config = _verified_record(record, RunConfig)
    if config.operational is None or config.spend_caps is None:
        raise IntakeAdmissionError("finite operational and spending caps required")
    return config


def _stored(project, chat, kind, typed, *, run_id=None, record_id=None):
    canonical_bytes, _ = _codec()
    raw = canonical_bytes(dict(typed))
    return ContentRecord.objects.create(id=record_id or uuid4(), project=project, chat=chat,
        run_id=run_id, kind=kind, schema_version=1, canonical_bytes=raw,
        digest=sha256(raw).digest())


def _scope(scope, project_id, chat_id, run_id=None):
    return (scope.project_id == str(project_id) and scope.chat_id == str(chat_id)
            and scope.run_id == (str(run_id) if run_id else None))


def record_intake_receipt(*, project_id: UUID, chat_id: UUID, entry_input_bytes: bytes,
                          submission_key: str, intake_id: UUID, owner: UUID,
                          generation: int, attempt: int, expires_at,
                          configuration_record_id: UUID, target_record_id: UUID | None = None):
    """Persist exact pending receipt, allocating time and cutoff under Chat lock."""
    from querivue_agent.contracts.entry import EntryInput
    from querivue_agent.contracts.records import IntakeReceipt
    from querivue_agent.contracts.common import OwnerFence

    canonical_bytes, decode_record = _codec()
    entry = decode_record(entry_input_bytes, EntryInput)
    if canonical_bytes(dict(entry)) != entry_input_bytes or not _scope(entry.scope, project_id, chat_id):
        raise IntakeAdmissionError("entry input scope or canonical bytes differ")
    if not isinstance(submission_key, str) or not submission_key.strip():
        raise IntakeAdmissionError("submission key invalid")
    with transaction.atomic():
        lock_operator_guard()
        project = Project.objects.select_for_update().get(pk=project_id)
        _config(ContentRecord.objects.filter(pk=configuration_record_id).first(), project_id)
        if project.lifecycle != Project.Lifecycle.LIVE:
            raise IntakeAdmissionError("Project unavailable")
        existing = Intake.objects.filter(project=project, submission_key=submission_key.encode()).first()
        if existing is not None:
            evidence = IntakeAdmissionEvidence.objects.select_related("receipt_record").filter(intake=existing).first()
            if (existing.chat_id != chat_id or existing.target_record_id != target_record_id
                    or evidence is None or _verified_record(existing.original_input) != entry_input_bytes):
                raise IntakeAdmissionError("submission key conflicts with original payload")
            receipt = _verified_record(evidence.receipt_record, IntakeReceipt)
            if (receipt.intake_id != str(existing.id) or receipt.submission_key != submission_key
                    or receipt.input != entry or receipt.original_hash != entry.submission_hash
                    or receipt.fence.owner_id != str(evidence.owner)
                    or receipt.fence.generation != evidence.generation
                    or receipt.fence.attempt != evidence.attempt
                    or receipt.fence.expected_revision != 0
                    or bytes(existing.submission_digest) != sha256(entry_input_bytes).digest()):
                raise IntakeAdmissionError("durable receipt differs from submission")
            return evidence.receipt_record
        chat = Chat.objects.select_for_update().get(pk=chat_id, project=project)
        now = timezone.now()
        if chat.lifecycle != Chat.Lifecycle.LIVE or expires_at <= now:
            raise IntakeAdmissionError("Chat or receipt deadline stale")
        config = _config(ContentRecord.objects.get(pk=configuration_record_id), project_id)
        window = dict(created_at__gt=now - timedelta(minutes=60), created_at__lte=now)
        if (Intake.objects.filter(**window).count() >= config.operational.operator_intakes_per_hour
                or Intake.objects.filter(project=project, **window).count()
                >= config.operational.project_intakes_per_hour):
            raise IntakeAdmissionError("intake rate exhausted")
        target = None
        if target_record_id is not None:
            target = ContentRecord.objects.filter(pk=target_record_id, project=project, chat=chat).first()
            _verified_record(target)
        input_record = ContentRecord.objects.create(project=project, chat=chat, kind="entry_input",
            schema_version=1, canonical_bytes=entry_input_bytes, digest=sha256(entry_input_bytes).digest())
        message = Message.objects.create(project=project, chat=chat, original_content=input_record,
                                         received_at=now, target_content=target)
        intake = Intake.objects.create(id=intake_id, project=project, chat=chat, message=message,
            submission_key=submission_key.encode(), submission_digest=sha256(entry_input_bytes).digest(),
            received_cutoff=chat.next_visibility_sequence, target_record=target,
            original_input=input_record, expires_at=expires_at)
        fence = OwnerFence(scope=entry.scope, subject_kind="intake", subject_id=str(intake.id),
            owner_id=str(owner), generation=generation, attempt=attempt, expected_revision=0,
            lease_expires_at=expires_at.isoformat())
        receipt = IntakeReceipt(intake_id=str(intake.id), submission_key=submission_key,
            input=entry, original_hash=entry.submission_hash, fence=fence,
            entry_question_id=None, outcome=None, created_at=now.isoformat(),
            expires_at=expires_at.isoformat(), status="pending", invocation_ids=[], charge_ref=None)
        receipt_record = _stored(project, chat, "intake_receipt", receipt)
        IntakeAdmissionEvidence.objects.create(intake=intake, project=project, chat=chat,
            receipt_record=receipt_record, owner=owner, generation=generation,
            attempt=attempt, lease_expires_at=expires_at)
        ChatVisibility.objects.create(project=project, chat=chat, sequence=chat.next_visibility_sequence,
            event_kind=ChatVisibility.EventKind.RECEIPT, record=receipt_record, transition_id=intake.id)
        chat.next_visibility_sequence += 1
        chat.revision += 1
        chat.save(update_fields=("next_visibility_sequence", "revision"))
        return receipt_record


def admit_new_run(*, intake_id: UUID, admission_record_id: UUID,
                  configuration_record_id: UUID, context_record_id: UUID,
                  budget_bytes: bytes):
    """Private trusted admission; reserve adequacy requires later live evaluation."""
    from querivue_agent.contracts.budgets import BudgetSnapshot
    from querivue_agent.contracts.records import AdmissionReceipt, IntakeAdmission, IntakeReceipt
    from .admission_accounting import assert_spend_headroom

    from querivue_agent.codec import record_digest
    canonical_bytes, decode_record = _codec()
    budget = decode_record(budget_bytes, BudgetSnapshot)
    if canonical_bytes(dict(budget)) != budget_bytes or budget.revision != 0:
        raise IntakeAdmissionError("initial budget must be canonical revision zero")
    with transaction.atomic():
        lock_operator_guard()
        initial = Intake.objects.filter(pk=intake_id).first()
        if initial is None:
            raise IntakeAdmissionError("intake unavailable")
        project = Project.objects.select_for_update().get(pk=initial.project_id)
        config_record = ContentRecord.objects.filter(pk=configuration_record_id).first()
        config = _config(config_record, project.id)
        admission_record = ContentRecord.objects.filter(pk=admission_record_id).first()
        if (admission_record is None or admission_record.project_id != project.id
                or admission_record.chat_id != initial.chat_id or admission_record.run_id is not None):
            raise IntakeAdmissionError("intake admission evidence scope differs")
        admission = _verified_record(admission_record, IntakeAdmission)
        if admission.target.kind != "new_run":
            raise IntakeAdmissionError("only new_run admission is supported")
        dataset_ids = [UUID(value) for value in admission.scope.eligible_dataset_ids]
        locked_datasets = {value: Dataset.objects.select_for_update().get(pk=value, project=project)
                           for value in sorted(dataset_ids)}
        datasets = [locked_datasets[value] for value in dataset_ids]
        chat = Chat.objects.select_for_update().get(pk=initial.chat_id, project=project)
        intake = Intake.objects.select_for_update().select_related("message", "original_input").get(
            pk=intake_id, project=project, chat=chat)
        evidence = IntakeAdmissionEvidence.objects.select_for_update(of=("self",)).select_related(
            "receipt_record", "admitted_receipt_record").filter(intake=intake).first()
        if evidence is None:
            raise IntakeAdmissionError("durable intake receipt missing")
        original = _verified_record(evidence.receipt_record, IntakeReceipt)
        if (original.intake_id != str(intake.id) or original.input.submission_hash != admission.submission_hash
                or original.original_hash != admission.submission_hash
                or original.input.scope != admission.scope
                or bytes(intake.submission_key).decode() != original.submission_key
                or bytes(intake.submission_digest) != sha256(_verified_record(intake.original_input)).digest()
                or intake.original_input_id != intake.message.original_content_id
                or intake.target_record_id != intake.message.target_content_id
                or intake.target_record_id is not None
                or not _scope(admission.scope, project.id, chat.id)
                or admission.intake_id != str(intake.id)):
            raise IntakeAdmissionError("admission differs from original receipt")
        context = ContentRecord.objects.filter(pk=context_record_id, project=project, chat=chat, run__isnull=True).first()
        if context is None or sha256(_verified_record(context)).hexdigest() != admission.context_hash:
            raise IntakeAdmissionError("pinned context differs")
        if intake.entry_status == Intake.EntryStatus.ADMITTED:
            existing = _verified_record(evidence.admitted_receipt_record, AdmissionReceipt)
            if (evidence.admission_record_id != admission_record_id or existing.admission_id != admission.admission_id
                    or existing.run_id != str(intake.admitted_run_id)
                    or existing.budget != budget or existing.configuration_hash != admission.configuration_hash
                    or evidence.context_record_id != context_record_id
                    or intake.admitted_run.configuration_record_id != configuration_record_id
                    or intake.admitted_run.basis_record_id != intake.original_input_id):
                raise IntakeAdmissionError("admission replay conflicts")
            return evidence.admitted_receipt_record
        now = timezone.now()
        active_deadline = now + timedelta(seconds=config.run_limits.active_seconds)
        hard_deadline = now + timedelta(seconds=config.run_limits.hard_wall_seconds)
        if (project.lifecycle != Project.Lifecycle.LIVE or chat.lifecycle != Chat.Lifecycle.LIVE
                or intake.entry_status not in (Intake.EntryStatus.PENDING, Intake.EntryStatus.WAITING)
                or now >= intake.expires_at or now >= evidence.lease_expires_at
                or admission.fence.owner_id != str(evidence.owner)
                or admission.fence.generation != evidence.generation
                or admission.fence.attempt != evidence.attempt
                or admission.fence.expected_revision != intake.revision
                or admission.fence.lease_expires_at != evidence.lease_expires_at.isoformat()
                or datetime.fromisoformat(admission.accepted_at) < intake.created_at
                or datetime.fromisoformat(admission.accepted_at) > now
                or active_deadline <= now or hard_deadline <= now):
            raise IntakeAdmissionError("intake authority or original deadline stale")
        if (admission.configuration_hash != record_digest(
                    "configuration", 1, config.model_dump(mode="json"))
                or admission.question != original.input.question
                or admission.fence.scope != admission.scope
                or budget.scope.project_id != str(project.id)
                or budget.scope.chat_id != str(chat.id)
                or budget.scope.run_id != admission.target.run_id
                or set(budget.scope.eligible_dataset_ids) != set(admission.scope.eligible_dataset_ids)):
            raise IntakeAdmissionError("configuration or budget scope differs")
        basis = intake.original_input
        if (any(value.used or value.reserved or value.unknown_reserved
                for value in budget.counters.__dict__.values())
                or Decimal(budget.cost.used) or Decimal(budget.cost.reserved)
                or Decimal(budget.cost.unknown_reserved)
                or Decimal(budget.cost.limit) > Decimal(config.spend_caps.run)
                or budget.counters.input_tokens.limit > config.run_limits.input_tokens
                or budget.counters.output_tokens.limit > config.run_limits.output_tokens
                or budget.counters.dispatch_attempts.limit > config.run_limits.dispatch_attempts):
            raise IntakeAdmissionError("initial budget exceeds configured limits or is nonzero")
        if (sum((Decimal(reserve.cost_usd) for reserve in budget.protected_reserves), Decimal("0"))
                > Decimal(budget.cost.limit) or any(
                    sum(getattr(reserve.counters, name) for reserve in budget.protected_reserves)
                    > getattr(budget.counters, name).limit
                    for name in budget.counters.model_fields)):
            raise IntakeAdmissionError("protected reserves exceed budget")
        if len(dataset_ids) != len(set(dataset_ids)) or any(
                not _source_snapshot_live(project.id, dataset.id, dataset.ready_snapshot_id)
                for dataset in datasets):
            raise IntakeAdmissionError("selected source unavailable")
        for dataset in datasets:
            snapshot = dataset.ready_snapshot
            attempt = snapshot.attempt
            if (snapshot.project_id != project.id or snapshot.dataset_id != dataset.id
                    or dataset.current_attempt_id != snapshot.attempt_id
                    or dataset.preparation_phase != Dataset.PreparationPhase.PUBLISHED
                    or attempt.project_id != project.id or attempt.dataset_id != dataset.id
                    or attempt.lifecycle != DatasetAttempt.Lifecycle.SUCCEEDED
                    or attempt.settings_record_id != snapshot.settings_record_id
                    or bytes(attempt.settings_digest or b"") != bytes(snapshot.settings_digest)):
                raise IntakeAdmissionError("selected source scope differs")
            if attempt.manifest_record_id is None or bytes(attempt.manifest_digest or b"") != bytes(
                    attempt.manifest_record.digest):
                raise IntakeAdmissionError("selected source manifest differs")
            _verified_record(attempt.manifest_record)
            for name in ("catalog", "settings", "profile"):
                record = getattr(snapshot, f"{name}_record")
                if record.project_id != project.id or bytes(record.digest) != bytes(getattr(snapshot, f"{name}_digest")):
                    raise IntakeAdmissionError("selected source pin differs")
                _verified_record(record)
        active = Run.objects.filter(status__in=(Run.Status.ADMITTED, Run.Status.RUNNING,
            Run.Status.WAITING, Run.Status.REVIEW, Run.Status.FINALIZING))
        if (active.count() >= config.operational.operator_concurrent_runs
                or active.filter(project=project).count() >= config.operational.project_concurrent_runs):
            raise IntakeAdmissionError("run concurrency exhausted")
        assert_spend_headroom(project_id=project.id, operator_cap=Decimal(config.spend_caps.operator),
                              project_cap=Decimal(config.spend_caps.project), additional_cost=Decimal("0"))
        budget_id = uuid4()
        timer = _stored(project, chat, "run_timer", dict(
            intake_id=str(intake.id), accepted_at=now.isoformat(),
            active_deadline=active_deadline.isoformat(), hard_deadline=hard_deadline.isoformat()))
        run = Run.objects.create(id=UUID(admission.target.run_id), project=project, chat=chat,
            original_intake=intake, original_message=intake.message, basis_record=basis,
            configuration_record=config_record, budget_record_id=budget_id, timer_record=timer,
            cutoff=intake.received_cutoff, active_deadline=active_deadline, hard_deadline=hard_deadline)
        for ordinal, dataset in enumerate(datasets):
            RunSource.objects.create(project=project, chat=chat, run=run, dataset=dataset,
                                     snapshot_id=dataset.ready_snapshot_id, ordinal=ordinal)
        budget_record = ContentRecord.objects.create(id=budget_id, project=project, chat=chat, run=run,
            kind="budget_snapshot", schema_version=1, canonical_bytes=budget_bytes,
            digest=sha256(budget_bytes).digest())
        RunBudgetSnapshot.objects.create(project=project, chat=chat, run=run,
                                         revision=0, canonical_record=budget_record)
        receipt = AdmissionReceipt(receipt_id=str(uuid4()), admission_id=admission.admission_id,
            intake_id=str(intake.id), run_id=str(run.id), scope=budget.scope,
            cutoff_sequence=intake.received_cutoff, budget=budget,
            configuration_hash=admission.configuration_hash, accepted_at=now.isoformat())
        admitted_record = _stored(project, chat, "admission_receipt", receipt, run_id=run.id)
        evidence.admission_record = admission_record
        evidence.context_record = context
        evidence.admitted_receipt_record = admitted_record
        evidence.save(update_fields=("admission_record", "context_record", "admitted_receipt_record"))
        intake.entry_status = Intake.EntryStatus.ADMITTED
        intake.admitted_run = run
        intake.revision += 1
        intake.save(update_fields=("entry_status", "admitted_run", "revision"))
        return admitted_record


def claim_admitted_run(*, run_id: UUID, owner: UUID, expected_revision: int):
    """Claim the initial admitted generation; later recovery has a separate policy."""
    from querivue_agent.contracts.common import OwnerFence, Scope
    from querivue_agent.contracts.records import AdmissionReceipt

    with transaction.atomic():
        lock_operator_guard()
        initial = Run.objects.filter(pk=run_id).first()
        if initial is None:
            raise IntakeAdmissionError("Run unavailable")
        project = Project.objects.select_for_update().get(pk=initial.project_id)
        sources = list(RunSource.objects.filter(run_id=run_id).order_by("ordinal"))
        for dataset_id in sorted(source.dataset_id for source in sources):
            Dataset.objects.select_for_update().get(pk=dataset_id, project=project)
        chat = Chat.objects.select_for_update().get(pk=initial.chat_id, project=project)
        run = Run.objects.select_for_update().select_related("configuration_record").get(
            pk=run_id, project=project, chat=chat)
        evidence = IntakeAdmissionEvidence.objects.select_related("admitted_receipt_record").filter(
            intake_id=run.original_intake_id).first()
        receipt = _verified_record(evidence.admitted_receipt_record, AdmissionReceipt) if evidence else None
        if (receipt is None or receipt.run_id != str(run.id)
                or receipt.cutoff_sequence != run.cutoff
                or receipt.scope.eligible_dataset_ids != [str(source.dataset_id) for source in sources]):
            raise IntakeAdmissionError("Run admission proof differs")
        config = _config(run.configuration_record, project.id)
        now = timezone.now()
        if (project.lifecycle != Project.Lifecycle.LIVE or chat.lifecycle != Chat.Lifecycle.LIVE
                or run.generated_content_revoked or now >= run.active_deadline
                or now >= run.hard_deadline or any(
                    source.project_id != project.id or source.chat_id != chat.id
                    or not _source_snapshot_live(project.id, source.dataset_id, source.snapshot_id)
                    for source in sources)):
            raise IntakeAdmissionError("Run or frozen sources unavailable")
        if run.status == Run.Status.ADMITTED and run.owner is None and run.revision == expected_revision:
            run.status = Run.Status.RUNNING
            run.owner = owner
            run.lease_generation = 1
            run.lease_expires_at = min(now + timedelta(seconds=config.operational.coordinator_lease_seconds),
                                       run.active_deadline, run.hard_deadline)
            run.revision += 1
            run.save(update_fields=("status", "owner", "lease_generation", "lease_expires_at",
                                    "revision", "updated_at"))
        elif not (run.status == Run.Status.RUNNING and run.owner == owner
                  and run.lease_generation == 1 and run.revision == expected_revision + 1
                  and run.lease_expires_at is not None and run.lease_expires_at > now):
            raise IntakeAdmissionError("initial Run claim conflicts")
        scope = Scope(project_id=str(project.id), chat_id=str(chat.id), run_id=str(run.id),
                      eligible_dataset_ids=[str(source.dataset_id) for source in sources])
        return OwnerFence(scope=scope, subject_kind="run", subject_id=str(run.id),
            owner_id=str(owner), generation=1, attempt=1, expected_revision=run.revision,
            lease_expires_at=run.lease_expires_at.isoformat())
