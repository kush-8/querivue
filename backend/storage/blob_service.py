from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import BinaryIO
from uuid import UUID, uuid4

from django.db import connection, transaction
from django.db.models import F
from django.utils import timezone

from .models import ArtifactBinding, Blob, BlobRunProvenance, BlobTransfer, Chat, CleanupIntent, ContentRecord, Dataset, DatasetAttempt, DatasetSnapshot, Project, RecordDependency, Run, RunSource, SourceDependency, Upload
from .r2 import ObjectRef, R2Transport


class BlobServiceError(RuntimeError):
    pass


class BlobTransactionError(BlobServiceError):
    pass


class BlobFenceError(BlobServiceError):
    pass


class BlobCleanupBlocked(BlobServiceError):
    pass


class BlobReadDenied(BlobServiceError):
    pass


def _reject_ambient_transaction() -> None:
    if connection.in_atomic_block:
        raise BlobTransactionError("blob effects cannot run inside a database transaction")


def _object_ref(project_id: UUID, blob_id: UUID) -> ObjectRef:
    return ObjectRef.object(project_uuid=project_id, storage_uuid=blob_id)


def authorize_run_output_blob(*, project_id: UUID, chat_id: UUID, run_id: UUID,
                              blob_id: UUID, owner: UUID, lease_generation: int,
                              run_revision: int, staging_generation: int,
                              staging_revision: int) -> BlobRunProvenance:
    """Bind a fresh staging object to its Run before its first external write.

    This is a trusted producer operation. A previously written or committed
    object cannot acquire Run provenance, including after coordinator takeover.
    """
    with transaction.atomic():
        project = Project.objects.select_for_update().filter(pk=project_id).first()
        chat = Chat.objects.select_for_update().filter(pk=chat_id, project_id=project_id).first()
        run = Run.objects.select_for_update().filter(pk=run_id, project_id=project_id,
                                                     chat_id=chat_id).first()
        blob = Blob.objects.select_for_update().filter(pk=blob_id, project_id=project_id).first()
        now = timezone.now()
        if (project is None or chat is None or run is None or blob is None
                or project.lifecycle != Project.Lifecycle.LIVE
                or chat.lifecycle != Chat.Lifecycle.LIVE
                or run.status not in (Run.Status.RUNNING, Run.Status.REVIEW, Run.Status.FINALIZING)
                or run.generated_content_revoked or run.owner != owner
                or run.lease_generation != lease_generation or run.revision != run_revision
                or run.lease_expires_at is None or run.lease_expires_at <= now
                or now >= run.hard_deadline
                or blob.state != Blob.State.STAGING or blob.staging_owner != owner
                or blob.staging_generation != staging_generation
                or blob.revision != staging_revision
                or blob.storage_key != _object_ref(project_id, blob_id).key
                or BlobTransfer.objects.filter(blob_id=blob_id).exists()
                or BlobRunProvenance.objects.filter(blob_id=blob_id).exists()
                or blob.uploads.exists() or blob.dataset_snapshots.exists()
                or CleanupIntent.objects.filter(blob_id=blob_id).exists()):
            raise BlobFenceError("staging output has no fresh Run authority")
        return BlobRunProvenance.objects.create(
            project_id=project_id, chat_id=chat_id, run_id=run_id, blob_id=blob_id,
            staging_owner=owner, staging_generation=staging_generation,
            staging_revision=staging_revision, run_lease_generation=lease_generation,
        )


def _validate_staging_blob(
    blob: Blob,
    *,
    owner: UUID,
    generation: int,
    revision: int,
    expected_key: str,
) -> None:
    if blob.state != Blob.State.STAGING:
        raise BlobFenceError("blob is not staging")
    if blob.staging_owner != owner or blob.staging_generation != generation:
        raise BlobFenceError("staging owner fence is stale")
    if blob.revision != revision:
        raise BlobFenceError("blob revision is stale")
    if blob.storage_key != expected_key:
        raise BlobFenceError("blob storage key is not schema-derived")
    if blob.sha256 is None or len(blob.sha256) != 32:
        raise BlobFenceError("staging blob has no valid SHA-256")


