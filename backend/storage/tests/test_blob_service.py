import hashlib
import tempfile
from contextlib import contextmanager
from datetime import timedelta
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from storage.blob_service import (
    BlobCleanupBlocked,
    BlobFenceError,
    BlobReadDenied,
    BlobTransactionError,
    cleanup_synthetic_revoked_blob,
    cleanup_abandoned_staging_blob,
    commit_staging_blob,
    open_governed_blob,
)
from storage.models import Blob, BlobTransfer, CleanupIntent, Dataset, DatasetAttempt, Project, RecordDependency, RunSource, SourceDependency, Upload
from storage.r2 import ObjectRef, R2Config, R2IntegrityError
from storage.tests import test_runtime_schema as runtime_fixtures


PAYLOAD = b"private-r2-test-payload"
DIGEST = hashlib.sha256(PAYLOAD).digest()


class FakeTransport:
    def __init__(self, *, put_error=None, after_put=None):
        self.put_error = put_error
        self.after_put = after_put
        self.puts = []
        self.deletes = []
        self.absence_checks = []

    def put(self, ref, source, *, expected_length, expected_sha256, authorize,
            require_single_ack=False):
        assert not connection.in_atomic_block
        assert authorize() is True
        body = source.read()
        self.puts.append((ref, body, expected_length, bytes(expected_sha256)))
        if self.put_error is not None:
            raise self.put_error
        if self.after_put is not None:
            self.after_put()

    def delete(self, ref, *, authorize, missing_ok_for_revoked_cleanup=False):
        assert not connection.in_atomic_block
        assert authorize() is True
        self.deletes.append((ref, missing_ok_for_revoked_cleanup))

    def assert_absent(self, ref, *, authorize):
        assert not connection.in_atomic_block
        assert authorize() is True
        self.absence_checks.append(ref)

    @contextmanager
    def open_verified(self, ref, *, expected_length, expected_sha256, eligible):
        assert not connection.in_atomic_block
        assert eligible() is True
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "object"
            path.write_bytes(PAYLOAD)
            assert eligible() is True
            yield path


