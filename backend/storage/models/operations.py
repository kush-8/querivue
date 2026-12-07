from django.db import models
from django.db.models import Q

from .base import UUIDModel
from .content import ContentRecord
from .projects import Blob, Chat, Project
from .runtime import Run, SAFE_COUNT_MAX


class DeliveryRecord(UUIDModel):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="delivery_records")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="delivery_records")
    run = models.ForeignKey(
        Run, on_delete=models.PROTECT, related_name="delivery_records", null=True, blank=True
    )
    transition_id = models.UUIDField()
    consumer = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("chat", "transition_id", "consumer"),
                name="delivery_transition_consumer_unique",
            ),
            models.CheckConstraint(condition=Q(consumer__regex=r"\S"), name="delivery_consumer_nonblank"),
        ]


class CleanupIntent(UUIDModel):
    class State(models.TextChoices):
        WAITING = "waiting"
        CLAIMED = "claimed"
        DONE = "done"
        BLOCKED = "blocked"

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="cleanup_intents")
    chat = models.ForeignKey(
        Chat, on_delete=models.PROTECT, related_name="cleanup_intents", null=True, blank=True
    )
    run = models.ForeignKey(
        Run, on_delete=models.PROTECT, related_name="cleanup_intents", null=True, blank=True
    )
    deletion_transition_id = models.UUIDField()
    blob = models.ForeignKey(
        Blob, on_delete=models.PROTECT, related_name="cleanup_intents", null=True, blank=True
    )
    content_record = models.ForeignKey(
        ContentRecord,
        on_delete=models.PROTECT,
        related_name="cleanup_intents",
        null=True,
        blank=True,
    )
    checkpoint_id = models.TextField(null=True, blank=True)
    expected_revision = models.BigIntegerField()
    state = models.CharField(max_length=7, choices=State, default=State.WAITING)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(
                        blob__isnull=False,
                        content_record__isnull=True,
                        checkpoint_id__isnull=True,
                        chat__isnull=True,
                        run__isnull=True,
                    )
                    | Q(
                        blob__isnull=True,
                        content_record__isnull=False,
                        checkpoint_id__isnull=True,
                        chat__isnull=True,
                        run__isnull=True,
                    )
                    | Q(
                        blob__isnull=True,
                        content_record__isnull=True,
                        checkpoint_id__isnull=False,
                        chat__isnull=False,
                        run__isnull=False,
                    )
                ),
                name="cleanup_exact_target_shape",
            ),
            models.CheckConstraint(
                condition=Q(run__isnull=True) | Q(chat__isnull=False),
                name="cleanup_run_requires_chat",
            ),
            models.CheckConstraint(
                condition=Q(checkpoint_id__isnull=True) | Q(checkpoint_id__regex=r"\S"),
                name="cleanup_checkpoint_nonblank",
            ),
            models.CheckConstraint(
                condition=Q(expected_revision__range=(0, SAFE_COUNT_MAX)),
                name="cleanup_revision_safe",
            ),
            models.CheckConstraint(
                condition=Q(state__in=("waiting", "claimed", "done", "blocked")),
                name="cleanup_state_valid",
            ),
            models.UniqueConstraint(
                fields=("deletion_transition_id", "blob"),
                condition=Q(blob__isnull=False),
                name="cleanup_blob_transition_unique",
            ),
            models.UniqueConstraint(
                fields=("deletion_transition_id", "content_record"),
                condition=Q(content_record__isnull=False),
                name="cleanup_content_transition_unique",
            ),
            models.UniqueConstraint(
                fields=("deletion_transition_id", "run", "checkpoint_id"),
                condition=Q(checkpoint_id__isnull=False),
                name="cleanup_checkpoint_transition_unique",
            ),
        ]
        indexes = [models.Index(fields=("state",), name="cleanup_pending_state_idx")]