def _staging_is_authorized(
    *,
    project_id: UUID,
    blob_id: UUID,
    owner: UUID,
    generation: int,
    revision: int,
    expected_key: str,
) -> bool:
    proof = BlobRunProvenance.objects.filter(blob_id=blob_id).first()
    return (
        Project.objects.filter(pk=project_id, lifecycle=Project.Lifecycle.LIVE).exists()
        and Blob.objects.filter(
            pk=blob_id,
            project_id=project_id,
            state=Blob.State.STAGING,
            staging_owner=owner,
            staging_generation=generation,
            revision=revision,
            storage_key=expected_key,
        ).exists()
        and BlobTransfer.objects.filter(
            blob_id=blob_id, project_id=project_id, owner=owner,
            generation=generation, state=BlobTransfer.State.ACTIVE,
        ).exists()
        and not CleanupIntent.objects.filter(
            blob_id=blob_id, state__in=(CleanupIntent.State.CLAIMED, CleanupIntent.State.DONE),
        ).exists()
        and (proof is None or _run_output_authorized(proof, owner=owner,
            generation=generation, revision=revision))
    )


def _run_output_authorized(proof: BlobRunProvenance, *, owner: UUID,
                           generation: int, revision: int) -> bool:
    now = timezone.now()
    return (proof.staging_owner == owner and proof.staging_generation == generation
        and proof.staging_revision == revision
        and Chat.objects.filter(pk=proof.chat_id, project_id=proof.project_id,
            lifecycle=Chat.Lifecycle.LIVE).exists()
        and Run.objects.filter(pk=proof.run_id, project_id=proof.project_id,
            chat_id=proof.chat_id, owner=owner,
            lease_generation=proof.run_lease_generation,
            lease_expires_at__gt=now, active_deadline__gt=now,
            hard_deadline__gt=now,
            status__in=(Run.Status.RUNNING, Run.Status.REVIEW,
                        Run.Status.FINALIZING), generated_content_revoked=False).exists())


