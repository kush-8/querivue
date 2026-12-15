"""Transactional registration fixture for a future trusted finalizer."""

import hashlib
import uuid
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from django.db import transaction
from django.test import Client, TransactionTestCase, override_settings
from django.utils import timezone

from storage.models import (ArtifactBinding, Blob, BlobRunProvenance, BlobTransfer, ChatVisibility,
                            ContentRecord, FinalCandidate, LogicalInvocation,
                            Publication, Run, RunBudgetSnapshot, DeliveryRecord)
from storage.publication_service import (ArtifactSpec, PublicationRegistrationError,
                                         ValidatedResultManifest, finalize_publication,
                                         register_publication_artifacts)
from storage.r2 import ObjectRef
from storage.blob_service import (BlobFenceError, authorize_run_output_blob,
                                  commit_staging_blob)
from storage.tests.test_artifact_download import BODY, FakeTransport
from storage.tests import test_runtime_schema as runtime_fixtures


@override_settings(QUERIVUE_DOWNLOAD_ORIGIN="http://127.0.0.1:8000",
                   ALLOWED_HOSTS=["127.0.0.1"])
class PublicationRegistrationTests(TransactionTestCase):
    def setUp(self):
        self.project, self.chat, _, _, self.run = runtime_fixtures.RuntimeSchemaTests().graph()
        self.owner = uuid.uuid4()
        Run.objects.filter(pk=self.run.pk).update(status=Run.Status.FINALIZING,
            owner=self.owner, lease_generation=1,
            lease_expires_at=timezone.now() + timedelta(minutes=4))
        self.run.refresh_from_db()
        self.result = ContentRecord.objects.create(project=self.project, chat=self.chat,
            run=self.run, kind="answer", schema_version=1, canonical_bytes=b"published",
            digest=hashlib.sha256(b"published").digest())
        candidate_record = ContentRecord.objects.create(project=self.project, chat=self.chat,
            run=self.run, kind="candidate", schema_version=1, canonical_bytes=b"candidate",
            digest=hashlib.sha256(b"candidate").digest())
        request = ContentRecord.objects.create(project=self.project, chat=self.chat,
            run=self.run, kind="request", schema_version=1, canonical_bytes=b"request",
            digest=hashlib.sha256(b"request").digest())
        invocation = LogicalInvocation.objects.create(project=self.project, chat=self.chat,
            run=self.run, role="answer", invocation_key=b"publication-test",
            canonical_request=request, request_digest=bytes(request.digest))
        candidate = FinalCandidate.objects.create(project=self.project, chat=self.chat,
            run=self.run, kind="direct", canonical_record=candidate_record,
            originating_invocation=invocation, content_hash=bytes(candidate_record.digest),
            source_input_hash=bytes(request.digest), rendering_policy=b"default",
            valid_until=timezone.now() + timedelta(hours=1))
        Run.objects.filter(pk=self.run.pk).update(final_candidate=candidate)
        self.publication = Publication.objects.create(project=self.project, chat=self.chat,
            run=self.run, terminal_kind="direct", canonical_result_record=self.result,
            candidate=candidate, published_at=timezone.now())
        self.blob = Blob.objects.create(project=self.project, storage_key="placeholder",
            byte_size=len(BODY), sha256=hashlib.sha256(BODY).digest(),
            media_type="application/octet-stream", state=Blob.State.COMMITTED,
            revision=1)
        self.blob.storage_key = ObjectRef.object(self.project.id, self.blob.id).key
        self.blob.save(update_fields=("storage_key",))
        BlobTransfer.objects.create(project=self.project, blob=self.blob,
            owner=self.owner, generation=1, state=BlobTransfer.State.ACKNOWLEDGED)
        BlobRunProvenance.objects.create(project=self.project, chat=self.chat,
            run=self.run, blob=self.blob, staging_owner=self.owner,
            staging_generation=1, staging_revision=0, run_lease_generation=1)
        self.spec = ArtifactSpec(self.blob.id, "result", 0, len(BODY),
            hashlib.sha256(BODY).digest(), self.blob.revision)

    def register(self, specs):
        return register_publication_artifacts(project_id=self.project.id,
            chat_id=self.chat.id, run_id=self.run.id, publication_id=self.publication.id,
            owner=self.owner, lease_generation=1, run_revision=self.run.revision,
            artifacts=specs)

    def test_atomic_publish_and_download(self):
        transport = FakeTransport()
        with transaction.atomic():
            binding, = self.register((self.spec,))
            ChatVisibility.objects.create(project=self.project, chat=self.chat, sequence=1,
                event_kind=ChatVisibility.EventKind.PUBLICATION, record=self.result,
                transition_id=self.publication.id)
            Run.objects.filter(pk=self.run.pk).update(status=Run.Status.COMPLETED)
        with patch("storage.views.R2Transport", return_value=transport), patch(
                "storage.views.R2Config.from_env", return_value=object()):
            client = Client(HTTP_HOST="127.0.0.1:8000", REMOTE_ADDR="127.0.0.1",
                HTTP_X_QUERIVUE_CLIENT="web", HTTP_X_QUERIVUE_CHAT=str(self.chat.id))
            response = client.get(f"/api/v1/projects/{self.project.id}/artifacts/{binding.id}/content/")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(b"".join(response.streaming_content), BODY)
            response.close()
        self.assertEqual(transport.reads, 1)

    def test_rollback_bad_second_binding(self):
        bad = ArtifactSpec(uuid.uuid4(), "extra", 0, 1, b"x" * 32, 0)
        with transaction.atomic():
            with self.assertRaises(PublicationRegistrationError):
                self.register((self.spec, bad))
        self.assertFalse(ArtifactBinding.objects.exists())

    def test_exact_replay_and_late_rejection(self):
        with transaction.atomic():
            first, = self.register((self.spec,))
            ChatVisibility.objects.create(project=self.project, chat=self.chat, sequence=1,
                event_kind=ChatVisibility.EventKind.PUBLICATION, record=self.result,
                transition_id=self.publication.id)
            Run.objects.filter(pk=self.run.pk).update(status=Run.Status.COMPLETED,
                owner=None, lease_expires_at=None)
        with transaction.atomic():
            second, = self.register((self.spec,))
        self.assertEqual(first.id, second.id)
        with self.assertRaises(PublicationRegistrationError):
            with transaction.atomic():
                self.register((ArtifactSpec(self.blob.id, "other", 0, len(BODY),
                    self.spec.sha256, self.blob.revision),))

    def test_requires_live_fence_and_transaction(self):
        with self.assertRaises(PublicationRegistrationError):
            self.register((self.spec,))
        Run.objects.filter(pk=self.run.pk).update(lease_generation=2)
        with self.assertRaises(PublicationRegistrationError):
            with transaction.atomic():
                self.register((self.spec,))

    def test_registration_rejects_missing_run_proof_even_with_same_writer(self):
        BlobRunProvenance.objects.filter(blob=self.blob).delete()
        with self.assertRaises(PublicationRegistrationError):
            with transaction.atomic():
                self.register((self.spec,))
        self.assertFalse(ArtifactBinding.objects.exists())

    def test_finalizer_commits_visibility_delivery_and_exact_replay(self):
        candidate_id = self.publication.candidate_id
        self.publication.delete()
        snapshot = RunBudgetSnapshot.objects.create(project=self.project, chat=self.chat,
            run=self.run, revision=0, canonical_record=self.result)
        manifest = ValidatedResultManifest(self.project.id, self.chat.id, self.run.id,
            candidate_id, self.result.id, bytes(self.result.digest),
            (self.spec,))
        def finish(payload):
            return finalize_publication(manifest=payload, owner=self.owner,
                lease_generation=1, run_revision=self.run.revision,
                budget_snapshot_id=snapshot.id, settlement_ids=(),
                delivery_consumer="web")
        first = finish(manifest)
        self.assertEqual(first.publication.candidate_id, candidate_id)
        self.assertEqual(first.visibility.sequence, 1)
        self.assertEqual(DeliveryRecord.objects.count(), 1)
        second = finish(manifest)
        self.assertEqual(first.bindings[0].id, second.bindings[0].id)
        self.assertEqual(first.delivery.id, second.delivery.id)
        with self.assertRaises(PublicationRegistrationError):
            finish(ValidatedResultManifest(self.project.id, self.chat.id, self.run.id,
                candidate_id, self.result.id, bytes(self.result.digest),
                (ArtifactSpec(self.blob.id, "other", 0, len(BODY),
                    self.spec.sha256, self.blob.revision),)))
        self.assertEqual(ChatVisibility.objects.count(), 1)

    def test_real_staging_to_finalizer_to_http_and_stale_fence(self):
        class WriteTransport:
            def __init__(self):
                self.puts = 0

            def put(self, ref, source, *, expected_length, expected_sha256,
                    authorize, require_single_ack=False):
                if not authorize():
                    raise BlobFenceError("stale Run before PUT")
                assert source.read() == BODY
                assert expected_length == len(BODY)
                assert bytes(expected_sha256) == hashlib.sha256(BODY).digest()
                self.puts += 1

        def stage():
            blob_id = uuid.uuid4()
            blob = Blob.objects.create(id=blob_id, project=self.project,
                storage_key=ObjectRef.object(self.project.id, blob_id).key,
                byte_size=len(BODY), sha256=hashlib.sha256(BODY).digest(),
                media_type="application/octet-stream", state=Blob.State.STAGING,
                staging_owner=self.owner, staging_generation=7)
            authorize_run_output_blob(project_id=self.project.id, chat_id=self.chat.id,
                run_id=self.run.id, blob_id=blob.id, owner=self.owner,
                lease_generation=1, run_revision=self.run.revision,
                staging_generation=7, staging_revision=0)
            return blob

        stale = stage()
        Run.objects.filter(pk=self.run.pk).update(lease_generation=2)
        stale_transport = WriteTransport()
        with self.assertRaises(BlobFenceError):
            commit_staging_blob(stale, BytesIO(BODY), owner=self.owner,
                generation=7, expected_revision=0, transport=stale_transport)
        self.assertEqual(stale_transport.puts, 0)
        Run.objects.filter(pk=self.run.pk).update(lease_generation=1)
        good = stage()
        writer = WriteTransport()
        committed = commit_staging_blob(good, BytesIO(BODY), owner=self.owner,
            generation=7, expected_revision=0, transport=writer)
        self.assertEqual(writer.puts, 1)
        candidate_id = self.publication.candidate_id
        self.publication.delete()
        snapshot = RunBudgetSnapshot.objects.create(project=self.project, chat=self.chat,
            run=self.run, revision=0, canonical_record=self.result)
        manifest = ValidatedResultManifest(self.project.id, self.chat.id, self.run.id,
            candidate_id, self.result.id, bytes(self.result.digest),
            (ArtifactSpec(committed.id, "result", 0, len(BODY),
                          hashlib.sha256(BODY).digest(), committed.revision),))
        finalized = finalize_publication(manifest=manifest, owner=self.owner,
            lease_generation=1, run_revision=self.run.revision,
            budget_snapshot_id=snapshot.id, settlement_ids=(), delivery_consumer="web")
        with patch("storage.views.R2Transport", return_value=FakeTransport()), patch(
                "storage.views.R2Config.from_env", return_value=object()):
            client = Client(HTTP_HOST="127.0.0.1:8000", REMOTE_ADDR="127.0.0.1",
                HTTP_X_QUERIVUE_CLIENT="web", HTTP_X_QUERIVUE_CHAT=str(self.chat.id))
            response = client.get(f"/api/v1/projects/{self.project.id}/artifacts/{finalized.bindings[0].id}/content/")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(b"".join(response.streaming_content), BODY)
            response.close()
