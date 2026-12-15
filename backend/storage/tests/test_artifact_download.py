"""Local Postgres and fake R2 acceptance for published HTTP artifacts."""

import hashlib
import tempfile
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from asgiref.sync import async_to_sync, sync_to_async
from django.test import AsyncRequestFactory, Client, TransactionTestCase, override_settings
from django.utils import timezone

from storage.models import (ArtifactBinding, Blob, BlobRunProvenance, BlobTransfer, ChatVisibility, ContentRecord,
                            FinalCandidate, LogicalInvocation, Publication, Run)
from storage.r2 import ObjectRef
from storage.tests import test_runtime_schema as runtime_fixtures
from storage.views import artifact_content


BODY = b"verified published artifact"


class FakeTransport:
    def __init__(self):
        self.reads = 0

    @contextmanager
    def open_verified(self, ref, *, expected_length, expected_sha256, eligible):
        assert eligible()
        assert expected_length == len(BODY)
        assert bytes(expected_sha256) == hashlib.sha256(BODY).digest()
        self.reads += 1
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verified"
            path.write_bytes(BODY)
            yield path


def published_binding_fixture(*, body=BODY):
    """Create an exact visible publication and blob; returns project, chat, run, binding."""
    project, chat, _, _, run = runtime_fixtures.RuntimeSchemaTests().graph()
    Run.objects.filter(pk=run.pk).update(status=Run.Status.COMPLETED)
    run.refresh_from_db()
    record = ContentRecord.objects.create(project=project, chat=chat, run=run,
        kind="answer", schema_version=1, canonical_bytes=b"published",
        digest=hashlib.sha256(b"published").digest())
    request = ContentRecord.objects.create(project=project, chat=chat, run=run,
        kind="request", schema_version=1, canonical_bytes=b"request",
        digest=hashlib.sha256(b"request").digest())
    invocation = LogicalInvocation.objects.create(project=project, chat=chat, run=run,
        role="answer", invocation_key=b"artifact-fixture", canonical_request=request,
        request_digest=bytes(request.digest))
    candidate = FinalCandidate.objects.create(project=project, chat=chat, run=run,
        kind="direct", canonical_record=record, originating_invocation=invocation,
        content_hash=bytes(record.digest), source_input_hash=bytes(request.digest),
        rendering_policy=b"default", valid_until=timezone.now() + timedelta(hours=1))
    publication = Publication.objects.create(project=project, chat=chat, run=run,
        terminal_kind="direct", canonical_result_record=record, candidate=candidate,
        published_at=timezone.now())
    ChatVisibility.objects.create(project=project, chat=chat, sequence=1,
        event_kind=ChatVisibility.EventKind.PUBLICATION, record=record,
        transition_id=publication.id)
    blob = Blob.objects.create(project=project, storage_key="placeholder",
        byte_size=len(body), sha256=hashlib.sha256(body).digest(),
        media_type="application/octet-stream", state=Blob.State.COMMITTED)
    blob.storage_key = ObjectRef.object(project.id, blob.id).key
    blob.save(update_fields=("storage_key",))
    writer = uuid4()
    BlobTransfer.objects.create(project=project, blob=blob, owner=writer,
        generation=1, state=BlobTransfer.State.ACKNOWLEDGED)
    BlobRunProvenance.objects.create(project=project, chat=chat, run=run,
        blob=blob, staging_owner=writer, staging_generation=1,
        staging_revision=0, run_lease_generation=1)
    binding = ArtifactBinding.objects.create(project=project, chat=chat, run=run,
        publication=publication, canonical_record=record, blob=blob,
        role="result", ordinal=0)
    return project, chat, run, binding


@override_settings(QUERIVUE_DOWNLOAD_ORIGIN="http://127.0.0.1:8000",
                   ALLOWED_HOSTS=["127.0.0.1", "evil.test"])