def commit_staging_blob(
    blob: Blob,
    source: BinaryIO,
    *,
    owner: UUID,
    generation: int,
    expected_revision: int,
    transport: R2Transport,
) -> Blob:
    """Persist and verify one already-authorized staging Blob, then commit its metadata."""

    _reject_ambient_transaction()
    project_id = blob.project_id
    blob_id = blob.pk
    ref = _object_ref(project_id, blob_id)

    with transaction.atomic():
        project = Project.objects.select_for_update().get(pk=project_id)
        locked = Blob.objects.select_for_update().get(pk=blob_id, project_id=project_id)
        if project.lifecycle != Project.Lifecycle.LIVE:
            raise BlobFenceError("project is not live")
        _validate_staging_blob(
            locked,
            owner=owner,
            generation=generation,
            revision=expected_revision,
            expected_key=ref.key,
        )
        provenance = BlobRunProvenance.objects.filter(blob_id=blob_id).first()
        if provenance is not None and (provenance.project_id != project_id
                or provenance.staging_owner != owner
                or provenance.staging_generation != generation
                or provenance.staging_revision != expected_revision
                or not _run_output_authorized(provenance, owner=owner,
                    generation=generation, revision=expected_revision)):
            raise BlobFenceError("Run output staging authority changed")
        expected_length = locked.byte_size
        expected_sha256 = bytes(locked.sha256)
        transfer, created = BlobTransfer.objects.get_or_create(
            project_id=project_id, blob=locked, owner=owner, generation=generation,
        )
        if not created:
            raise BlobFenceError("staging generation already has a write attempt")

    def authorized() -> bool:
        return _staging_is_authorized(
            project_id=project_id,
            blob_id=blob_id,
            owner=owner,
            generation=generation,
            revision=expected_revision,
            expected_key=ref.key,
        )

    transport.put(
        ref,
        source,
        expected_length=expected_length,
        expected_sha256=expected_sha256,
        authorize=authorized,
        require_single_ack=True,
    )
    # A verified synchronous return is positive completion evidence. A crash or
    # ambiguous exception before this transaction leaves ACTIVE and blocks cleanup.
    with transaction.atomic():
        Project.objects.select_for_update().get(pk=project_id)
        Blob.objects.select_for_update().get(pk=blob_id, project_id=project_id)
        BlobTransfer.objects.filter(pk=transfer.pk, state=BlobTransfer.State.ACTIVE).update(
            state=BlobTransfer.State.ACKNOWLEDGED,
            updated_at=timezone.now(),
        )
    with transaction.atomic():
        project = Project.objects.select_for_update().get(pk=project_id)
        locked = Blob.objects.select_for_update().get(pk=blob_id, project_id=project_id)
        if project.lifecycle != Project.Lifecycle.LIVE:
            raise BlobFenceError("project was revoked before blob commit")
        _validate_staging_blob(
            locked,
            owner=owner,
            generation=generation,
            revision=expected_revision,
            expected_key=ref.key,
        )
        provenance = BlobRunProvenance.objects.filter(blob_id=blob_id).first()
        if provenance is not None and not _run_output_authorized(provenance,
                owner=owner, generation=generation, revision=expected_revision):
            raise BlobFenceError("Run output authority was revoked before adoption")
        locked.state = Blob.State.COMMITTED
        locked.revision += 1
        locked.staging_owner = None
        locked.staging_generation = None
        locked.save(
            update_fields=(
                "state",
                "revision",
                "staging_owner",
                "staging_generation",
                "updated_at",
            )
        )
        return locked


def _no_blob_references(blob_id: UUID) -> bool:
    return not Upload.objects.filter(blob_id=blob_id).exists() and not DatasetSnapshot.objects.filter(
        prepared_blob_id=blob_id
    ).exists() and not ArtifactBinding.objects.filter(blob_id=blob_id).exists()


def _abandoned_cleanup_authorized(intent_id: UUID, project_id: UUID, blob_id: UUID, revision: int) -> bool:
    return (
        CleanupIntent.objects.filter(pk=intent_id, project_id=project_id, blob_id=blob_id,
                                     expected_revision=revision, state=CleanupIntent.State.CLAIMED).exists()
        and Blob.objects.filter(pk=blob_id, project_id=project_id, state=Blob.State.ERASED,
                                revision=revision).exists()
        and not BlobTransfer.objects.filter(blob_id=blob_id, state=BlobTransfer.State.ACTIVE).exists()
        and BlobTransfer.objects.filter(blob_id=blob_id, project_id=project_id,
            cleanup_intent_id=intent_id, state=BlobTransfer.State.ACKNOWLEDGED).exists()
        and _no_blob_references(blob_id)
    )


