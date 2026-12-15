"""Bounded, opt-in retirement of acknowledged abandoned R2 staging uploads."""

from __future__ import annotations

import time
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from storage.blob_service import BlobCleanupBlocked, cleanup_abandoned_staging_blob
from storage.models import ArtifactBinding, Blob, BlobTransfer, CleanupIntent, DatasetSnapshot, Project, Upload
from storage.r2 import R2Config, R2Transport


def _candidates(now, limit):
    """Reserve capacity for both durable retries and newly eligible generations."""
    cutoff = now - timedelta(hours=24)
    references = Exists(Upload.objects.filter(blob_id=OuterRef("pk"))) | Exists(
        DatasetSnapshot.objects.filter(prepared_blob_id=OuterRef("pk"))
    ) | Exists(ArtifactBinding.objects.filter(blob_id=OuterRef("pk")))
    active = Exists(BlobTransfer.objects.filter(blob_id=OuterRef("pk"), state=BlobTransfer.State.ACTIVE))
    claimed = BlobTransfer.objects.filter(
        blob_id=OuterRef("pk"), project_id=OuterRef("project_id"),
        state=BlobTransfer.State.ACKNOWLEDGED,
        cleanup_intent__state__in=(CleanupIntent.State.WAITING, CleanupIntent.State.CLAIMED),
    )
    acknowledged = BlobTransfer.objects.filter(
        blob_id=OuterRef("pk"), project_id=OuterRef("project_id"),
        owner=OuterRef("staging_owner"), generation=OuterRef("staging_generation"),
        state=BlobTransfer.State.ACKNOWLEDGED, updated_at__lte=cutoff,
        cleanup_intent__isnull=True,
    )
    base = Blob.objects.filter(~references, ~active)
    retries = base.filter(state=Blob.State.ERASED).filter(Exists(claimed)).order_by("updated_at", "pk")
    fresh = (base.filter(state=Blob.State.STAGING, created_at__lte=cutoff,
                         project__lifecycle="live")
             .filter(Exists(acknowledged), ~Exists(CleanupIntent.objects.filter(blob_id=OuterRef("pk"))))
             .order_by("created_at", "pk"))
    retry_slots = limit // 2
    retry_ids = list(retries.values_list("pk", flat=True)[:retry_slots])
    fresh_ids = list(fresh.values_list("pk", flat=True)[:limit - len(retry_ids)])
    if len(fresh_ids) < limit - len(retry_ids):
        retry_ids = list(retries.values_list("pk", flat=True)[:limit - len(fresh_ids)])
    return retry_ids + fresh_ids


def _postpone_failed_retry(blob_id):
    """Move a still-claimed failure behind other retries without changing its fence."""
    project_id = Blob.objects.filter(pk=blob_id).values_list("project_id", flat=True).first()
    if project_id is None:
        return
    with transaction.atomic():
        Project.objects.select_for_update().get(pk=project_id)
        blob = Blob.objects.select_for_update().get(pk=blob_id, project_id=project_id)
        if (blob.state == Blob.State.ERASED and CleanupIntent.objects.filter(
                blob=blob, state=CleanupIntent.State.CLAIMED,
                abandoned_transfer__state=BlobTransfer.State.ACKNOWLEDGED,
        ).exists()):
            Blob.objects.filter(pk=blob_id).update(updated_at=timezone.now())


class Command(BaseCommand):
    help = "Retire a bounded batch of acknowledged, unreferenced R2 staging blobs."

    def add_arguments(self, parser):
        parser.add_argument("--allow-effects", action="store_true",
                            help="Explicitly permit R2 deletion and absence checks.")
        parser.add_argument("--limit", type=int, default=20,
                            help="Maximum blobs attempted per sweep (2-100; default 20).")
        parser.add_argument("--watch", action="store_true",
                            help="Repeat sweeps in this process until interrupted.")
        parser.add_argument("--interval-seconds", type=int, default=3600,
                            help="Seconds between watch sweeps (60-86400; default 3600).")

    def handle(self, *args, **options):
        if not options["allow_effects"]:
            raise CommandError("R2 cleanup requires --allow-effects")
        limit = options["limit"]
        interval = options["interval_seconds"]
        if not 2 <= limit <= 100 or not 60 <= interval <= 86400:
            raise CommandError("--limit must be 2-100 and --interval-seconds must be 60-86400")
        try:
            while True:
                failed = self._sweep(limit)
                if not options["watch"]:
                    if failed:
                        raise CommandError(f"R2 cleanup left {failed} failed attempt(s) for the next sweep")
                    break
                time.sleep(interval)
        except KeyboardInterrupt:
            self.stdout.write("R2 cleanup stopped")

    def _sweep(self, limit):
        now = timezone.now()
        ids = _candidates(now, limit)
        if not ids:
            self.stdout.write("R2 cleanup: no eligible blobs")
            return 0
        try:
            transport = R2Transport(R2Config.from_env())
        except Exception as error:
            raise CommandError(f"R2 cleanup configuration failed ({type(error).__name__})") from error
        completed = blocked = failed = 0
        for blob_id in ids:
            try:
                cleanup_abandoned_staging_blob(blob_id, transport=transport, now=now)
            except BlobCleanupBlocked:
                blocked += 1  # Authority changed after candidate discovery.
            except Exception as error:
                failed += 1
                self.stderr.write(f"R2 cleanup failed for {blob_id} ({type(error).__name__})")
                _postpone_failed_retry(blob_id)
            else:
                completed += 1
        self.stdout.write(f"R2 cleanup: completed={completed} blocked={blocked} failed={failed}")
        return failed
