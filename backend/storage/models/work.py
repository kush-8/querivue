from django.db import models
from django.db.models import Q

from .base import UUIDModel


class WorkIntent(UUIDModel):
    project = models.ForeignKey("storage.Project", on_delete=models.PROTECT)
    chat = models.ForeignKey("storage.Chat", on_delete=models.PROTECT)
    run = models.ForeignKey("storage.Run", on_delete=models.PROTECT)
    result_record = models.ForeignKey("storage.ContentRecord", on_delete=models.PROTECT)
    configuration_record = models.ForeignKey("storage.ContentRecord", on_delete=models.PROTECT, related_name="work_configurations")
    kind = models.CharField(max_length=32, default="finalize_chart")
    schema_version = models.PositiveSmallIntegerField(default=1)
    run_revision = models.BigIntegerField()
    run_owner = models.UUIDField()
    run_lease_generation = models.BigIntegerField()
    payload_digest = models.BinaryField(max_length=32)
    created_at = models.DateTimeField(auto_now_add=True)
    due_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    state = models.CharField(max_length=16, default="pending")
    publish_count = models.PositiveSmallIntegerField(default=0)
    claim_owner = models.UUIDField(null=True)
    claim_generation = models.PositiveIntegerField(default=0)
    claim_expires_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("run", "run_revision", "kind"), name="work_logical_wake_unique"),
            models.CheckConstraint(condition=Q(state__in=("pending", "dispatched", "claimed", "waiting_retry", "blocked", "done", "obsolete")), name="work_state_valid"),
            models.CheckConstraint(condition=Q(publish_count__lte=5), name="work_publish_bounded"),
        ]
        indexes = [models.Index(fields=("state", "due_at"), name="work_due_idx")]


class DeliveryAttempt(UUIDModel):
    work = models.ForeignKey(WorkIntent, on_delete=models.PROTECT, related_name="deliveries")
    publish_attempt = models.PositiveSmallIntegerField()
    envelope_digest = models.BinaryField(max_length=32)
    publisher = models.UUIDField()
    publisher_generation = models.PositiveIntegerField()
    lease_expires_at = models.DateTimeField()
    state = models.CharField(max_length=10, default="unknown")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("work", "publish_attempt"), name="delivery_work_attempt_unique"),
            models.CheckConstraint(condition=Q(state__in=("unknown", "sent", "observed")), name="delivery_attempt_state_valid"),
        ]