def cleanup_abandoned_staging_blob(blob_id: UUID, *, transport: R2Transport, now=None) -> None:
    """Retire an unreferenced staging generation with a durably acknowledged writer."""
    _reject_ambient_transaction()
    now = timezone.now() if now is None else now
    with transaction.atomic():
        hint = Blob.objects.get(pk=blob_id)
        project = Project.objects.select_for_update().get(pk=hint.project_id)
        blob = Blob.objects.select_for_update().get(pk=blob_id, project=project)
        linked = BlobTransfer.objects.select_for_update().filter(
            blob=blob, cleanup_intent__isnull=False,
        ).select_related("cleanup_intent").first()
        intent = linked.cleanup_intent if linked is not None else None
        if intent is not None and intent.state == CleanupIntent.State.DONE:
            if blob.state == Blob.State.ERASED and blob.revision == intent.expected_revision:
                return
            raise BlobCleanupBlocked("completed cleanup identity changed")
        if intent is None:
            if (project.lifecycle != Project.Lifecycle.LIVE or blob.state != Blob.State.STAGING
                    or blob.created_at > now - timedelta(hours=24) or not _no_blob_references(blob_id)
                    or CleanupIntent.objects.filter(blob=blob).exists()
                    or BlobTransfer.objects.filter(blob=blob, state=BlobTransfer.State.ACTIVE).exists()):
                raise BlobCleanupBlocked("staging object is young, referenced, or has an unproven writer")
            transfer = BlobTransfer.objects.select_for_update().filter(
                blob=blob, project=project, owner=blob.staging_owner,
                generation=blob.staging_generation, state=BlobTransfer.State.ACKNOWLEDGED,
                cleanup_intent__isnull=True,
            ).first()
            if transfer is None:
                raise BlobCleanupBlocked("exact staging generation has no acknowledged writer")
            if transfer.updated_at > now - timedelta(hours=24):
                raise BlobCleanupBlocked("writer acknowledgement is less than 24 hours old")
            ref = _object_ref(project.id, blob.id)
            if blob.storage_key != ref.key:
                raise BlobCleanupBlocked("blob key is not schema-derived")
            blob.state = Blob.State.ERASED
            blob.revision += 1
            blob.staging_owner = None
            blob.staging_generation = None
            blob.save(update_fields=("state", "revision", "staging_owner", "staging_generation", "updated_at"))
            intent = CleanupIntent.objects.create(
                project=project, blob=blob, deletion_transition_id=uuid4(),
                expected_revision=blob.revision, state=CleanupIntent.State.CLAIMED,
            )
            transfer.cleanup_intent = intent
            transfer.save(update_fields=("cleanup_intent", "updated_at"))
        else:
            if (intent.state not in (CleanupIntent.State.WAITING, CleanupIntent.State.CLAIMED)
                    or blob.state != Blob.State.ERASED or blob.revision != intent.expected_revision
                    or not _no_blob_references(blob_id)
                    or linked.project_id != project.id
                    or linked.state != BlobTransfer.State.ACKNOWLEDGED
                    or BlobTransfer.objects.filter(blob=blob, state=BlobTransfer.State.ACTIVE).exists()):
                raise BlobCleanupBlocked("cleanup retry has lost its fence")
            intent.state = CleanupIntent.State.CLAIMED
            intent.save(update_fields=("state",))
            ref = _object_ref(project.id, blob.id)
            if blob.storage_key != ref.key:
                raise BlobCleanupBlocked("blob key is not schema-derived")
        project_id, revision, intent_id = project.id, intent.expected_revision, intent.id

    authorized = lambda: _abandoned_cleanup_authorized(intent_id, project_id, blob_id, revision)
    transport.delete(ref, authorize=authorized, missing_ok_for_revoked_cleanup=True)
    transport.assert_absent(ref, authorize=authorized)
    with transaction.atomic():
        Project.objects.select_for_update().get(pk=project_id)
        Blob.objects.select_for_update().get(pk=blob_id, project_id=project_id)
        if not authorized():
            raise BlobCleanupBlocked("cleanup fence changed before acknowledgement")
        CleanupIntent.objects.filter(pk=intent_id, state=CleanupIntent.State.CLAIMED).update(state=CleanupIntent.State.DONE)


def _source_snapshot_live(project_id: UUID, dataset_id: UUID, snapshot_id: UUID) -> bool:
    snapshot = DatasetSnapshot.objects.filter(
        pk=snapshot_id, project_id=project_id, dataset_id=dataset_id,
        dataset__project_id=project_id, dataset__lifecycle=Dataset.Lifecycle.LIVE,
        dataset__status=Dataset.Status.READY, dataset__ready_snapshot_id=snapshot_id,
        prepared_blob__project_id=project_id, prepared_blob__state=Blob.State.COMMITTED,
    ).select_related("prepared_blob").first()
    if snapshot is None or snapshot.prepared_blob.storage_key != _object_ref(
        project_id, snapshot.prepared_blob_id
    ).key:
        return False
    return all(ContentRecord.objects.filter(
        pk=getattr(snapshot, f"{name}_record_id"), project_id=project_id,
        lifecycle=ContentRecord.Lifecycle.LIVE,
        digest=bytes(getattr(snapshot, f"{name}_digest")),
    ).exists() for name in ("catalog", "settings", "profile"))


