"""Artifact registration inside the trusted finalizer's publication transaction.

    The caller owns accounting, review, terminal publication and visibility. It
    must also establish same-Run provenance for every supplied blob upstream;
    writer UUID evidence here is only a fence and does not establish provenance.
    This helper only binds committed objects; it never performs object I/O. The
    caller validates the AnswerResult manifest and candidate association.
"""

from dataclasses import dataclass
from hashlib import sha256
import json
from uuid import UUID

from django.db import connection, transaction
from django.utils import timezone

from .artifact_download import _ancestry_live, _source_snapshot_live
from .models import (ArtifactBinding, Blob, BlobRunProvenance, BlobTransfer, BudgetReservation,
                     BudgetSettlement, Chat, ChatVisibility, ContentRecord, DeliveryRecord,
                     ExecutionOperation, FinalCandidate, FinalizationReceipt, OperationIncarnation, Project,
                     Publication, RetirementRecord, Run, RunBudgetSnapshot, RunSource)
from .r2 import ObjectRef


class PublicationRegistrationError(ValueError):
    pass


@dataclass(frozen=True)
class ArtifactSpec:
    blob_id: UUID
    role: str
    ordinal: int
    byte_size: int
    sha256: bytes
    blob_revision: int


@dataclass(frozen=True)
class ValidatedResultManifest:
    """Trusted upstream codec output bound to one exact persisted result."""

    project_id: UUID
    chat_id: UUID
    run_id: UUID
    candidate_id: UUID
    result_record_id: UUID
    canonical_digest: bytes
    artifacts: tuple[ArtifactSpec, ...]


@dataclass(frozen=True)
class FinalizationResult:
    publication: Publication
    visibility: ChatVisibility
    delivery: DeliveryRecord
    bindings: tuple[ArtifactBinding, ...]


