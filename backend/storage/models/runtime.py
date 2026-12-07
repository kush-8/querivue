from django.db import models
from django.db.models import F, Q

from .base import UUIDModel
from .datasets import Dataset, DatasetSnapshot
from .projects import Chat, Project


SAFE_COUNT_MAX = 9_007_199_254_740_991


class Message(UUIDModel):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="messages")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="messages")
    original_content = models.ForeignKey(
        "ContentRecord", on_delete=models.PROTECT, related_name="original_messages"
    )
    received_at = models.DateTimeField()
    target_content = models.ForeignKey(
        "ContentRecord",
        on_delete=models.PROTECT,
        related_name="targeted_messages",
        null=True,
        blank=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "id"), name="message_owner_identity"),
        ]
        indexes = [models.Index(fields=("chat", "received_at"), name="message_chat_received_idx")]


class Intake(UUIDModel):
    class EntryStatus(models.TextChoices):
        PENDING = "pending"
        WAITING = "waiting"
        ADMITTED = "admitted"
        REJECTED = "rejected"
        UNAVAILABLE = "unavailable"
        EXPIRED = "expired"
        CANCELLED = "cancelled"

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="intakes")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="intakes")
    message = models.ForeignKey(Message, on_delete=models.PROTECT, related_name="intakes")
    submission_key = models.BinaryField()
    submission_digest = models.BinaryField(max_length=32)
    received_cutoff = models.BigIntegerField()
    target_record = models.ForeignKey(
        "ContentRecord", on_delete=models.PROTECT, related_name="targeted_intakes", null=True, blank=True
    )
    original_input = models.ForeignKey(
        "ContentRecord", on_delete=models.PROTECT, related_name="original_intakes"
    )
    entry_status = models.CharField(max_length=11, choices=EntryStatus, default=EntryStatus.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revision = models.BigIntegerField(default=0)
    admitted_run = models.ForeignKey(
        "Run", on_delete=models.PROTECT, related_name="admitted_intakes", null=True, blank=True
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "submission_key"), name="intake_submission_unique"),
            models.UniqueConstraint(fields=("project", "chat", "id"), name="intake_owner_identity"),
            models.UniqueConstraint(
                fields=("project", "chat", "id", "message"), name="intake_message_identity"
            ),
            models.UniqueConstraint(
                fields=("project", "chat", "id", "message", "received_cutoff"),
                name="intake_origin_identity",
            ),
            models.UniqueConstraint(
                fields=("project", "chat", "admitted_run", "id"), name="intake_admitted_run_identity"
            ),
            models.CheckConstraint(
                condition=Q(received_cutoff__range=(0, SAFE_COUNT_MAX)), name="intake_cutoff_safe"
            ),
            models.CheckConstraint(
                condition=Q(revision__range=(0, SAFE_COUNT_MAX)), name="intake_revision_safe"
            ),
            models.CheckConstraint(condition=Q(expires_at__gt=F("created_at")), name="intake_expiry_after_created"),
            models.CheckConstraint(
                condition=Q(entry_status__in=(
                    "pending", "waiting", "admitted", "rejected", "unavailable", "expired", "cancelled"
                )),
                name="intake_status_valid",
            ),
            models.CheckConstraint(
                condition=(Q(entry_status="admitted", admitted_run__isnull=False)
                           | ~Q(entry_status="admitted") & Q(admitted_run__isnull=True)),
                name="intake_admission_matches_status",
            ),
        ]
        indexes = [
            models.Index(fields=("chat", "created_at"), name="intake_chat_created_idx"),
            models.Index(fields=("entry_status", "expires_at"), name="intake_status_expiry_idx"),
        ]