def _record_ancestry_live(record_id: UUID, project_id: UUID,
                          visiting: set[UUID], checked: set[UUID]) -> bool:
    if record_id in checked:
        return True
    if record_id in visiting or len(checked) + len(visiting) >= 256:
        return False
    record = ContentRecord.objects.filter(
        pk=record_id, project_id=project_id, lifecycle=ContentRecord.Lifecycle.LIVE,
    ).first()
    if record is None or record.chat_id is not None or record.run_id is not None or (record.dataset_id is not None and not Dataset.objects.filter(
        pk=record.dataset_id, project_id=project_id, lifecycle=Dataset.Lifecycle.LIVE,
    ).exists()):
        return False
    if record.snapshot_id is not None and not _source_snapshot_live(
        project_id, record.dataset_id, record.snapshot_id,
    ):
        return False
    visiting.add(record_id)
    source_edges = list(SourceDependency.objects.filter(record_id=record_id)[:257])
    record_edges = list(RecordDependency.objects.filter(derived_id=record_id)[:257])
    if len(source_edges) > 256 or len(record_edges) > 256:
        return False
    for edge in source_edges:
        if (edge.project_id != project_id or not _source_snapshot_live(
                project_id, edge.dataset_id, edge.snapshot_id)):
            return False
    for edge in record_edges:
        if edge.project_id != project_id or not _record_ancestry_live(
                edge.input_id, project_id, visiting, checked):
            return False
    visiting.remove(record_id)
    checked.add(record_id)
    return True