def finalize_publication(*, manifest: ValidatedResultManifest, owner: UUID,
                         lease_generation: int, run_revision: int,
                         budget_snapshot_id: UUID, settlement_ids: tuple[UUID, ...],
                         delivery_consumer: str) -> FinalizationResult:
    """Commit an artifact-bearing, pre-reconciled result and visibility atomically.

    The caller must have validated the canonical AnswerResult with the upstream
    codec before constructing ``manifest``. No external object I/O occurs here.
    """
    if not isinstance(manifest, ValidatedResultManifest) or not delivery_consumer.strip():
        raise PublicationRegistrationError("trusted manifest and delivery consumer required")
    fingerprint = sha256(json.dumps({
        "scope": [str(manifest.project_id), str(manifest.chat_id), str(manifest.run_id)],
        "candidate": str(manifest.candidate_id),
        "result": str(manifest.result_record_id),
        "digest": bytes(manifest.canonical_digest).hex(),
        "artifacts": sorted((str(a.blob_id), a.role, a.ordinal, a.byte_size,
                             bytes(a.sha256).hex(), a.blob_revision) for a in manifest.artifacts),
        "snapshot": str(budget_snapshot_id),
        "settlements": sorted(str(sid) for sid in settlement_ids),
        "consumer": delivery_consumer,
    }, sort_keys=True, separators=(",", ":")).encode()).digest()
    project_id, chat_id, run_id = manifest.project_id, manifest.chat_id, manifest.run_id
    with transaction.atomic():
        project = Project.objects.select_for_update().filter(pk=project_id).first()
        chat = Chat.objects.select_for_update().filter(pk=chat_id, project_id=project_id).first()
        run = Run.objects.select_for_update().filter(pk=run_id, project_id=project_id,
                                                     chat_id=chat_id).first()
        now = timezone.now()
        if (project is None or chat is None or run is None
                or project.lifecycle != Project.Lifecycle.LIVE
                or chat.lifecycle != Chat.Lifecycle.LIVE or run.generated_content_revoked
                or run.final_candidate_id != manifest.candidate_id
                or run.status not in (Run.Status.FINALIZING, Run.Status.COMPLETED)):
            raise PublicationRegistrationError("finalization authority is stale")
        existing = Publication.objects.select_for_update().filter(run_id=run_id).first()
        receipt = FinalizationReceipt.objects.filter(publication_id=existing.id).first() if existing else None
        if existing is not None and (run.status != Run.Status.COMPLETED
                or receipt is None or bytes(receipt.fingerprint) != fingerprint):
            raise PublicationRegistrationError("completed finalization differs")
        if existing is None and (run.status != Run.Status.FINALIZING
                or run.owner != owner or run.lease_generation != lease_generation
                or run.revision != run_revision or run.lease_expires_at is None
                or run.lease_expires_at <= now or now >= run.hard_deadline
                or now >= run.active_deadline):
            raise PublicationRegistrationError("finalization lease is stale")
        if existing is not None:
            if not ChatVisibility.objects.filter(project_id=project_id, chat_id=chat_id,
                    event_kind=ChatVisibility.EventKind.PUBLICATION,
                    transition_id=existing.id,
                    record_id=manifest.result_record_id).exists():
                raise PublicationRegistrationError("terminal visibility is missing")
        record = ContentRecord.objects.filter(pk=manifest.result_record_id,
            project_id=project_id, chat_id=chat_id, run_id=run_id,
            lifecycle=ContentRecord.Lifecycle.LIVE).first()
        if (record is None or record.canonical_bytes is None
                or len(manifest.canonical_digest) != 32
                or bytes(record.digest) != bytes(manifest.canonical_digest)
                or sha256(bytes(record.canonical_bytes)).digest() != bytes(manifest.canonical_digest)):
            raise PublicationRegistrationError("validated result digest differs")
        candidate = FinalCandidate.objects.filter(pk=manifest.candidate_id,
            project_id=project_id, chat_id=chat_id, run_id=run_id).first()
        if candidate is None or candidate.kind not in ("direct", "reviewed"):
            raise PublicationRegistrationError("selected candidate differs")
        if existing is not None and (existing.candidate_id != candidate.id
                or existing.canonical_result_record_id != record.id
                or existing.terminal_kind != candidate.kind or existing.review_id != candidate.review_id):
            raise PublicationRegistrationError("terminal publication differs")
        reservations = list(BudgetReservation.objects.select_for_update().filter(
            project_id=project_id, chat_id=chat_id, run_id=run_id))
        if any(row.phase != "settled" for row in reservations):
            raise PublicationRegistrationError("Run accounting is unresolved")
        actual_settlements = set(BudgetSettlement.objects.filter(project_id=project_id,
            chat_id=chat_id, run_id=run_id).values_list("id", flat=True))
        if (actual_settlements != set(settlement_ids) or len(settlement_ids) != len(actual_settlements)
                or any(not BudgetSettlement.objects.filter(id=sid,
                    reservation_id__in=[r.id for r in reservations]).exists()
                    for sid in actual_settlements)
                or any(not BudgetSettlement.objects.filter(reservation_id=r.id,
                    project_id=project_id, chat_id=chat_id, run_id=run_id).exists()
                    for r in reservations)):
            raise PublicationRegistrationError("accounting proof differs")
        snapshot = RunBudgetSnapshot.objects.filter(pk=budget_snapshot_id,
            project_id=project_id, chat_id=chat_id, run_id=run_id).first()
        if (snapshot is None or not _ancestry_live(snapshot.canonical_record_id,
                project_id, chat_id, run_id, set(), set())
                or any(not _ancestry_live(row.canonical_record_id,
                    project_id, chat_id, run_id, set(), set()) for row in reservations)
                or any(not _ancestry_live(row.canonical_record_id,
                    project_id, chat_id, run_id, set(), set())
                    for row in BudgetSettlement.objects.filter(id__in=actual_settlements))):
            raise PublicationRegistrationError("accounting record unavailable")
        python_incarnations = OperationIncarnation.objects.filter(project_id=project_id,
            chat_id=chat_id, run_id=run_id, operation__kind="python_code")
        if any(not RetirementRecord.objects.filter(project_id=project_id,
                chat_id=chat_id, run_id=run_id, incarnation_id=inc.id).exists()
                for inc in python_incarnations):
            raise PublicationRegistrationError("Python retirement is unresolved")
        if existing is None:
            existing = Publication.objects.create(project_id=project_id, chat_id=chat_id,
                run_id=run_id, terminal_kind=candidate.kind,
                canonical_result_record_id=record.id, candidate_id=candidate.id,
                review_id=candidate.review_id, published_at=now)
        if receipt is None:
            FinalizationReceipt.objects.create(publication=existing, fingerprint=fingerprint)
        bindings = register_publication_artifacts(project_id=project_id, chat_id=chat_id,
            run_id=run_id, publication_id=existing.id, owner=owner,
            lease_generation=lease_generation, run_revision=run_revision,
            artifacts=manifest.artifacts)
        visibility = ChatVisibility.objects.filter(project_id=project_id, chat_id=chat_id,
            event_kind=ChatVisibility.EventKind.PUBLICATION,
            transition_id=existing.id, record_id=record.id).first()
        created_visibility = visibility is None
        if visibility is None:
            if run.status != Run.Status.FINALIZING:
                raise PublicationRegistrationError("terminal publication lacks visibility")
            latest = ChatVisibility.objects.filter(chat_id=chat_id).order_by("-sequence").first()
            if latest is not None and latest.sequence > chat.next_visibility_sequence:
                raise PublicationRegistrationError("visibility sequence is stale")
            chat.next_visibility_sequence += 1
            chat.save(update_fields=("next_visibility_sequence", "updated_at"))
            visibility = ChatVisibility.objects.create(project_id=project_id, chat_id=chat_id,
                sequence=chat.next_visibility_sequence,
                event_kind=ChatVisibility.EventKind.PUBLICATION,
                transition_id=existing.id, record_id=record.id)
            run.status = Run.Status.COMPLETED
            run.owner = None
            run.lease_expires_at = None
            run.revision += 1
            run.save(update_fields=("status", "owner", "lease_expires_at", "revision", "updated_at"))
        deliveries = list(DeliveryRecord.objects.filter(project_id=project_id,
            chat_id=chat_id, run_id=run_id, transition_id=existing.id))
        if deliveries:
            if len(deliveries) != 1 or deliveries[0].consumer != delivery_consumer:
                raise PublicationRegistrationError("delivery identity differs")
            delivery = deliveries[0]
        else:
            if not created_visibility:
                raise PublicationRegistrationError("terminal delivery is missing")
            delivery = DeliveryRecord.objects.create(project_id=project_id,
                chat_id=chat_id, run_id=run_id, transition_id=existing.id,
                consumer=delivery_consumer)
        return FinalizationResult(existing, visibility, delivery, bindings)


