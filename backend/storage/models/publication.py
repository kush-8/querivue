from django.db import models
from django.db.models import F, Q

from .content import ContentRecord
from .execution import ActionAttempt, RunOwnedModel, SAFE_COUNT_MAX
from .inference import Draft, LogicalInvocation, Review
from .runtime import Intake, Message


class ClarificationWait(RunOwnedModel):
    action_attempt = models.ForeignKey(ActionAttempt, on_delete=models.PROTECT, related_name="clarification_waits")
    question_record = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="clarification_waits")
    slot = models.PositiveSmallIntegerField()
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    run_deadline = models.DateTimeField()
    revision = models.BigIntegerField(default=0)
    state = models.CharField(max_length=10, default="waiting")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "run", "id"), name="wait_owner_identity"),
            models.UniqueConstraint(fields=("run", "slot"), name="wait_run_slot_unique"),
            models.CheckConstraint(condition=Q(slot__in=(1, 2)), name="wait_slot_valid"),
            models.CheckConstraint(condition=Q(created_at__lt=F("expires_at")) & Q(expires_at__lte=F("run_deadline")), name="wait_window_valid"),
            models.CheckConstraint(condition=Q(revision__range=(0, SAFE_COUNT_MAX)), name="wait_revision_safe"),
            models.CheckConstraint(condition=Q(state__in=("waiting", "answered", "expired", "cancelled")), name="wait_state_valid"),
        ]


class AcceptedReply(RunOwnedModel):
    wait = models.OneToOneField(ClarificationWait, on_delete=models.PROTECT, related_name="accepted_reply")
    intake = models.OneToOneField(Intake, on_delete=models.PROTECT, related_name="accepted_reply")
    message = models.ForeignKey(Message, on_delete=models.PROTECT, related_name="accepted_replies")
    reply_record = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="accepted_replies")
    accepted_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=("project", "chat", "run", "wait", "intake", "message", "id"), name="accepted_reply_owner_identity")]


class FinalCandidate(RunOwnedModel):
    kind = models.CharField(max_length=8)
    canonical_record = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="final_candidates")
    originating_invocation = models.ForeignKey(LogicalInvocation, on_delete=models.PROTECT, related_name="final_candidates")
    content_hash = models.BinaryField(max_length=32)
    source_input_hash = models.BinaryField(max_length=32)
    rendering_policy = models.BinaryField()
    valid_until = models.DateTimeField()
    completeness = models.CharField(max_length=8, default="complete")
    draft = models.ForeignKey(Draft, on_delete=models.PROTECT, related_name="final_candidates", null=True, blank=True)
    review = models.ForeignKey(Review, on_delete=models.PROTECT, related_name="final_candidates", null=True, blank=True)
    approval_verdict = models.CharField(max_length=8, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "run", "id"), name="candidate_owner_identity"),
            models.UniqueConstraint(fields=("project", "chat", "run", "id", "kind"), name="candidate_kind_binding_identity"),
            models.UniqueConstraint(fields=("project", "chat", "run", "id", "review"), name="candidate_review_binding_identity"),
            models.CheckConstraint(condition=Q(kind__in=("reviewed", "direct")), name="candidate_kind_valid"),
            models.CheckConstraint(condition=Q(completeness__in=("complete", "partial")), name="candidate_completeness_valid"),
            models.CheckConstraint(condition=(Q(kind="reviewed", draft__isnull=False, review__isnull=False, approval_verdict__isnull=False, approval_verdict="approved") | Q(kind="direct", draft__isnull=True, review__isnull=True, approval_verdict__isnull=True, completeness="complete")), name="candidate_kind_binding_valid"),
            models.CheckConstraint(condition=Q(valid_until__gt=F("created_at")), name="candidate_validity_after_created"),
        ]


class Publication(RunOwnedModel):
    terminal_kind = models.CharField(max_length=18)
    canonical_result_record = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="publications")
    candidate = models.ForeignKey(FinalCandidate, on_delete=models.PROTECT, related_name="publications", null=True, blank=True)
    review = models.ForeignKey(Review, on_delete=models.PROTECT, related_name="publications", null=True, blank=True)
    revision = models.BigIntegerField(default=0)
    published_at = models.DateTimeField()
    revoked = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("run",), name="publication_run_terminal_unique"),
            models.CheckConstraint(condition=Q(revision__range=(0, SAFE_COUNT_MAX)), name="publication_revision_safe"),
            models.CheckConstraint(condition=Q(terminal_kind__in=("reviewed", "direct", "operational_notice")), name="publication_kind_valid"),
            models.CheckConstraint(condition=(Q(terminal_kind="reviewed", candidate__isnull=False, review__isnull=False) | Q(terminal_kind="direct", candidate__isnull=False, review__isnull=True) | Q(terminal_kind="operational_notice", candidate__isnull=True, review__isnull=True)), name="publication_kind_binding_valid"),
        ]