@transaction.atomic
def _read_blob_binding(project_id: UUID, binding: str, binding_id: UUID,
                       chat_id: UUID | None, run_id: UUID | None) -> Blob:
    if not Project.objects.select_for_update().filter(pk=project_id, lifecycle=Project.Lifecycle.LIVE).exists():
        raise BlobReadDenied("project is unavailable")
    if binding == "upload":
        if chat_id is not None or run_id is not None:
            raise BlobReadDenied("upload reads require project scope only")
        upload = Upload.objects.filter(
            pk=binding_id, project_id=project_id,
            retention_state=Upload.RetentionState.RETAINED,
            quota_state=Upload.QuotaState.RETAINED,
        ).select_related("blob").first()
        blob = upload.blob if upload is not None else None
    elif binding == "prepared_snapshot":
        if chat_id is None or run_id is None:
            raise BlobReadDenied("prepared snapshot requires a trusted chat and run")
        if not Chat.objects.filter(pk=chat_id, project_id=project_id,
                                   lifecycle=Chat.Lifecycle.LIVE).exists():
            raise BlobReadDenied("chat is unavailable")
        if not Run.objects.filter(
            pk=run_id, chat_id=chat_id, project_id=project_id,
            generated_content_revoked=False,
            status__in=(Run.Status.ADMITTED, Run.Status.RUNNING, Run.Status.WAITING,
                        Run.Status.REVIEW, Run.Status.FINALIZING, Run.Status.COMPLETED),
        ).exists():
            raise BlobReadDenied("run is unavailable")
        snapshot = DatasetSnapshot.objects.filter(
            pk=binding_id, project_id=project_id,
            dataset__project_id=project_id, dataset__lifecycle=Dataset.Lifecycle.LIVE,
            dataset__status=Dataset.Status.READY,
            dataset__ready_snapshot_id=binding_id,
            attempt__project_id=project_id, attempt__dataset_id=F("dataset_id"),
            attempt__lifecycle=DatasetAttempt.Lifecycle.SUCCEEDED,
        ).select_related("prepared_blob").first()
        if snapshot is None or not RunSource.objects.filter(
            project_id=project_id, chat_id=chat_id, run_id=run_id,
            dataset_id=snapshot.dataset_id, snapshot_id=snapshot.id,
        ).exists():
            raise BlobReadDenied("run has no exact live snapshot source")
        sources = list(RunSource.objects.filter(run_id=run_id)[:257])
        if len(sources) > 256 or not all(
            source.project_id == project_id and source.chat_id == chat_id
            and _source_snapshot_live(project_id, source.dataset_id, source.snapshot_id)
            for source in sources
        ):
            raise BlobReadDenied("frozen run source was revoked")
        checked: set[UUID] = set()
        for name in ("catalog", "settings", "profile"):
            record_id = getattr(snapshot, f"{name}_record_id")
            digest = bytes(getattr(snapshot, f"{name}_digest"))
            record = ContentRecord.objects.filter(
                pk=record_id, project_id=project_id, dataset_id=snapshot.dataset_id,
                lifecycle=ContentRecord.Lifecycle.LIVE,
                digest=digest,
            ).first() if name != "settings" else ContentRecord.objects.filter(
                pk=record_id, project_id=project_id,
                lifecycle=ContentRecord.Lifecycle.LIVE, digest=digest,
            ).first()
            if (record is None or record.chat_id is not None or record.run_id is not None
                    or record.dataset_id not in (None, snapshot.dataset_id)
                    or record.snapshot_id not in (None, snapshot.id)
                    or not _record_ancestry_live(record_id, project_id, set(), checked)):
                raise BlobReadDenied("snapshot record ancestry is unavailable")
        blob = snapshot.prepared_blob
    else:
        raise BlobReadDenied("unsupported artifact binding")
    if (blob is None or blob.project_id != project_id or blob.state != Blob.State.COMMITTED
            or blob.sha256 is None or len(blob.sha256) != 32
            or blob.storage_key != _object_ref(project_id, blob.id).key):
        raise BlobReadDenied("artifact blob is unavailable")
    return blob


@contextmanager
def open_governed_blob(project_id: UUID, *, binding: str, binding_id: UUID,
                       transport: R2Transport, chat_id: UUID | None = None,
                       run_id: UUID | None = None):
    """Yield verified private chunks for an exact trusted caller scope and binding."""
    _reject_ambient_transaction()
    blob = _read_blob_binding(project_id, binding, binding_id, chat_id, run_id)
    blob_id, revision = blob.id, blob.revision

    def eligible() -> bool:
        try:
            current = _read_blob_binding(project_id, binding, binding_id, chat_id, run_id)
            return current.id == blob_id and current.revision == revision
        except BlobReadDenied:
            return False

    with transport.open_verified(
        _object_ref(project_id, blob_id), expected_length=blob.byte_size,
        expected_sha256=bytes(blob.sha256), eligible=eligible,
    ) as path:
        if not eligible():
            raise BlobReadDenied("artifact was revoked before exposure")

        def chunks():
            with path.open("rb") as stream:
                while True:
                    if not eligible():
                        raise BlobReadDenied("artifact was revoked during exposure")
                    chunk = stream.read(1024 * 1024)
                    if not chunk:
                        break
                    if not eligible():
                        raise BlobReadDenied("artifact was revoked during exposure")
                    yield chunk

        stream = chunks()
        try:
            yield stream
        finally:
            stream.close()