def register_publication_artifacts(*, project_id, chat_id, run_id, publication_id,
                                   owner, lease_generation, run_revision, artifacts):
    """Register an exact immutable set before visibility, under the caller's transaction.

    Replaying the same set after visibility returns existing identities. Adding
    or changing bindings after visibility is forbidden.
    """
    if not connection.in_atomic_block:
        raise PublicationRegistrationError("publication transaction required")
    artifacts = tuple(artifacts)
    if not artifacts or len({(a.role, a.ordinal) for a in artifacts}) != len(artifacts):
        raise PublicationRegistrationError("nonempty distinct artifact roles required")
    project = Project.objects.select_for_update().filter(pk=project_id).first()
    chat = Chat.objects.select_for_update().filter(pk=chat_id, project_id=project_id).first()
    run = Run.objects.select_for_update().filter(pk=run_id, project_id=project_id,
                                                 chat_id=chat_id).first()
    now = timezone.now()
    active_finalization = bool(run and run.status == Run.Status.FINALIZING)
    if (project is None or chat is None or run is None
            or project.lifecycle != Project.Lifecycle.LIVE or chat.lifecycle != Chat.Lifecycle.LIVE
            or run.generated_content_revoked or run.status not in (Run.Status.FINALIZING, Run.Status.COMPLETED)
            or (active_finalization and (run.owner != owner
                or run.lease_generation != lease_generation or run.revision != run_revision
                or run.lease_expires_at is None or run.lease_expires_at <= now
                or now >= run.hard_deadline))):
        raise PublicationRegistrationError("publication authority is stale")
    publication = Publication.objects.select_for_update().filter(
        pk=publication_id, project_id=project_id, chat_id=chat_id, run_id=run_id,
        revoked=False).first()
    if (publication is None or publication.terminal_kind not in ("direct", "reviewed")
            or publication.candidate_id is None or publication.candidate_id != run.final_candidate_id):
        raise PublicationRegistrationError("publication is not the selected final result")
    candidate = FinalCandidate.objects.select_for_update().filter(
        pk=publication.candidate_id, project_id=project_id, chat_id=chat_id,
        run_id=run_id, kind=publication.terminal_kind).first()
    if (candidate is None
            or (active_finalization and candidate.valid_until <= now)
            or (candidate.kind == "reviewed" and (candidate.approval_verdict != "approved"
                or candidate.review_id != publication.review_id))
            or (candidate.kind == "direct" and publication.review_id is not None)):
        raise PublicationRegistrationError("final candidate is invalid")
    record = ContentRecord.objects.filter(pk=publication.canonical_result_record_id,
        project_id=project_id, chat_id=chat_id, run_id=run_id,
        lifecycle=ContentRecord.Lifecycle.LIVE).first()
    candidate_record = ContentRecord.objects.filter(pk=candidate.canonical_record_id,
        project_id=project_id, chat_id=chat_id, run_id=run_id,
        lifecycle=ContentRecord.Lifecycle.LIVE).first() if candidate else None
    if (record is None or candidate_record is None or len(record.digest) != 32
            or not _ancestry_live(record.id, project_id, chat_id, run_id, set(), set())
            or not _ancestry_live(candidate_record.id, project_id, chat_id, run_id, set(), set())):
        raise PublicationRegistrationError("canonical result is unavailable")
    sources = list(RunSource.objects.filter(run_id=run_id)[:257])
    if len(sources) > 256 or any(s.project_id != project_id or s.chat_id != chat_id
        or not _source_snapshot_live(project_id, s.dataset_id, s.snapshot_id) for s in sources):
        raise PublicationRegistrationError("run source is unavailable")
    visible = ChatVisibility.objects.filter(project_id=project_id, chat_id=chat_id,
        event_kind=ChatVisibility.EventKind.PUBLICATION,
        transition_id=publication.id, record_id=record.id).exists()
    if not active_finalization and not visible:
        raise PublicationRegistrationError("late artifact registration")
    existing = list(ArtifactBinding.objects.select_for_update().filter(
        publication_id=publication_id, project_id=project_id, chat_id=chat_id,
        run_id=run_id, canonical_record_id=record.id))
    requested = {(a.role, a.ordinal): a for a in artifacts}
    if visible or existing:
        if len(existing) != len(artifacts) or {(b.role, b.ordinal) for b in existing} != set(requested):
            raise PublicationRegistrationError("published artifact set differs")
        for binding in existing:
            spec = requested[binding.role, binding.ordinal]
            if binding.blob_id != spec.blob_id:
                raise PublicationRegistrationError("published artifact identity differs")
    elif ChatVisibility.objects.filter(project_id=project_id, chat_id=chat_id,
            event_kind=ChatVisibility.EventKind.PUBLICATION, record_id=record.id).exists():
        raise PublicationRegistrationError("result is already visible")
    # Validate every object before creating any binding. The caller may catch
    # our exception and still commit its outer transaction.
    checked = []
    for spec in artifacts:
        blob = Blob.objects.select_for_update().filter(pk=spec.blob_id, project_id=project_id).first()
        proof = BlobRunProvenance.objects.filter(blob_id=spec.blob_id,
            project_id=project_id, chat_id=chat_id, run_id=run_id).first()
        if (blob is None or blob.state != Blob.State.COMMITTED
                or blob.storage_key != ObjectRef.object(project_id, spec.blob_id).key
                or blob.byte_size != spec.byte_size or blob.revision != spec.blob_revision
                or (proof is not None and blob.revision != proof.staging_revision + 1)
                or blob.sha256 is None or len(blob.sha256) != 32
                or bytes(blob.sha256) != bytes(spec.sha256)
                or blob.uploads.exists() or blob.dataset_snapshots.exists()
                or ArtifactBinding.objects.filter(blob_id=blob.id).exclude(publication_id=publication_id).exists()
                or proof is None
                or not BlobTransfer.objects.filter(blob_id=blob.id, project_id=project_id,
                    owner=proof.staging_owner if proof else None,
                    generation=proof.staging_generation if proof else None,
                    state=BlobTransfer.State.ACKNOWLEDGED,
                    cleanup_intent__isnull=True).exists()):
            raise PublicationRegistrationError("artifact blob is not a verified run output")
        checked.append((spec, blob))
    result = []
    for spec, blob in checked:
        binding = next((b for b in existing if (b.role, b.ordinal) == (spec.role, spec.ordinal)), None)
        if binding is None:
            if visible:
                raise PublicationRegistrationError("late artifact registration")
            binding = ArtifactBinding.objects.create(project_id=project_id, chat_id=chat_id,
                run_id=run_id, publication_id=publication_id, canonical_record_id=record.id,
                blob_id=blob.id, role=spec.role, ordinal=spec.ordinal)
        result.append(binding)
    return tuple(result)
