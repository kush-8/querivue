from django.db import models
from django.db.models import F, Q

from .base import UUIDModel
from .content import ContentRecord
from .execution import SAFE_COUNT_MAX
from .projects import Chat, Project
from .runtime import Intake, Run


class BudgetReservation(UUIDModel):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="budget_reservations")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="budget_reservations")
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="budget_reservations", null=True, blank=True)
    intake = models.ForeignKey(Intake, on_delete=models.PROTECT, related_name="budget_reservations", null=True, blank=True)
    reservation_key = models.BinaryField()
    canonical_record = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="budget_reservations")
    phase = models.CharField(max_length=8, default="reserved")
    revision = models.BigIntegerField(default=0)
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "id"), name="reservation_chat_identity"),
            models.UniqueConstraint(fields=("project", "chat", "run", "id"), name="reservation_run_identity"),
            models.UniqueConstraint(fields=("project", "chat", "intake", "id"), name="reservation_intake_identity"),
            models.UniqueConstraint(fields=("run", "reservation_key"), condition=Q(run__isnull=False), name="reservation_run_key_unique"),
            models.UniqueConstraint(fields=("intake", "reservation_key"), condition=Q(intake__isnull=False), name="reservation_intake_key_unique"),
            models.CheckConstraint(condition=(Q(run__isnull=False, intake__isnull=True) | Q(run__isnull=True, intake__isnull=False)), name="reservation_exactly_one_scope"),
            models.CheckConstraint(condition=Q(phase__in=("reserved", "unknown", "settled")), name="reservation_phase_valid"),
            models.CheckConstraint(condition=Q(revision__range=(0, SAFE_COUNT_MAX)), name="reservation_revision_safe"),
            models.CheckConstraint(condition=Q(expires_at__gt=F("created_at")), name="reservation_expiry_after_created"),
        ]


class BudgetSettlement(UUIDModel):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="budget_settlements")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="budget_settlements")
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="budget_settlements", null=True, blank=True)
    intake = models.ForeignKey(Intake, on_delete=models.PROTECT, related_name="budget_settlements", null=True, blank=True)
    reservation = models.ForeignKey(BudgetReservation, on_delete=models.PROTECT, related_name="settlements")
    settlement_key = models.BinaryField()
    ordinal = models.BigIntegerField()
    canonical_record = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="budget_settlements")
    recorded_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("reservation", "settlement_key"), name="settlement_reservation_key_unique"),
            models.UniqueConstraint(fields=("reservation", "ordinal"), name="settlement_reservation_ordinal_unique"),
            models.CheckConstraint(condition=Q(ordinal__range=(1, SAFE_COUNT_MAX)), name="settlement_ordinal_positive"),
            models.CheckConstraint(condition=(Q(run__isnull=False, intake__isnull=True) | Q(run__isnull=True, intake__isnull=False)), name="settlement_exactly_one_scope"),
        ]


class RunBudgetSnapshot(UUIDModel):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="budget_snapshots")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="budget_snapshots")
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="budget_snapshots")
    revision = models.BigIntegerField()
    canonical_record = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="budget_snapshots")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "run", "id"), name="budget_snapshot_owner_identity"),
            models.UniqueConstraint(fields=("run", "revision"), name="budget_snapshot_run_revision_unique"),
            models.CheckConstraint(condition=Q(revision__range=(0, SAFE_COUNT_MAX)), name="budget_snapshot_revision_safe"),
        ]


class ProgressApplication(UUIDModel):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="progress_applications")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="progress_applications")
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="progress_applications")
    cycle = models.BigIntegerField()
    canonical_progress = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="progress_applications")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "run", "id"), name="progress_owner_identity"),
            models.UniqueConstraint(fields=("run", "cycle"), name="progress_run_cycle_unique"),
            models.CheckConstraint(condition=Q(cycle__range=(0, SAFE_COUNT_MAX)), name="progress_cycle_safe"),
        ]
