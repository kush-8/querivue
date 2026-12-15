from datetime import timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TransactionTestCase
from django.utils import timezone

from storage.blob_service import _no_blob_references
from storage.management.commands.r2_cleanup import _candidates
from storage.models import Blob, BlobTransfer, CleanupIntent, Project, Upload
from storage.r2 import ObjectRef
from storage.tests.test_artifact_download import published_binding_fixture


class FakeTransport:
    def __init__(self):
        self.deleted = []
        self.absent = []

    def delete(self, ref, *, authorize, missing_ok_for_revoked_cleanup=False):
        assert not connection.in_atomic_block
        assert authorize()
        self.deleted.append(ref)

    def assert_absent(self, ref, *, authorize):
        assert not connection.in_atomic_block
        assert authorize()
        self.absent.append(ref)


class R2CleanupCommandTests(TransactionTestCase):
    def setUp(self):
        self.project = Project.objects.create(name=b"cleanup-command")
        self.transport = FakeTransport()

    def blob(self, *, age_hours=25, transfer_state=BlobTransfer.State.ACKNOWLEDGED,
             blob_state=Blob.State.STAGING, upload=False):
        blob_id, owner = uuid4(), uuid4()
        ref = ObjectRef.object(self.project.id, blob_id)
        blob = Blob.objects.create(
            id=blob_id, project=self.project, storage_key=ref.key, byte_size=1,
            sha256=b"x" * 32, media_type="application/octet-stream",
            state=blob_state,
            staging_owner=owner if blob_state == Blob.State.STAGING else None,
            staging_generation=1 if blob_state == Blob.State.STAGING else None,
        )
        transfer = BlobTransfer.objects.create(
            project=self.project, blob=blob, owner=owner, generation=1,
            state=transfer_state,
        )
        timestamp = timezone.now() - timedelta(hours=age_hours)
        Blob.objects.filter(pk=blob.id).update(created_at=timestamp)
        BlobTransfer.objects.filter(pk=transfer.id).update(updated_at=timestamp)
        if upload:
            Upload.objects.create(project=self.project, blob=blob, filename=b"raw.csv",
                                  declared_length=1, submission_key=blob_id.bytes)
        return blob, transfer, ref

    def run_sweep(self, *args):
        output = StringIO()
        with patch("storage.management.commands.r2_cleanup.R2Config.from_env"), patch(
            "storage.management.commands.r2_cleanup.R2Transport", return_value=self.transport
        ):
            call_command("r2_cleanup", "--allow-effects", *args, stdout=output)
        return output.getvalue()

    def test_requires_explicit_effects_and_rejects_unbounded_options(self):
        with self.assertRaises(CommandError):
            call_command("r2_cleanup", stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command("r2_cleanup", "--allow-effects", "--limit=1", stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command("r2_cleanup", "--allow-effects", "--interval-seconds=0", stdout=StringIO())

    def test_only_old_acknowledged_unreferenced_staging_is_deleted(self):
        eligible, _, ref = self.blob()
        recent, _, _ = self.blob(age_hours=23)
        recent_ack, recent_transfer, _ = self.blob()
        BlobTransfer.objects.filter(pk=recent_transfer.id).update(updated_at=timezone.now())
        active, _, _ = self.blob(transfer_state=BlobTransfer.State.ACTIVE)
        wrong_generation, wrong_transfer, _ = self.blob()
        BlobTransfer.objects.filter(pk=wrong_transfer.id).update(generation=2)
        accepted, _, _ = self.blob(blob_state=Blob.State.COMMITTED, upload=True)
        referenced, _, _ = self.blob(upload=True)
        output = self.run_sweep()
        self.assertIn("completed=1 blocked=0 failed=0", output)
        self.assertEqual(self.transport.deleted, [ref])
        self.assertEqual(self.transport.absent, [ref])
        eligible.refresh_from_db()
        self.assertEqual(eligible.state, Blob.State.ERASED)
        self.assertEqual(CleanupIntent.objects.get(blob=eligible).state, CleanupIntent.State.DONE)
        for blob in (recent, recent_ack, active, wrong_generation, accepted, referenced):
            self.assertFalse(CleanupIntent.objects.filter(blob=blob).exists())

    def test_claimed_retry_and_fresh_generation_each_get_capacity(self):
        retry, transfer, retry_ref = self.blob()
        fresh, _, fresh_ref = self.blob()
        intent = CleanupIntent.objects.create(
            project=self.project, blob=retry, deletion_transition_id=uuid4(),
            expected_revision=1, state=CleanupIntent.State.CLAIMED,
        )
        Blob.objects.filter(pk=retry.id).update(state=Blob.State.ERASED, revision=1,
                                                  staging_owner=None, staging_generation=None)
        BlobTransfer.objects.filter(pk=transfer.id).update(cleanup_intent=intent)
        self.assertEqual(set(_candidates(timezone.now(), 2)), {retry.id, fresh.id})
        self.run_sweep("--limit=2")
        self.assertEqual(set(self.transport.deleted), {retry_ref, fresh_ref})
        self.assertEqual(CleanupIntent.objects.filter(state=CleanupIntent.State.DONE).count(), 2)

    def test_artifact_binding_blocks_candidate_and_authoritative_cleanup(self):
        project, _, _, binding = published_binding_fixture()
        blob = binding.blob
        owner = uuid4()
        old = timezone.now() - timedelta(hours=25)
        Blob.objects.filter(pk=blob.id).update(
            state=Blob.State.STAGING, staging_owner=owner, staging_generation=1,
            created_at=old,
        )
        transfer = BlobTransfer.objects.create(
            project=project, blob=blob, owner=owner, generation=1,
            state=BlobTransfer.State.ACKNOWLEDGED,
        )
        BlobTransfer.objects.filter(pk=transfer.id).update(updated_at=old)
        self.assertNotIn(blob.id, _candidates(timezone.now(), 20))
        self.assertFalse(_no_blob_references(blob.id))
        self.run_sweep()
        self.assertEqual(self.transport.deleted, [])

    def test_failed_absence_check_leaves_claim_for_next_sweep(self):
        blob, _, ref = self.blob()
        with patch.object(self.transport, "assert_absent", side_effect=RuntimeError("uncertain")):
            with self.assertRaises(CommandError):
                self.run_sweep()
        self.assertEqual(CleanupIntent.objects.get(blob=blob).state, CleanupIntent.State.CLAIMED)
        self.run_sweep()
        self.assertEqual(self.transport.deleted, [ref, ref])
        self.assertEqual(CleanupIntent.objects.get(blob=blob).state, CleanupIntent.State.DONE)

    def test_watch_interval_and_interrupt_are_explicit(self):
        self.blob()
        with patch("storage.management.commands.r2_cleanup.time.sleep", side_effect=KeyboardInterrupt) as sleep:
            output = self.run_sweep("--watch", "--interval-seconds=60")
        sleep.assert_called_once_with(60)
        self.assertIn("R2 cleanup stopped", output)
