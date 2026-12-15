from __future__ import annotations

import hashlib
from io import BytesIO
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from storage.blob_service import cleanup_synthetic_revoked_blob, commit_staging_blob
from storage.models import Blob, CleanupIntent, Project
from storage.r2 import ObjectRef, R2Config, R2Transport


_PAYLOAD_PREFIX = b"querivue private r2 smoke v1\n"


class Command(BaseCommand):
    help = "Run an opt-in write/read/cleanup smoke against a designated private R2 test bucket."

    def add_arguments(self, parser):
        parser.add_argument(
            "--allow-effects",
            action="store_true",
            help="Explicitly allow the bounded remote write/read/delete effects.",
        )
        parser.add_argument(
            "--test-bucket",
            required=True,
            help="Exact configured private test-bucket name; never a public URL.",
        )

    def handle(self, *args, **options):
        if not options["allow_effects"]:
            raise CommandError("R2 smoke requires --allow-effects")

        blob_id = uuid4()
        owner = uuid4()
        payload = _PAYLOAD_PREFIX + uuid4().bytes
        try:
            config = R2Config.from_env()
            if config.bucket_name != options["test_bucket"]:
                raise CommandError("configured R2 bucket does not match --test-bucket")
            transport = R2Transport(config)

            project = Project.objects.create(name=b"synthetic-r2-smoke")
            ref = ObjectRef.object(project_uuid=project.id, storage_uuid=blob_id)
            blob = Blob.objects.create(
                id=blob_id,
                project=project,
                storage_key=ref.key,
                byte_size=len(payload),
                sha256=hashlib.sha256(payload).digest(),
                media_type="application/octet-stream",
                staging_owner=owner,
                staging_generation=1,
            )
            committed = commit_staging_blob(
                blob,
                BytesIO(payload),
                owner=owner,
                generation=1,
                expected_revision=0,
                transport=transport,
            )
            intent = self._revoke_synthetic_blob(project.id, committed.id, committed.revision)
            cleanup_synthetic_revoked_blob(
                intent.id,
                transport=transport,
                transfer_is_inactive=lambda: True,
            )
            self._finish_synthetic_project(project.id)
        except Exception as error:
            raise CommandError(
                f"R2 smoke failed ({type(error).__name__}); synthetic object id: {blob_id}"
            ) from None

        self.stdout.write(self.style.SUCCESS(f"R2 smoke verified and retired object {blob_id}"))

    @staticmethod
    def _revoke_synthetic_blob(project_id, blob_id, expected_revision):
        with transaction.atomic():
            project = Project.objects.select_for_update().get(pk=project_id)
            blob = Blob.objects.select_for_update().get(pk=blob_id, project_id=project_id)
            if (
                project.lifecycle != Project.Lifecycle.LIVE
                or blob.state != Blob.State.COMMITTED
                or blob.revision != expected_revision
                or blob.uploads.exists()
                or blob.dataset_snapshots.exists()
            ):
                raise CommandError("synthetic object ownership changed; refusing cleanup")
            project.lifecycle = Project.Lifecycle.DELETING
            project.revision += 1
            project.save(update_fields=("lifecycle", "revision", "updated_at"))
            blob.state = Blob.State.ERASED
            blob.revision += 1
            blob.save(update_fields=("state", "revision", "updated_at"))
            return CleanupIntent.objects.create(
                project=project,
                deletion_transition_id=uuid4(),
                blob=blob,
                expected_revision=blob.revision,
            )

    @staticmethod
    def _finish_synthetic_project(project_id):
        with transaction.atomic():
            project = Project.objects.select_for_update().get(pk=project_id)
            if project.lifecycle != Project.Lifecycle.DELETING:
                raise CommandError("synthetic project lifecycle changed")
            project.lifecycle = Project.Lifecycle.DELETED
            project.revision += 1
            project.save(update_fields=("lifecycle", "revision", "updated_at"))
