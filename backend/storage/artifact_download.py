"""Fail-closed reads of explicitly published, Chat-scoped blob artifacts."""

from contextlib import contextmanager
from uuid import UUID

from django.db import connection, transaction

from .blob_service import _source_snapshot_live
from .models import (ArtifactBinding, Blob, BlobRunProvenance, Chat, ChatVisibility, ContentRecord,
                     Project, Publication, RecordDependency, Run, RunSource, SourceDependency)
from .r2 import ObjectRef


class ArtifactNotFound(Exception):
    pass


class ArtifactGone(Exception):
    pass


def _ancestry_live(record_id, project_id, chat_id, run_id, visiting, checked):
    if record_id in checked:
        return True
    if record_id in visiting or len(checked) + len(visiting) >= 256:
        return False
    record = ContentRecord.objects.filter(pk=record_id, project_id=project_id,
                                         lifecycle=ContentRecord.Lifecycle.LIVE).first()
    if record is None or (record.chat_id, record.run_id) not in ((None, None), (chat_id, None), (chat_id, run_id)):
        return False
    if record.dataset_id is not None or record.snapshot_id is not None:
        return False
    visiting.add(record_id)
    sources = list(SourceDependency.objects.filter(record_id=record_id)[:257])
    inputs = list(RecordDependency.objects.filter(derived_id=record_id)[:257])
    if len(sources) > 256 or len(inputs) > 256:
        return False
    for edge in sources:
        if (edge.project_id != project_id or not RunSource.objects.filter(
            project_id=project_id, chat_id=chat_id, run_id=run_id,
            dataset_id=edge.dataset_id, snapshot_id=edge.snapshot_id,
        ).exists() or not _source_snapshot_live(project_id, edge.dataset_id, edge.snapshot_id)):
            return False
    for edge in inputs:
        if edge.project_id != project_id or not _ancestry_live(edge.input_id, project_id, chat_id, run_id, visiting, checked):
            return False
    visiting.remove(record_id)
    checked.add(record_id)
    return True


def resolve_artifact(project_id: UUID, artifact_id: UUID, chat_id: UUID):
    with transaction.atomic():
        return _resolve_artifact_locked(project_id, artifact_id, chat_id)


def _resolve_artifact_locked(project_id: UUID, artifact_id: UUID, chat_id: UUID):
    # Serialize the authority snapshot with Project deletion and publication transitions.
    project = Project.objects.select_for_update().filter(pk=project_id).first()
    if project is None:
        raise ArtifactNotFound()
    binding = ArtifactBinding.objects.filter(pk=artifact_id, project_id=project_id,
        chat_id=chat_id).select_related("blob", "publication", "publication__candidate").first()
    if binding is None:
        raise ArtifactNotFound()
    if project.lifecycle != Project.Lifecycle.LIVE:
        raise ArtifactGone()
    publication = binding.publication
    if (publication.project_id != project_id or publication.chat_id != chat_id
            or publication.run_id != binding.run_id
            or publication.canonical_result_record_id != binding.canonical_record_id
            or publication.terminal_kind not in ("direct", "reviewed")
            or publication.candidate_id is None
            or publication.candidate.project_id != project_id
            or publication.candidate.chat_id != chat_id
            or publication.candidate.run_id != binding.run_id):
        raise ArtifactNotFound()
    if not Project.objects.filter(pk=project_id, lifecycle=Project.Lifecycle.LIVE).exists() or not Chat.objects.filter(
            pk=chat_id, project_id=project_id, lifecycle=Chat.Lifecycle.LIVE).exists():
        raise ArtifactGone()
    if publication.revoked:
        raise ArtifactGone()
    run = Run.objects.filter(pk=binding.run_id, project_id=project_id, chat_id=chat_id).first()
    if run is None:
        raise ArtifactNotFound()
    if run.generated_content_revoked or run.status != Run.Status.COMPLETED:
        raise ArtifactGone()
    if not ChatVisibility.objects.filter(project_id=project_id, chat_id=chat_id,
            record_id=binding.canonical_record_id, event_kind=ChatVisibility.EventKind.PUBLICATION).exists():
        raise ArtifactNotFound()
    sources = list(RunSource.objects.filter(run_id=run.id)[:257])
    if len(sources) > 256 or any(s.project_id != project_id or s.chat_id != chat_id or not _source_snapshot_live(
            project_id, s.dataset_id, s.snapshot_id) for s in sources):
        raise ArtifactGone()
    if not _ancestry_live(binding.canonical_record_id, project_id, chat_id, run.id, set(), set()):
        raise ArtifactGone()
    blob = binding.blob
    ref = ObjectRef.object(project_id, blob.id)
    if (blob.project_id != project_id or blob.state != Blob.State.COMMITTED
            or blob.sha256 is None or len(blob.sha256) != 32 or blob.storage_key != ref.key
            or blob.uploads.exists() or blob.dataset_snapshots.exists()
            or not BlobRunProvenance.objects.filter(project_id=project_id, chat_id=chat_id,
                run_id=run.id, blob_id=blob.id).exists()):
        raise ArtifactGone()
    return blob, ref


@contextmanager
def open_published_artifact(project_id, artifact_id, chat_id, *, transport):
    if connection.in_atomic_block:
        raise RuntimeError("artifact transport cannot run inside a database transaction")
    blob, ref = resolve_artifact(project_id, artifact_id, chat_id)
    identity = (blob.id, blob.revision, bytes(blob.sha256), blob.byte_size)

    def eligible():
        try:
            current, _ = resolve_artifact(project_id, artifact_id, chat_id)
            return (current.id, current.revision, bytes(current.sha256), current.byte_size) == identity
        except (ArtifactNotFound, ArtifactGone):
            return False

    with transport.open_verified(ref, expected_length=blob.byte_size,
                                 expected_sha256=bytes(blob.sha256), eligible=eligible) as path:
        if not eligible():
            raise ArtifactGone()
        with path.open("rb") as file:
            yield file, blob.byte_size, blob.media_type, eligible