class BlobServiceTests(TransactionTestCase):
    def prepared_read_graph(self):
        fixture = runtime_fixtures.RuntimeSchemaTests()
        project, chat, _, _, run = fixture.graph()
        dataset, snapshot = fixture.published_graph(project)
        blob = snapshot.prepared_blob
        blob.storage_key = ObjectRef.object(project.id, blob.id).key
        blob.byte_size = len(PAYLOAD)
        blob.sha256 = DIGEST
        blob.save(update_fields=("storage_key", "byte_size", "sha256"))
        DatasetAttempt.objects.filter(pk=snapshot.attempt_id).update(lifecycle=DatasetAttempt.Lifecycle.SUCCEEDED)
        Dataset.objects.filter(pk=dataset.id).update(
            status=Dataset.Status.READY, ready_snapshot=snapshot, current_attempt=snapshot.attempt,
            preparation_phase=Dataset.PreparationPhase.PUBLISHED,
        )
        source = RunSource.objects.create(project=project, chat=chat, run=run,
                                          dataset=dataset, snapshot=snapshot, ordinal=0)
        return project, chat, run, dataset, snapshot, source

    def staging_blob(self, *, storage_key=None):
        project = Project.objects.create(name=b"blob-service-test")
        owner = uuid4()
        blob_id = uuid4()
        ref = ObjectRef.object(project_uuid=project.id, storage_uuid=blob_id)
        blob = Blob.objects.create(
            id=blob_id,
            project=project,
            storage_key=ref.key if storage_key is None else storage_key,
            byte_size=len(PAYLOAD),
            sha256=DIGEST,
            media_type="application/octet-stream",
            staging_owner=owner,
            staging_generation=3,
        )
        return project, blob, owner, ref

    def cleanup_target(self):
        project = Project.objects.create(
            name=b"synthetic-r2-smoke",
            lifecycle=Project.Lifecycle.DELETING,
        )
        blob_id = uuid4()
        ref = ObjectRef.object(project_uuid=project.id, storage_uuid=blob_id)
        blob = Blob.objects.create(
            id=blob_id,
            project=project,
            storage_key=ref.key,
            byte_size=len(PAYLOAD),
            sha256=DIGEST,
            media_type="application/octet-stream",
            state=Blob.State.ERASED,
            revision=2,
        )
        intent = CleanupIntent.objects.create(
            project=project,
            deletion_transition_id=uuid4(),
            blob=blob,
            expected_revision=2,
        )
        return project, blob, intent, ref

    def test_commit_uses_schema_key_and_integrity_then_clears_staging_fence(self):
        _, blob, owner, ref = self.staging_blob()
        transport = FakeTransport()

        committed = commit_staging_blob(
            blob,
            BytesIO(PAYLOAD),
            owner=owner,
            generation=3,
            expected_revision=0,
            transport=transport,
        )

        self.assertEqual(transport.puts, [(ref, PAYLOAD, len(PAYLOAD), DIGEST)])
        self.assertEqual(committed.state, Blob.State.COMMITTED)
        self.assertEqual(committed.revision, 1)
        self.assertIsNone(committed.staging_owner)
        self.assertIsNone(committed.staging_generation)

    def test_commit_rejects_ambient_transaction_before_transport(self):
        _, blob, owner, _ = self.staging_blob()
        transport = FakeTransport()

        with transaction.atomic(), self.assertRaises(BlobTransactionError):
            commit_staging_blob(
                blob,
                BytesIO(PAYLOAD),
                owner=owner,
                generation=3,
                expected_revision=0,
                transport=transport,
            )

        self.assertEqual(transport.puts, [])

    def test_commit_rejects_non_schema_key_and_stale_owner(self):
        _, blob, owner, _ = self.staging_blob(storage_key="objects/not/schema-derived")
        transport = FakeTransport()

        with self.assertRaises(BlobFenceError):
            commit_staging_blob(
                blob,
                BytesIO(PAYLOAD),
                owner=owner,
                generation=3,
                expected_revision=0,
                transport=transport,
            )
        blob.storage_key = ObjectRef.object(blob.project_id, blob.id).key
        blob.save(update_fields=("storage_key",))
        with self.assertRaises(BlobFenceError):
            commit_staging_blob(
                blob,
                BytesIO(PAYLOAD),
                owner=uuid4(),
                generation=3,
                expected_revision=0,
                transport=transport,
            )

        self.assertEqual(transport.puts, [])

    def test_revocation_after_remote_put_denies_commit_and_keeps_cleanup_obligation(self):
        project, blob, owner, _ = self.staging_blob()

        def revoke_project():
            Project.objects.filter(pk=project.id).update(lifecycle=Project.Lifecycle.DELETING)

        transport = FakeTransport(after_put=revoke_project)
        with self.assertRaises(BlobFenceError):
            commit_staging_blob(
                blob,
                BytesIO(PAYLOAD),
                owner=owner,
                generation=3,
                expected_revision=0,
                transport=transport,
            )

        blob.refresh_from_db()
        self.assertEqual(blob.state, Blob.State.STAGING)
        self.assertEqual(blob.staging_owner, owner)
        self.assertEqual(len(transport.puts), 1)

    def test_transport_integrity_failure_never_commits(self):
        _, blob, owner, _ = self.staging_blob()
        transport = FakeTransport(put_error=R2IntegrityError("synthetic mismatch"))

        with self.assertRaises(R2IntegrityError):
            commit_staging_blob(
                blob,
                BytesIO(PAYLOAD),
                owner=owner,
                generation=3,
                expected_revision=0,
                transport=transport,
            )

        blob.refresh_from_db()
        self.assertEqual(blob.state, Blob.State.STAGING)
        self.assertEqual(blob.staging_owner, owner)
        self.assertTrue(BlobTransfer.objects.filter(blob=blob, state=BlobTransfer.State.ACTIVE).exists())

    def test_project_upload_download_rechecks_revocation_between_chunks(self):
        project, blob, owner, _ = self.staging_blob()
        commit_staging_blob(blob, BytesIO(PAYLOAD), owner=owner, generation=3,
                            expected_revision=0, transport=FakeTransport())
        upload = Upload.objects.create(
            project=project, blob=blob, filename=b"raw.csv", declared_length=len(PAYLOAD),
            received_length=len(PAYLOAD), actual_sha256=DIGEST, submission_key=b"raw",
            quota_state=Upload.QuotaState.RETAINED,
        )
        transport = FakeTransport()
        with open_governed_blob(project.id, binding="upload", binding_id=upload.id,
                                transport=transport) as chunks:
            self.assertEqual(next(chunks), PAYLOAD)
            Upload.objects.filter(pk=upload.id).update(retention_state=Upload.RetentionState.RELEASED)
            with self.assertRaises(BlobReadDenied):
                next(chunks)
        with self.assertRaises(BlobReadDenied):
            with open_governed_blob(project.id, binding="upload", binding_id=upload.id,
                                    transport=transport, chat_id=uuid4()):
                pass
        with self.assertRaises(BlobReadDenied):
            with open_governed_blob(project.id, binding="unknown", binding_id=blob.id,
                                    transport=transport):
                pass

    def test_prepared_snapshot_requires_exact_run_source_and_live_records(self):
        project, chat, run, dataset, snapshot, source = self.prepared_read_graph()
        transport = FakeTransport()
        with open_governed_blob(project.id, binding="prepared_snapshot", binding_id=snapshot.id,
                                chat_id=chat.id, run_id=run.id, transport=transport) as chunks:
            self.assertEqual(b"".join(chunks), PAYLOAD)
        with self.assertRaises(BlobReadDenied):
            with open_governed_blob(project.id, binding="prepared_snapshot", binding_id=snapshot.id,
                                    chat_id=chat.id, run_id=uuid4(), transport=transport):
                pass
        with open_governed_blob(project.id, binding="prepared_snapshot", binding_id=snapshot.id,
                                chat_id=chat.id, run_id=run.id, transport=transport) as chunks:
            snapshot.profile_record.lifecycle = "erased"
            snapshot.profile_record.canonical_bytes = None
            snapshot.profile_record.save(update_fields=("lifecycle", "canonical_bytes"))
            with self.assertRaises(BlobReadDenied):
                next(chunks)
        self.assertEqual(source.snapshot_id, snapshot.id)

    def test_prepared_snapshot_rejects_revoked_other_source_or_dependency(self):
        project, chat, run, _, snapshot, _ = self.prepared_read_graph()
        fixture = runtime_fixtures.RuntimeSchemaTests()
        other_dataset, other_snapshot = fixture.published_graph(project, suffix="other")
        other_blob = other_snapshot.prepared_blob
        other_blob.storage_key = ObjectRef.object(project.id, other_blob.id).key
        other_blob.save(update_fields=("storage_key",))
        Dataset.objects.filter(pk=other_dataset.id).update(
            status=Dataset.Status.READY, ready_snapshot=other_snapshot,
            current_attempt=other_snapshot.attempt,
            preparation_phase=Dataset.PreparationPhase.PUBLISHED,
        )
        RunSource.objects.create(project=project, chat=chat, run=run, dataset=other_dataset,
                                 snapshot=other_snapshot, ordinal=1)
        transport = FakeTransport()
        with open_governed_blob(project.id, binding="prepared_snapshot", binding_id=snapshot.id,
                                chat_id=chat.id, run_id=run.id, transport=transport) as chunks:
            Dataset.objects.filter(pk=other_dataset.id).update(lifecycle=Dataset.Lifecycle.DELETING)
            with self.assertRaises(BlobReadDenied):
                next(chunks)
        RunSource.objects.filter(run=run, dataset=other_dataset).delete()
        SourceDependency.objects.create(project=project, record=snapshot.profile_record,
                                        dataset=other_dataset, snapshot=other_snapshot)
        with self.assertRaises(BlobReadDenied):
            with open_governed_blob(project.id, binding="prepared_snapshot", binding_id=snapshot.id,
                                    chat_id=chat.id, run_id=run.id, transport=transport):
                pass

    def test_prepared_snapshot_denies_chat_owned_metadata_ancestor(self):
        project, chat, run, _, snapshot, _ = self.prepared_read_graph()
        ancestor = runtime_fixtures.RuntimeSchemaTests().record(project, chat=chat, kind="chat-ancestor")
        RecordDependency.objects.create(project=project, derived=snapshot.profile_record,
                                        input=ancestor)
        with self.assertRaises(BlobReadDenied):
            with open_governed_blob(project.id, binding="prepared_snapshot", binding_id=snapshot.id,
                                    chat_id=chat.id, run_id=run.id, transport=FakeTransport()):
                pass

    def test_abandoned_cleanup_requires_aged_acknowledged_unreferenced_generation(self):
        project, blob, owner, ref = self.staging_blob()
        transport = FakeTransport(after_put=lambda: Blob.objects.filter(pk=blob.pk).update(revision=1))
        with self.assertRaises(BlobFenceError):
            commit_staging_blob(blob, BytesIO(PAYLOAD), owner=owner, generation=3,
                                expected_revision=0, transport=transport)
        self.assertTrue(BlobTransfer.objects.filter(blob=blob, state=BlobTransfer.State.ACKNOWLEDGED).exists())
        with self.assertRaises(BlobCleanupBlocked):
            cleanup_abandoned_staging_blob(blob.id, transport=transport)
        Blob.objects.filter(pk=blob.pk).update(created_at=timezone.now() - timedelta(hours=25))
        BlobTransfer.objects.filter(blob=blob).update(updated_at=timezone.now() - timedelta(hours=25))
        cleanup_abandoned_staging_blob(blob.id, transport=transport)
        cleanup_abandoned_staging_blob(blob.id, transport=transport)
        blob.refresh_from_db()
        self.assertEqual(blob.state, Blob.State.ERASED)
        self.assertEqual(transport.deletes, [(ref, True)])
        self.assertEqual(CleanupIntent.objects.get(blob=blob).state, CleanupIntent.State.DONE)

    def test_unknown_writer_and_authoritative_upload_block_cleanup(self):
        project, blob, owner, _ = self.staging_blob()
        Blob.objects.filter(pk=blob.pk).update(created_at=timezone.now() - timedelta(hours=25))
        transfer = BlobTransfer.objects.create(project=project, blob=blob, owner=owner, generation=3)
        transport = FakeTransport()
        with self.assertRaises(BlobCleanupBlocked):
            cleanup_abandoned_staging_blob(blob.id, transport=transport)
        transfer.state = BlobTransfer.State.ACKNOWLEDGED
        transfer.save(update_fields=("state",))
        Upload.objects.create(project=project, blob=blob, filename=b"raw.csv",
                              declared_length=len(PAYLOAD), submission_key=b"raw")
        with self.assertRaises(BlobCleanupBlocked):
            cleanup_abandoned_staging_blob(blob.id, transport=transport)
        self.assertEqual(transport.deletes, [])

    def test_cleanup_retries_claim_after_remote_delete_and_rejects_legacy_intent(self):
        project, blob, owner, ref = self.staging_blob()
        Blob.objects.filter(pk=blob.pk).update(created_at=timezone.now() - timedelta(hours=25))
        transfer = BlobTransfer.objects.create(project=project, blob=blob, owner=owner,
                                               generation=3, state=BlobTransfer.State.ACKNOWLEDGED)
        BlobTransfer.objects.filter(pk=transfer.id).update(updated_at=timezone.now() - timedelta(hours=25))
        legacy = CleanupIntent.objects.create(project=project, blob=blob,
                                              deletion_transition_id=uuid4(), expected_revision=0)
        transport = FakeTransport()
        with self.assertRaises(BlobCleanupBlocked):
            cleanup_abandoned_staging_blob(blob.id, transport=transport)
        legacy.delete()

        def fail_once(ref, *, authorize):
            assert authorize() is True
            raise RuntimeError("crashed after remote delete")

        transport.assert_absent = fail_once
        with self.assertRaises(RuntimeError):
            cleanup_abandoned_staging_blob(blob.id, transport=transport)
        intent = CleanupIntent.objects.get(blob=blob)
        self.assertEqual(intent.state, CleanupIntent.State.CLAIMED)
        transfer.refresh_from_db()
        self.assertEqual(transfer.cleanup_intent_id, intent.id)
        transport.assert_absent = FakeTransport.assert_absent.__get__(transport)
        cleanup_abandoned_staging_blob(blob.id, transport=transport)
        self.assertEqual(CleanupIntent.objects.get(pk=intent.id).state, CleanupIntent.State.DONE)
        self.assertEqual(transport.deletes, [(ref, True), (ref, True)])

    def test_synthetic_cleanup_requires_positive_inactivity_and_zero_references(self):
        project, blob, intent, _ = self.cleanup_target()
        transport = FakeTransport()

        with self.assertRaises(BlobCleanupBlocked):
            cleanup_synthetic_revoked_blob(
                intent.id,
                transport=transport,
                transfer_is_inactive=lambda: False,
            )
        Upload.objects.create(
            project=project,
            blob=blob,
            filename=b"accepted.csv",
            declared_length=len(PAYLOAD),
            received_length=len(PAYLOAD),
            actual_sha256=DIGEST,
            submission_key=b"accepted-upload",
        )
        with self.assertRaises(BlobCleanupBlocked):
            cleanup_synthetic_revoked_blob(
                intent.id,
                transport=transport,
                transfer_is_inactive=lambda: True,
            )

        self.assertEqual(transport.deletes, [])

    def test_synthetic_cleanup_claims_durable_intent_before_delete(self):
        _, _, intent, ref = self.cleanup_target()
        transport = FakeTransport()

        cleanup_synthetic_revoked_blob(
            intent.id,
            transport=transport,
            transfer_is_inactive=lambda: True,
        )

        intent.refresh_from_db()
        self.assertEqual(intent.state, CleanupIntent.State.DONE)
        self.assertEqual(transport.deletes, [(ref, True)])
        self.assertEqual(transport.absence_checks, [ref])

    def test_smoke_command_requires_opt_in_and_retires_only_its_object(self):
        with self.assertRaises(CommandError):
            call_command("r2_smoke", test_bucket="querivue-private-test")

        transport = FakeTransport()
        output = StringIO()
        config = SimpleNamespace(bucket_name="querivue-private-test")
        with (
            patch.object(R2Config, "from_env", return_value=config),
            patch("storage.management.commands.r2_smoke.R2Transport", return_value=transport),
        ):
            call_command(
                "r2_smoke",
                allow_effects=True,
                test_bucket="querivue-private-test",
                stdout=output,
            )

        project = Project.objects.get(name=b"synthetic-r2-smoke")
        intent = CleanupIntent.objects.get(project=project)
        self.assertEqual(project.lifecycle, Project.Lifecycle.DELETED)
        self.assertEqual(intent.state, CleanupIntent.State.DONE)
        self.assertEqual(len(transport.puts), 1)
        self.assertEqual(len(transport.deletes), 1)
        self.assertEqual(len(transport.absence_checks), 1)
        self.assertEqual(transport.puts[0][0], transport.deletes[0][0])
        self.assertIn(str(transport.puts[0][0].storage_uuid), output.getvalue())
