from django.db import models
from django.db.models import Q

from .base import TimestampedUUIDModel


class ArtifactBinding(TimestampedUUIDModel):
    """An explicit public artifact identity for one published canonical result."""

    project = models.ForeignKey("Project", on_delete=models.PROTECT, related_name="artifact_bindings")
    chat = models.ForeignKey("Chat", on_delete=models.PROTECT, related_name="artifact_bindings")
    run = models.ForeignKey("Run", on_delete=models.PROTECT, related_name="artifact_bindings")
    publication = models.ForeignKey("Publication", on_delete=models.PROTECT, related_name="artifact_bindings")
    canonical_record = models.ForeignKey("ContentRecord", on_delete=models.PROTECT, related_name="artifact_bindings")
    blob = models.ForeignKey("Blob", on_delete=models.PROTECT, related_name="artifact_bindings")
    role = models.CharField(max_length=32)
    ordinal = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("publication", "role", "ordinal"), name="artifact_publication_role_ordinal_unique"),
            models.CheckConstraint(condition=Q(role__regex=r"^[a-z][a-z0-9_]{0,31}$"), name="artifact_role_valid"),
        ]


class BlobRunProvenance(TimestampedUUIDModel):
    """Immutable Run ownership assigned while an output Blob is staging."""

    project = models.ForeignKey("Project", on_delete=models.PROTECT, related_name="blob_run_provenances")
    chat = models.ForeignKey("Chat", on_delete=models.PROTECT, related_name="blob_run_provenances")
    run = models.ForeignKey("Run", on_delete=models.PROTECT, related_name="blob_run_provenances")
    blob = models.OneToOneField("Blob", on_delete=models.PROTECT, related_name="run_provenance")
    staging_owner = models.UUIDField()
    staging_generation = models.BigIntegerField()
    staging_revision = models.BigIntegerField()
    run_lease_generation = models.BigIntegerField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(staging_generation__gte=1), name="provenance_staging_generation_positive"),
            models.CheckConstraint(condition=Q(run_lease_generation__gte=1), name="provenance_run_generation_positive"),
            models.CheckConstraint(condition=Q(staging_revision__gte=0), name="provenance_staging_revision_safe"),
        ]


class FinalizationReceipt(TimestampedUUIDModel):
    publication = models.OneToOneField("Publication", on_delete=models.PROTECT,
                                       related_name="finalization_receipt")
    fingerprint = models.BinaryField(max_length=32)
