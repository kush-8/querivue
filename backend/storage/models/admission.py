from django.db import models


class OperatorGuard(models.Model):
    """Single local row serializing operator-wide admission decisions.

    Authoritative usage stays in intake and run ledgers, never on this row.
    """

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="operator_guard_singleton")]


class IntakeAdmissionEvidence(models.Model):
    """Canonical evidence for one intake's admission transition."""

    intake = models.OneToOneField("storage.Intake", primary_key=True, on_delete=models.PROTECT,
                                  related_name="admission_evidence")
    project = models.ForeignKey("storage.Project", on_delete=models.PROTECT)
    chat = models.ForeignKey("storage.Chat", on_delete=models.PROTECT)
    receipt_record = models.ForeignKey("storage.ContentRecord", on_delete=models.PROTECT,
                                       related_name="intake_receipt_evidence")
    owner = models.UUIDField()
    generation = models.BigIntegerField()
    attempt = models.BigIntegerField()
    lease_expires_at = models.DateTimeField()
    admission_record = models.ForeignKey("storage.ContentRecord", on_delete=models.PROTECT,
                                         related_name="intake_admission_evidence", null=True, blank=True)
    context_record = models.ForeignKey("storage.ContentRecord", on_delete=models.PROTECT,
                                       related_name="intake_context_evidence", null=True, blank=True)
    admitted_receipt_record = models.ForeignKey("storage.ContentRecord", on_delete=models.PROTECT,
                                                related_name="admission_receipt_evidence", null=True, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=(models.Q(admission_record__isnull=True, context_record__isnull=True,
                                admitted_receipt_record__isnull=True)
                       | models.Q(admission_record__isnull=False, context_record__isnull=False,
                                  admitted_receipt_record__isnull=False)),
            name="intake_admission_evidence_pair"),
            models.CheckConstraint(condition=models.Q(generation__range=(1, 9_007_199_254_740_991)),
                                   name="intake_evidence_generation_safe"),
            models.CheckConstraint(condition=models.Q(attempt__range=(1, 9_007_199_254_740_991)),
                                   name="intake_evidence_attempt_safe")]