def _cleanup_is_authorized(
    intent_id: UUID,
    project_id: UUID,
    blob_id: UUID,
    expected_revision: int,
    transfer_is_inactive: Callable[[], bool],
) -> bool:
    return (
        transfer_is_inactive() is True
        and Project.objects.filter(
            pk=project_id,
            lifecycle=Project.Lifecycle.DELETING,
        ).exists()
        and CleanupIntent.objects.filter(
            pk=intent_id,
            project_id=project_id,
            blob_id=blob_id,
            expected_revision=expected_revision,
            state=CleanupIntent.State.CLAIMED,
        ).exists()
        and Blob.objects.filter(
            pk=blob_id,
            project_id=project_id,
            state=Blob.State.ERASED,
            revision=expected_revision,
            staging_owner__isnull=True,
            staging_generation__isnull=True,
        ).exists()
        and not Blob.objects.filter(pk=blob_id, uploads__isnull=False).exists()
        and not Blob.objects.filter(pk=blob_id, dataset_snapshots__isnull=False).exists()
    )


def cleanup_synthetic_revoked_blob(
    intent_id: UUID,
    *,
    transport: R2Transport,
    transfer_is_inactive: Callable[[], bool],
) -> None:
    """Retire a smoke object whose in-process writer is positively known to be finished.

    Production cleanup remains disabled until a durable active-transfer authority exists.
    """

    _reject_ambient_transaction()
    if transfer_is_inactive() is not True:
        raise BlobCleanupBlocked("synthetic transfer is not proven inactive")
    intent_hint = CleanupIntent.objects.select_related("blob").get(pk=intent_id)
    if intent_hint.blob_id is None:
        raise BlobCleanupBlocked("cleanup intent does not target a blob")

    project_id = intent_hint.project_id
    blob_id = intent_hint.blob_id
    expected_revision = intent_hint.expected_revision
    with transaction.atomic():
        project = Project.objects.select_for_update().get(pk=project_id)
        blob = Blob.objects.select_for_update().get(pk=blob_id, project_id=project_id)
        intent = CleanupIntent.objects.select_for_update().get(
            pk=intent_id,
            project_id=project_id,
            blob_id=blob_id,
        )
        if intent.state not in (CleanupIntent.State.WAITING, CleanupIntent.State.CLAIMED):
            raise BlobCleanupBlocked("cleanup intent is not pending")
        if project.lifecycle != Project.Lifecycle.DELETING:
            raise BlobCleanupBlocked("synthetic project is not irreversibly revoking")
        if blob.state != Blob.State.ERASED or blob.revision != expected_revision:
            raise BlobCleanupBlocked("blob is not irreversibly revoked at the expected revision")
        if blob.staging_owner is not None or blob.staging_generation is not None:
            raise BlobCleanupBlocked("blob still has an active staging owner")
        if blob.uploads.exists() or blob.dataset_snapshots.exists():
            raise BlobCleanupBlocked("blob still has authoritative references")
        intent.state = CleanupIntent.State.CLAIMED
        intent.save(update_fields=("state",))
        ref = _object_ref(project_id, blob_id)
        if blob.storage_key != ref.key:
            raise BlobCleanupBlocked("blob storage key is not schema-derived")

    transport.delete(
        ref,
        authorize=lambda: _cleanup_is_authorized(
            intent_id,
            project_id,
            blob_id,
            expected_revision,
            transfer_is_inactive,
        ),
        missing_ok_for_revoked_cleanup=True,
    )
    transport.assert_absent(
        ref,
        authorize=lambda: _cleanup_is_authorized(
            intent_id,
            project_id,
            blob_id,
            expected_revision,
            transfer_is_inactive,
        ),
    )

    with transaction.atomic():
        Project.objects.select_for_update().get(
            pk=project_id,
            lifecycle=Project.Lifecycle.DELETING,
        )
        Blob.objects.select_for_update().get(
            pk=blob_id,
            project_id=project_id,
            state=Blob.State.ERASED,
            revision=expected_revision,
        )
        intent = CleanupIntent.objects.select_for_update().get(
            pk=intent_id,
            project_id=project_id,
            blob_id=blob_id,
            expected_revision=expected_revision,
            state=CleanupIntent.State.CLAIMED,
        )
        intent.state = CleanupIntent.State.DONE
        intent.save(update_fields=("state",))