class ArtifactDownloadTests(TransactionTestCase):
    def setUp(self):
        self.project, self.chat, self.run, self.binding = published_binding_fixture()
        self.transport = FakeTransport()
        self.patch = patch("storage.views.R2Transport", return_value=self.transport)
        self.config_patch = patch("storage.views.R2Config.from_env", return_value=object())
        self.patch.start()
        self.config_patch.start()
        self.addCleanup(self.patch.stop)
        self.addCleanup(self.config_patch.stop)
        self.client = Client(HTTP_HOST="127.0.0.1:8000", REMOTE_ADDR="127.0.0.1",
            HTTP_X_QUERIVUE_CLIENT="web", HTTP_X_QUERIVUE_CHAT=str(self.chat.id))

    def url(self):
        return f"/api/v1/projects/{self.project.id}/artifacts/{self.binding.id}/content/"

    def test_visible_download_and_close(self):
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), BODY)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        response.close()
        self.assertEqual(self.transport.reads, 1)

    def test_scope_unknown_and_raw_blob_denied_without_r2(self):
        from uuid import uuid4
        self.assertEqual(self.client.get(self.url(), HTTP_X_QUERIVUE_CHAT=str(uuid4())).status_code, 404)
        raw = f"/api/v1/projects/{self.project.id}/artifacts/{self.binding.blob_id}/content/"
        self.assertEqual(self.client.get(raw).status_code, 404)
        self.assertEqual(self.transport.reads, 0)

    def test_revoked_publication_is_gone_before_r2(self):
        Publication.objects.filter(pk=self.binding.publication_id).update(revoked=True)
        self.assertEqual(self.client.get(self.url()).status_code, 410)
        self.assertEqual(self.transport.reads, 0)

    def test_missing_producer_proof_is_gone_before_r2(self):
        BlobRunProvenance.objects.filter(blob_id=self.binding.blob_id).delete()
        self.assertEqual(self.client.get(self.url()).status_code, 410)
        self.assertEqual(self.transport.reads, 0)

    def test_other_run_proof_with_shared_writer_is_gone_before_r2(self):
        other = runtime_fixtures.RuntimeSchemaTests().graph(
            project=self.project, chat=self.chat, suffix="other")[4]
        BlobRunProvenance.objects.filter(blob_id=self.binding.blob_id).update(run=other)
        self.assertEqual(self.client.get(self.url()).status_code, 410)
        self.assertEqual(self.transport.reads, 0)

    def test_midstream_proof_removal_stops_chunks(self):
        response = self.client.get(self.url())
        BlobRunProvenance.objects.filter(blob_id=self.binding.blob_id).delete()
        self.assertEqual(b"".join(response.streaming_content), b"")
        response.close()

    def test_midstream_revocation_stops_chunks(self):
        response = self.client.get(self.url())
        Run.objects.filter(pk=self.run.pk).update(generated_content_revoked=True)
        self.assertEqual(b"".join(response.streaming_content), b"")
        response.close()

    def test_close_unconsumed_response_releases_scratch(self):
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200)
        response.close()
        self.assertEqual(self.transport.reads, 1)

    def test_asgi_stream_does_not_buffer(self):
        async def exercise():
            request = AsyncRequestFactory().get(self.url())
            request.META.update({"HTTP_HOST": "127.0.0.1:8000",
                "HTTP_X_QUERIVUE_CLIENT": "web", "HTTP_X_QUERIVUE_CHAT": str(self.chat.id)})
            response = await sync_to_async(artifact_content, thread_sensitive=True)(
                request, self.project.id, self.binding.id)
            self.assertEqual(response.status_code, 200)
            self.assertFalse(hasattr(response, "content"))
            chunks = []
            async for chunk in response.streaming_content:
                chunks.append(chunk)
            response.close()
            self.assertEqual(b"".join(chunks), BODY)
        async_to_sync(exercise)()

    def test_local_http_guard(self):
        for headers in ({"REMOTE_ADDR": "8.8.8.8"}, {"HTTP_HOST": "evil.test"},
                {"HTTP_ORIGIN": "null"}, {"HTTP_ORIGIN": "http://evil.test"},
                {"HTTP_X_FORWARDED_FOR": "127.0.0.1"}, {"HTTP_X_QUERIVUE_CLIENT": ""}):
            self.assertEqual(self.client.get(self.url(), **headers).status_code, 403)
        self.assertEqual(self.client.head(self.url()).status_code, 405)
        self.assertEqual(self.transport.reads, 0)
