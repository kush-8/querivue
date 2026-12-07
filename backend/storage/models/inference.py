from django.db import models
from django.db.models import F, Q

from .base import UUIDModel
from .content import ContentRecord
from .execution import ActionAttempt, RunOwnedModel, SAFE_COUNT_MAX
from .projects import Chat, Project
from .runtime import Intake, Run


class LogicalInvocation(UUIDModel):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="logical_invocations")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="logical_invocations")
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="logical_invocations", null=True, blank=True)
    intake = models.ForeignKey(Intake, on_delete=models.PROTECT, related_name="logical_invocations", null=True, blank=True)
    role = models.CharField(max_length=16)
    invocation_key = models.BinaryField()
    canonical_request = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="logical_invocations")
    request_digest = models.BinaryField(max_length=32)
    status = models.CharField(max_length=16, default="reserved")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "id"), name="logical_chat_identity"),
            models.UniqueConstraint(fields=("project", "chat", "run", "id"), name="logical_run_identity"),
            models.UniqueConstraint(fields=("project", "chat", "intake", "id"), name="logical_intake_identity"),
            models.UniqueConstraint(fields=("run", "invocation_key"), condition=Q(run__isnull=False), name="logical_run_key_unique"),
            models.UniqueConstraint(fields=("intake", "invocation_key"), condition=Q(intake__isnull=False), name="logical_intake_key_unique"),
            models.CheckConstraint(condition=(Q(run__isnull=False, intake__isnull=True) | Q(run__isnull=True, intake__isnull=False)), name="logical_exactly_one_scope"),
            models.CheckConstraint(condition=(Q(role="entry", intake__isnull=False, run__isnull=True) | ~Q(role="entry") & Q(run__isnull=False, intake__isnull=True)), name="logical_role_matches_scope"),
        ]
        indexes = [models.Index(fields=("project", "chat", "status"), name="logical_scope_status_idx")]


class PhysicalRequest(UUIDModel):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="physical_requests")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="physical_requests")
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="physical_requests", null=True, blank=True)
    intake = models.ForeignKey(Intake, on_delete=models.PROTECT, related_name="physical_requests", null=True, blank=True)
    invocation = models.ForeignKey(LogicalInvocation, on_delete=models.PROTECT, related_name="physical_requests")
    physical_ordinal = models.BigIntegerField()
    request_key = models.BinaryField()
    request_hash = models.BinaryField(max_length=32)
    request_record = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="physical_requests")
    status = models.CharField(max_length=10, default="reserved")
    attempt = models.BigIntegerField(default=1)
    generation = models.BigIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "id"), name="physical_chat_identity"),
            models.UniqueConstraint(fields=("invocation", "id"), name="physical_invocation_identity"),
            models.UniqueConstraint(fields=("invocation", "physical_ordinal"), name="physical_invocation_ordinal_unique"),
            models.UniqueConstraint(fields=("invocation", "request_key"), name="physical_invocation_key_unique"),
            models.CheckConstraint(condition=Q(status__in=("reserved", "dispatched", "completed", "incomplete", "unknown", "failed")), name="physical_status_valid"),
            models.CheckConstraint(condition=Q(physical_ordinal__range=(1, SAFE_COUNT_MAX)) & Q(attempt__range=(1, SAFE_COUNT_MAX)) & Q(generation__range=(1, SAFE_COUNT_MAX)), name="physical_numbers_positive"),
            models.CheckConstraint(condition=(Q(run__isnull=False, intake__isnull=True) | Q(run__isnull=True, intake__isnull=False)), name="physical_exactly_one_scope"),
        ]


class ModelCompletion(UUIDModel):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="model_completions")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="model_completions")
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="model_completions", null=True, blank=True)
    intake = models.ForeignKey(Intake, on_delete=models.PROTECT, related_name="model_completions", null=True, blank=True)
    invocation = models.ForeignKey(LogicalInvocation, on_delete=models.PROTECT, related_name="completions")
    physical_request = models.OneToOneField(PhysicalRequest, on_delete=models.PROTECT, related_name="completion")
    content_record = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="model_completions", null=True, blank=True)
    status = models.CharField(max_length=10)
    recorded_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(status__in=("completed", "incomplete", "unknown", "failed")), name="completion_status_valid"),
            models.CheckConstraint(condition=(Q(status="completed", content_record__isnull=False) | ~Q(status="completed")), name="completed_has_content"),
            models.CheckConstraint(condition=(Q(run__isnull=False, intake__isnull=True) | Q(run__isnull=True, intake__isnull=False)), name="completion_exactly_one_scope"),
        ]


class Draft(RunOwnedModel):
    action_attempt = models.ForeignKey(ActionAttempt, on_delete=models.PROTECT, related_name="drafts")
    originating_invocation = models.ForeignKey(LogicalInvocation, on_delete=models.PROTECT, related_name="drafts")
    content_record = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="drafts")
    content_hash = models.BinaryField(max_length=32)
    input_packet_hash = models.BinaryField(max_length=32)
    source_input_hash = models.BinaryField(max_length=32)
    rendering_policy = models.BinaryField()
    completeness = models.CharField(max_length=8)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "run", "id"), name="draft_owner_identity"),
            models.UniqueConstraint(fields=("project", "chat", "run", "id", "content_hash", "input_packet_hash", "rendering_policy"), name="draft_review_binding_identity"),
            models.CheckConstraint(condition=Q(completeness__in=("complete", "partial")), name="draft_completeness_valid"),
        ]


class Review(RunOwnedModel):
    draft = models.ForeignKey(Draft, on_delete=models.PROTECT, related_name="reviews")
    review_pass = models.PositiveSmallIntegerField()
    verdict = models.CharField(max_length=8)
    canonical_assessment = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="reviews")
    draft_content_hash = models.BinaryField(max_length=32)
    draft_input_packet_hash = models.BinaryField(max_length=32)
    rendering_policy = models.BinaryField()
    deadline = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "run", "id"), name="review_owner_identity"),
            models.UniqueConstraint(fields=("project", "chat", "run", "id", "draft", "verdict", "draft_content_hash", "draft_input_packet_hash", "rendering_policy"), name="review_approval_binding_identity"),
            models.UniqueConstraint(fields=("run", "review_pass"), name="review_run_pass_unique"),
            models.CheckConstraint(condition=Q(review_pass__in=(1, 2)), name="review_pass_valid"),
            models.CheckConstraint(condition=Q(verdict__in=("approved", "rejected", "failed")), name="review_verdict_valid"),
            models.CheckConstraint(condition=Q(deadline__gt=F("created_at")), name="review_deadline_after_created"),
        ]
