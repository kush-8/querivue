"""Durable chart-finalization wake, transport reconciliation, and worker handoff."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID, uuid4

from django.db import transaction
from django.utils import timezone

from .finalization_worker import _codec, _scope_matches, _verified, finalize_prepared_run
from .models import (BudgetReservation, BudgetSettlement, Chat, ContentRecord,
                     ChatVisibility, DeliveryAttempt, DeliveryRecord, FinalCandidate,
                     FinalizationReceipt, Project, Publication, Run, RunBudgetSnapshot,
                     RunSource, SourceDependency, WorkIntent)
from .publication_service import PublicationRegistrationError

MAX_PUBLISH = 5
PUBLISH_LEASE = timedelta(minutes=2)
CLAIM_LEASE = timedelta(minutes=10)


@dataclass(frozen=True)
class DeliveryEnvelope:
    work_id: UUID
    delivery_id: UUID
    publisher_generation: int


def _locked_run(run_id):
    run = Run.objects.filter(pk=run_id).first()
    if run is None:
        raise PublicationRegistrationError("Run unavailable")
    Project.objects.select_for_update().get(pk=run.project_id)
    Chat.objects.select_for_update().get(pk=run.chat_id, project_id=run.project_id)
    return Run.objects.select_for_update().get(pk=run_id, project_id=run.project_id,
                                               chat_id=run.chat_id)


def _current(work, run, now):
    return (Project.objects.filter(pk=run.project_id, lifecycle=Project.Lifecycle.LIVE).exists()
            and Chat.objects.filter(pk=run.chat_id, project_id=run.project_id,
                                    lifecycle=Chat.Lifecycle.LIVE).exists()
            and not run.generated_content_revoked
            and work.project_id == run.project_id and work.chat_id == run.chat_id
            and work.result_record_id is not None
            and work.result_record.project_id == run.project_id
            and work.result_record.chat_id == run.chat_id
            and work.result_record.run_id == run.id
            and work.result_record.lifecycle == ContentRecord.Lifecycle.LIVE
            and work.result_record.kind == "answer"
            and bytes(work.result_record.digest) == bytes(work.payload_digest)
            and work.configuration_record_id == run.configuration_record_id
            and work.run_revision == run.revision and work.run_owner == run.owner
            and work.run_lease_generation == run.lease_generation
            and run.status == Run.Status.FINALIZING and run.final_candidate_id is not None
            and work.result_record.canonical_bytes is not None
            and run.lease_expires_at is not None and run.lease_expires_at > now
            and now < min(run.active_deadline, run.hard_deadline, work.expires_at))


def _accounting_ready(run):
    canonical_bytes, decode_record, BudgetSnapshot, *_ = _codec()
    snapshots = list(RunBudgetSnapshot.objects.filter(project_id=run.project_id,
        chat_id=run.chat_id, run_id=run.id).order_by("-revision")[:2])
    if not snapshots or len(snapshots) > 1 and snapshots[0].revision == snapshots[1].revision:
        return False
    snapshot = snapshots[0]
    budget = _verified(snapshot.canonical_record, BudgetSnapshot, canonical_bytes, decode_record)
    if (not _scope_matches(budget.scope, run) or budget.revision != snapshot.revision
            or any(c.reserved or c.unknown_reserved for c in budget.counters.__dict__.values())
            or Decimal(budget.cost.reserved) != 0
            or Decimal(budget.cost.unknown_reserved) != 0
            ):
        return False
    reservations = list(BudgetReservation.objects.filter(project_id=run.project_id,
        chat_id=run.chat_id, run_id=run.id))
    settlements = BudgetSettlement.objects.filter(project_id=run.project_id,
        chat_id=run.chat_id, run_id=run.id)
    return (all(r.phase == "settled" for r in reservations)
            and set(settlements.values_list("reservation_id", flat=True)) == {r.id for r in reservations})


def _safe_accounting_ready(run):
    try:
        return _accounting_ready(run)
    except PublicationRegistrationError:
        return None


def _completed_publication(work, run, consumer=None):
    publication = Publication.objects.filter(run=run, project_id=run.project_id,
        chat_id=run.chat_id, canonical_result_record_id=work.result_record_id,
        candidate_id=run.final_candidate_id, revoked=False).first()
    return bool(publication and FinalizationReceipt.objects.filter(
        publication=publication).exists() and ChatVisibility.objects.filter(
        project_id=run.project_id, chat_id=run.chat_id,
        event_kind=ChatVisibility.EventKind.PUBLICATION,
        transition_id=publication.id, record_id=work.result_record_id).exists()
        and (consumer is None or DeliveryRecord.objects.filter(
            project_id=run.project_id, chat_id=run.chat_id, run_id=run.id,
            transition_id=publication.id, consumer=consumer).exists()))


def prepare_finalization_intent(*, run_id: UUID, result_bytes: bytes, owner: UUID,
                                lease_generation: int, run_revision: int) -> WorkIntent:
    """Trusted producer persists exact prepared bytes and its logical wake atomically."""
    canonical_bytes, decode_record, _, AnswerResult, _, DirectCandidate, ReviewedCandidate = _codec()
    if not isinstance(result_bytes, bytes) or len(result_bytes) > 2_000_000:
        raise PublicationRegistrationError("invalid result bytes")
    try:
        result = decode_record(result_bytes, AnswerResult)
        if canonical_bytes(dict(result)) != result_bytes:
            raise ValueError("noncanonical result")
    except (TypeError, ValueError) as exc:
        raise PublicationRegistrationError("invalid prepared answer") from exc
    with transaction.atomic():
        run = _locked_run(run_id)
        digest = sha256(result_bytes).digest()
        existing = WorkIntent.objects.filter(run=run, run_revision=run_revision,
                                             kind="finalize_chart").first()
        if existing:
            record = existing.result_record
            sources = {(UUID(d.dataset_id), UUID(d.snapshot_id)) for d in result.dependencies}
            if (existing.project_id != run.project_id or existing.chat_id != run.chat_id
                    or existing.run_owner != owner or existing.run_lease_generation != lease_generation
                    or existing.configuration_record_id != run.configuration_record_id
                    or record.lifecycle != ContentRecord.Lifecycle.LIVE
                    or bytes(existing.payload_digest) != digest
                    or bytes(record.canonical_bytes or b"") != result_bytes
                    or set(SourceDependency.objects.filter(record=record,
                        project_id=run.project_id).values_list("dataset_id", "snapshot_id")) != sources):
                raise PublicationRegistrationError("prepared wake identity differs")
            return existing
        now = timezone.now()
        if (run.status != Run.Status.FINALIZING or run.owner != owner
                or run.generated_content_revoked
                or not Project.objects.filter(pk=run.project_id, lifecycle=Project.Lifecycle.LIVE).exists()
                or not Chat.objects.filter(pk=run.chat_id, lifecycle=Chat.Lifecycle.LIVE).exists()
                or run.lease_generation != lease_generation or run.revision != run_revision
                or run.lease_expires_at is None or run.lease_expires_at <= now
                or now >= min(run.active_deadline, run.hard_deadline)):
            raise PublicationRegistrationError("Run finalization lease is stale")
        candidate = FinalCandidate.objects.filter(pk=run.final_candidate_id,
            project_id=run.project_id, chat_id=run.chat_id, run_id=run.id).first()
        if candidate is None:
            raise PublicationRegistrationError("selected candidate unavailable")
        candidate_record = ContentRecord.objects.filter(pk=candidate.canonical_record_id,
            project_id=run.project_id, chat_id=run.chat_id, run_id=run.id).first()
        typed = _verified(candidate_record, DirectCandidate if candidate.kind == "direct"
                          else ReviewedCandidate, canonical_bytes, decode_record)
        sources = {(UUID(d.dataset_id), UUID(d.snapshot_id)) for d in result.dependencies}
        if (not _scope_matches(result.scope, run) or result.scope != typed.scope
                or result.candidate_id != str(candidate.id) or result.candidate_id != typed.candidate_id
                or typed.kind != candidate.kind
                or typed.source_input_hash != bytes(candidate.source_input_hash).hex()
                or typed.originating_invocation_id != str(candidate.originating_invocation_id)
                or typed.rendering_policy_version.encode() != bytes(candidate.rendering_policy)
                or result.route != candidate.kind or result.completeness != candidate.completeness
                or typed.completeness != candidate.completeness
                or result.content_hash != bytes(candidate.content_hash).hex()
                or result.content_hash != typed.content_hash
                or result.rendered_text != typed.rendered_text
                or result.rendering_policy_version != typed.rendering_policy_version
                or sources != {(UUID(d.dataset_id), UUID(d.snapshot_id)) for d in typed.dependencies}
                or not result.chart_artifact_ids or not sources.issubset(set(
                    RunSource.objects.filter(run=run).values_list("dataset_id", "snapshot_id")))):
            raise PublicationRegistrationError("result and candidate differ")
        if set(SourceDependency.objects.filter(record=candidate_record,
                project_id=run.project_id).values_list("dataset_id", "snapshot_id")) != sources:
            raise PublicationRegistrationError("candidate dependencies differ")
        if candidate.kind == "direct" and (set(result.chart_artifact_ids) !=
                set(typed.action.chart_artifact_ids) or set(result.evidence_ids) !=
                set(typed.action.evidence_ids)):
            raise PublicationRegistrationError("result references differ from candidate")
        record = ContentRecord.objects.create(project_id=run.project_id, chat_id=run.chat_id,
            run=run, kind="answer", schema_version=1, canonical_bytes=result_bytes, digest=digest)
        for dataset_id, snapshot_id in sources:
            SourceDependency.objects.create(project_id=run.project_id, record=record,
                                            dataset_id=dataset_id, snapshot_id=snapshot_id)
        return WorkIntent.objects.create(project_id=run.project_id, chat_id=run.chat_id,
            run=run, result_record=record, configuration_record_id=run.configuration_record_id,
            run_revision=run_revision, run_owner=owner, run_lease_generation=lease_generation,
            payload_digest=digest, due_at=now, expires_at=min(run.active_deadline, run.hard_deadline))


def claim_due_deliveries(*, limit: int, publisher: UUID) -> tuple[DeliveryEnvelope, ...]:
    """Reserve durable publish identities; caller publishes JSON after commit."""
    if not 1 <= limit <= 100:
        raise ValueError("invalid batch limit")
    result = []
    ids = list(WorkIntent.objects.filter(state__in=("pending", "dispatched", "claimed", "waiting_retry"),
        due_at__lte=timezone.now()).order_by("due_at").values_list("id", flat=True)[:limit * 3])
    for work_id in ids:
        if len(result) >= limit:
            break
        with transaction.atomic():
            work = WorkIntent.objects.filter(pk=work_id).first()
            if work is None:
                continue
            run = _locked_run(work.run_id)
            work = WorkIntent.objects.select_for_update().get(pk=work_id)
            now = timezone.now()
            if work.state not in ("pending", "dispatched", "claimed", "waiting_retry") or work.due_at > now:
                continue
            if run.status == Run.Status.COMPLETED and _completed_publication(work, run):
                work.state = "done"
                work.save(update_fields=("state",))
                continue
            if not _current(work, run, now):
                work.state = "obsolete"
            elif work.claim_expires_at and work.claim_expires_at > now:
                continue
            elif work.publish_count >= MAX_PUBLISH:
                work.state = "blocked"
            elif (ready := _safe_accounting_ready(run)) is None:
                work.state = "blocked"
            elif not ready:
                work.state = "waiting_retry"
                work.due_at = min(now + timedelta(seconds=30), work.expires_at)
            else:
                work.publish_count += 1
                work.claim_generation += 1
                work.claim_owner = publisher
                work.claim_expires_at = now + PUBLISH_LEASE
                work.state = "dispatched"
                delivery_id = uuid4()
                payload = f"1:finalize_chart:{work.id}:{delivery_id}".encode()
                DeliveryAttempt.objects.create(id=delivery_id, work=work,
                    publish_attempt=work.publish_count, envelope_digest=sha256(payload).digest(),
                    publisher=publisher, publisher_generation=work.claim_generation,
                    lease_expires_at=work.claim_expires_at)
                result.append(DeliveryEnvelope(work.id, delivery_id, work.claim_generation))
            work.save()
    return tuple(result)


def _mark_delivery(*, delivery_id, publisher, generation, state):
    with transaction.atomic():
        identity = DeliveryAttempt.objects.filter(pk=delivery_id).values_list("work_id", flat=True).first()
        if identity is None:
            return False
        work = WorkIntent.objects.filter(pk=identity).first()
        if work is None:
            return False
        _locked_run(work.run_id)
        work = WorkIntent.objects.select_for_update().get(pk=identity)
        delivery = DeliveryAttempt.objects.select_for_update().filter(pk=delivery_id,
            work_id=identity).first()
        if (delivery is None or delivery.publisher != publisher
                or delivery.publisher_generation != generation
                or delivery.publish_attempt != work.publish_count):
            return False
        if delivery.state == "observed":
            return True
        if (work.state in ("blocked", "obsolete") or
                (work.state != "done" and delivery.lease_expires_at <= timezone.now())):
            return False
        delivery.state = state
        delivery.save(update_fields=("state",))
        return True


def mark_delivery_sent(*, delivery_id: UUID, publisher: UUID, generation: int):
    return _mark_delivery(delivery_id=delivery_id, publisher=publisher, generation=generation, state="sent")


def mark_delivery_unknown(*, delivery_id: UUID, publisher: UUID, generation: int):
    return _mark_delivery(delivery_id=delivery_id, publisher=publisher, generation=generation, state="unknown")


def process_finalization_delivery(*, work_id: UUID, delivery_id: UUID, consumer: str) -> str:
    with transaction.atomic():
        work = WorkIntent.objects.filter(pk=work_id).first()
        if work is None:
            return "missing"
        run = _locked_run(work.run_id)
        work = WorkIntent.objects.select_for_update().get(pk=work_id)
        delivery = DeliveryAttempt.objects.select_for_update().filter(pk=delivery_id,
            work=work).first()
        if delivery is None:
            return "missing"
        if work.state == "done":
            return "done"
        if run.status == Run.Status.COMPLETED and _completed_publication(work, run, consumer):
            work.state = "done"
            work.save(update_fields=("state",))
            return "done"
        if work.state in ("blocked", "obsolete"):
            return work.state
        now = timezone.now()
        if (delivery.publish_attempt != work.publish_count
                or delivery.publisher_generation > work.claim_generation
                or delivery.lease_expires_at <= now):
            return "stale"
        delivery.state = "observed"
        delivery.save(update_fields=("state",))
        if not _current(work, run, now):
            work.state = "obsolete"
            work.save(update_fields=("state",))
            return "obsolete"
        ready = _safe_accounting_ready(run)
        if ready is None:
            work.state = "blocked"
            work.save(update_fields=("state",))
            return "blocked"
        if not ready:
            if work.publish_count >= MAX_PUBLISH:
                work.state = "blocked"
                work.save(update_fields=("state",))
                return "blocked"
            work.state = "waiting_retry"
            work.due_at = min(timezone.now() + timedelta(seconds=30), work.expires_at)
            work.save(update_fields=("state", "due_at"))
            return "waiting_retry"
        if work.state == "claimed" and work.claim_expires_at and work.claim_expires_at > timezone.now():
            return "claimed"
        work.state = "claimed"
        work.claim_owner = uuid4()
        work.claim_generation += 1
        work.claim_expires_at = timezone.now() + CLAIM_LEASE
        generation = work.claim_generation
        work.save(update_fields=("state", "claim_owner", "claim_generation", "claim_expires_at"))
        fence = (run.id, work.result_record_id, run.owner, run.lease_generation, run.revision)
    try:
        finalize_prepared_run(run_id=fence[0], result_record_id=fence[1], owner=fence[2],
            lease_generation=fence[3], run_revision=fence[4], delivery_consumer=consumer)
    except PublicationRegistrationError:
        with transaction.atomic():
            run = _locked_run(fence[0])
            work = WorkIntent.objects.select_for_update().get(pk=work_id)
            if work.state == "claimed" and work.claim_generation == generation:
                work.state = ("obsolete" if not _current(work, run, timezone.now())
                              else "blocked" if work.publish_count >= MAX_PUBLISH
                              else "waiting_retry")
                work.due_at = min(timezone.now() + timedelta(seconds=30), work.expires_at)
                work.claim_expires_at = None
                work.save(update_fields=("state", "due_at", "claim_expires_at"))
        raise
    with transaction.atomic():
        _locked_run(fence[0])
        work = WorkIntent.objects.select_for_update().get(pk=work_id)
        if work.state == "claimed" and work.claim_generation == generation:
            work.state = "done"
            work.claim_expires_at = None
            work.save(update_fields=("state", "claim_expires_at"))
    return "done"
