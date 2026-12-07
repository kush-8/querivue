from django.db import models
from django.db.models import F, Q

from .base import UUIDModel
from .content import ContentRecord
from .projects import Chat, Project
from .runtime import Run


SAFE_COUNT_MAX = 9_007_199_254_740_991


class RunOwnedModel(UUIDModel):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    chat = models.ForeignKey(Chat, on_delete=models.PROTECT, related_name="+")
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="+")

    class Meta:
        abstract = True


class Task(RunOwnedModel):
    type = models.CharField(max_length=13)
    status = models.CharField(max_length=16, default="pending")
    ordinal = models.BigIntegerField()
    revision = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "run", "id"), name="task_owner_identity"),
            models.UniqueConstraint(fields=("run", "ordinal"), name="task_run_ordinal_unique"),
            models.CheckConstraint(condition=Q(type__in=("analysis", "answer", "clarify", "direct_answer")), name="task_type_valid"),
            models.CheckConstraint(condition=Q(ordinal__range=(0, SAFE_COUNT_MAX)) & Q(revision__range=(0, SAFE_COUNT_MAX)), name="task_counters_safe"),
        ]
        indexes = [models.Index(fields=("run", "status", "ordinal"), name="task_run_queue_idx")]


class Action(RunOwnedModel):
    task = models.ForeignKey(Task, on_delete=models.PROTECT, related_name="actions")
    type = models.CharField(max_length=13)
    status = models.CharField(max_length=16, default="pending")
    ordinal = models.BigIntegerField()
    current_attempt = models.BigIntegerField(default=1)
    execution_generation = models.BigIntegerField(default=1)
    revision = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "run", "id"), name="action_owner_identity"),
            models.UniqueConstraint(fields=("project", "chat", "run", "task", "id"), name="action_task_identity"),
            models.UniqueConstraint(fields=("task", "ordinal"), name="action_task_ordinal_unique"),
            models.CheckConstraint(condition=Q(type__in=("sql", "python", "answer", "clarify", "direct_answer")), name="action_type_valid"),
            models.CheckConstraint(condition=Q(ordinal__range=(0, SAFE_COUNT_MAX)) & Q(revision__range=(0, SAFE_COUNT_MAX)), name="action_counters_safe"),
            models.CheckConstraint(condition=Q(current_attempt__range=(1, SAFE_COUNT_MAX)) & Q(execution_generation__range=(1, SAFE_COUNT_MAX)), name="action_attempt_generation_positive"),
        ]
        indexes = [models.Index(fields=("run", "status"), name="action_run_status_idx")]


class ActionAttempt(RunOwnedModel):
    task = models.ForeignKey(Task, on_delete=models.PROTECT, related_name="action_attempts")
    action = models.ForeignKey(Action, on_delete=models.PROTECT, related_name="attempts")
    attempt = models.BigIntegerField()
    execution_generation = models.BigIntegerField()
    record = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="action_attempts")
    status = models.CharField(max_length=16, default="pending")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "run", "id"), name="attempt_owner_identity"),
            models.UniqueConstraint(fields=("project", "chat", "run", "task", "action", "id"), name="attempt_mapping_identity"),
            models.UniqueConstraint(fields=("action", "attempt", "execution_generation"), name="attempt_number_generation_unique"),
            models.CheckConstraint(condition=Q(attempt__range=(1, SAFE_COUNT_MAX)) & Q(execution_generation__range=(1, SAFE_COUNT_MAX)), name="attempt_numbers_positive"),
        ]


class ActionOutcome(RunOwnedModel):
    attempt = models.OneToOneField(ActionAttempt, on_delete=models.PROTECT, related_name="outcome")
    canonical_outcome = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="action_outcomes")

    class Meta:
        constraints = [models.UniqueConstraint(fields=("project", "chat", "run", "attempt", "id"), name="action_outcome_owner_identity")]


class TaskPrerequisite(RunOwnedModel):
    task = models.ForeignKey(Task, on_delete=models.PROTECT, related_name="prerequisites")
    required_attempt = models.ForeignKey(ActionAttempt, on_delete=models.PROTECT, related_name="dependent_tasks")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "run", "task", "required_attempt", "id"), name="task_prerequisite_identity"),
            models.UniqueConstraint(fields=("task", "required_attempt"), name="task_prerequisite_unique"),
        ]


class ExecutionOperation(RunOwnedModel):
    action_attempt = models.ForeignKey(ActionAttempt, on_delete=models.PROTECT, related_name="operations")
    invocation_key = models.BinaryField()
    request_hash = models.BinaryField(max_length=32)
    request_record = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="execution_requests")
    deadline = models.DateTimeField()
    kind = models.CharField(max_length=11)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "run", "id"), name="operation_owner_identity"),
            models.UniqueConstraint(fields=("project", "chat", "run", "action_attempt", "id"), name="operation_mapping_identity"),
            models.UniqueConstraint(fields=("run", "invocation_key"), name="operation_invocation_key_unique"),
            models.CheckConstraint(condition=Q(kind__in=("sql_query", "python_code")), name="operation_kind_valid"),
        ]
        indexes = [models.Index(fields=("run", "created_at"), name="operation_run_time_idx")]


class OperationIncarnation(RunOwnedModel):
    operation = models.ForeignKey(ExecutionOperation, on_delete=models.PROTECT, related_name="incarnations")
    ordinal = models.BigIntegerField()
    execution_generation = models.BigIntegerField()
    canonical_record = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="operation_incarnations")
    status = models.CharField(max_length=16)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "run", "id"), name="incarnation_mapping_identity"),
            models.UniqueConstraint(fields=("project", "chat", "run", "operation", "id"), name="incarnation_owner_identity"),
            models.UniqueConstraint(fields=("operation", "ordinal"), name="incarnation_operation_ordinal_unique"),
            models.CheckConstraint(condition=Q(ordinal__range=(1, SAFE_COUNT_MAX)) & Q(execution_generation__range=(1, SAFE_COUNT_MAX)), name="incarnation_numbers_positive"),
        ]


class ExecutionOutcome(RunOwnedModel):
    incarnation = models.OneToOneField(OperationIncarnation, on_delete=models.PROTECT, related_name="outcome")
    canonical_payload = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="execution_outcomes")
    status = models.CharField(max_length=9)
    completed_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "chat", "run", "incarnation", "id"), name="execution_outcome_owner_identity"),
            models.CheckConstraint(condition=Q(status__in=("succeeded", "failed", "blocked")), name="execution_outcome_status_valid"),
        ]


class RetirementRecord(RunOwnedModel):
    incarnation = models.OneToOneField(OperationIncarnation, on_delete=models.PROTECT, related_name="retirement")
    canonical_proof = models.ForeignKey(ContentRecord, on_delete=models.PROTECT, related_name="retirement_records")
    confirmed_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=("project", "chat", "run", "incarnation", "id"), name="retirement_owner_identity")]