class Run(UUIDModel):
    class Status(models.TextChoices):
        ADMITTED = "admitted"
        RUNNING = "running"
        WAITING = "waiting"
        REVIEW = "review"
        FINALIZING = "finalizing"
        COMPLETED = "completed"
        FAILED = "failed"
        INVALIDATED = "invalidated"
        CANCELLED = "cancelled"
        EXPIRED = "expired"

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="runs")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="runs")
    original_intake = models.OneToOneField(
        Intake, on_delete=models.PROTECT, related_name="originated_run"
    )
    original_message = models.ForeignKey(Message, on_delete=models.PROTECT, related_name="runs")
    basis_record = models.ForeignKey("ContentRecord", on_delete=models.PROTECT, related_name="basis_runs")
    configuration_record = models.ForeignKey(
        "ContentRecord", on_delete=models.PROTECT, related_name="configuration_runs"
    )
    budget_record = models.ForeignKey("ContentRecord", on_delete=models.PROTECT, related_name="budget_runs")
    timer_record = models.ForeignKey("ContentRecord", on_delete=models.PROTECT, related_name="timer_runs")
    cutoff = models.BigIntegerField()
    status = models.CharField(max_length=11, choices=Status, default=Status.ADMITTED)
    revision = models.BigIntegerField(default=0)
    owner = models.UUIDField(null=True, blank=True)
    lease_generation = models.BigIntegerField(default=0)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    active_deadline = models.DateTimeField()
    hard_deadline = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    analysis_started = models.BooleanField(default=False)
    generated_content_revoked = models.BooleanField(default=False)
    active_task = models.ForeignKey(
        "Task", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    final_candidate = models.ForeignKey(
        "FinalCandidate", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    clarification_wait = models.ForeignKey(
        "ClarificationWait", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "id"), name="run_owner_identity"),
            models.CheckConstraint(condition=Q(cutoff__range=(0, SAFE_COUNT_MAX)), name="run_cutoff_safe"),
            models.CheckConstraint(condition=Q(revision__range=(0, SAFE_COUNT_MAX)), name="run_revision_safe"),
            models.CheckConstraint(
                condition=Q(lease_generation__range=(0, SAFE_COUNT_MAX)), name="run_generation_safe"
            ),
            models.CheckConstraint(
                condition=Q(status__in=(
                    "admitted", "running", "waiting", "review", "finalizing", "completed", "failed",
                    "invalidated", "cancelled", "expired",
                )), name="run_status_valid"
            ),
            models.CheckConstraint(
                condition=(Q(owner__isnull=True, lease_expires_at__isnull=True)
                           | Q(owner__isnull=False, lease_expires_at__isnull=False,
                               lease_generation__range=(1, SAFE_COUNT_MAX))),
                name="run_lease_pair_valid",
            ),
            models.CheckConstraint(condition=Q(hard_deadline__gte=F("active_deadline")), name="run_deadlines_ordered"),
        ]
        indexes = [
            models.Index(fields=("chat", "created_at"), name="run_chat_created_idx"),
            models.Index(fields=("status", "active_deadline"), name="run_status_deadline_idx"),
            models.Index(fields=("owner", "lease_expires_at"), name="run_owner_lease_idx"),
        ]


class ChatVisibility(UUIDModel):
    class EventKind(models.TextChoices):
        RECEIPT = "receipt"
        INTERPRETATION = "interpretation"
        PUBLICATION = "publication"
        REVOCATION = "revocation"

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="visibility_events")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="visibility_events")
    sequence = models.BigIntegerField()
    event_kind = models.CharField(max_length=14, choices=EventKind)
    record = models.ForeignKey("ContentRecord", on_delete=models.PROTECT, related_name="visibility_events")
    transition_id = models.UUIDField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("chat", "sequence"), name="visibility_chat_sequence_unique"),
            models.UniqueConstraint(
                fields=("chat", "transition_id", "event_kind"), name="visibility_transition_kind_unique"
            ),
            models.CheckConstraint(
                condition=Q(sequence__range=(0, SAFE_COUNT_MAX)), name="visibility_sequence_safe"
            ),
            models.CheckConstraint(
                condition=Q(event_kind__in=("receipt", "interpretation", "publication", "revocation")),
                name="visibility_kind_valid",
            ),
        ]
        indexes = [models.Index(fields=("chat", "created_at"), name="visibility_chat_time_idx")]


class RunSource(UUIDModel):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="run_sources")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="run_sources")
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="sources")
    dataset = models.ForeignKey(Dataset, on_delete=models.PROTECT, related_name="run_sources")
    snapshot = models.ForeignKey(DatasetSnapshot, on_delete=models.PROTECT, related_name="run_sources")
    ordinal = models.BigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("run", "dataset"), name="run_source_dataset_unique"),
            models.UniqueConstraint(fields=("run", "ordinal"), name="run_source_ordinal_unique"),
            models.CheckConstraint(
                condition=Q(ordinal__range=(0, SAFE_COUNT_MAX)), name="run_source_ordinal_safe"
            ),
        ]
        indexes = [models.Index(fields=("dataset", "run"), name="run_source_reverse_idx")]
