import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("storage", "0008_run_pointer_integrity")]

    operations = [
        migrations.CreateModel(
            name="DeliveryRecord",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("transition_id", models.UUIDField()),
                ("consumer", models.TextField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "chat",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="delivery_records",
                        to="storage.chat",
                    ),
                ),
                (
                    "project",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="delivery_records",
                        to="storage.project",
                    ),
                ),
                (
                    "run",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="delivery_records",
                        to="storage.run",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("chat", "transition_id", "consumer"),
                        name="delivery_transition_consumer_unique",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("consumer__regex", "\\S")),
                        name="delivery_consumer_nonblank",
                    ),
                ]
            },
        ),
        migrations.CreateModel(
            name="CleanupIntent",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("deletion_transition_id", models.UUIDField()),
                ("checkpoint_id", models.TextField(blank=True, null=True)),
                ("expected_revision", models.BigIntegerField()),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("waiting", "Waiting"),
                            ("claimed", "Claimed"),
                            ("done", "Done"),
                            ("blocked", "Blocked"),
                        ],
                        default="waiting",
                        max_length=7,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "blob",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="cleanup_intents",
                        to="storage.blob",
                    ),
                ),
                (
                    "chat",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="cleanup_intents",
                        to="storage.chat",
                    ),
                ),
                (
                    "content_record",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="cleanup_intents",
                        to="storage.contentrecord",
                    ),
                ),
                (
                    "project",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="cleanup_intents",
                        to="storage.project",
                    ),
                ),
                (
                    "run",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="cleanup_intents",
                        to="storage.run",
                    ),
                ),
            ],
            options={
                "indexes": [
                    models.Index(fields=["state"], name="cleanup_pending_state_idx")
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=(
                            models.Q(
                                ("blob__isnull", False),
                                ("chat__isnull", True),
                                ("checkpoint_id__isnull", True),
                                ("content_record__isnull", True),
                                ("run__isnull", True),
                            )
                            | models.Q(
                                ("blob__isnull", True),
                                ("chat__isnull", True),
                                ("checkpoint_id__isnull", True),
                                ("content_record__isnull", False),
                                ("run__isnull", True),
                            )
                            | models.Q(
                                ("blob__isnull", True),
                                ("chat__isnull", False),
                                ("checkpoint_id__isnull", False),
                                ("content_record__isnull", True),
                                ("run__isnull", False),
                            )
                        ),
                        name="cleanup_exact_target_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("run__isnull", True))
                        | models.Q(("chat__isnull", False)),
                        name="cleanup_run_requires_chat",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("checkpoint_id__isnull", True))
                        | models.Q(("checkpoint_id__regex", "\\S")),
                        name="cleanup_checkpoint_nonblank",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("expected_revision__range", (0, 9_007_199_254_740_991))
                        ),
                        name="cleanup_revision_safe",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("state__in", ("waiting", "claimed", "done", "blocked"))
                        ),
                        name="cleanup_state_valid",
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(("blob__isnull", False)),
                        fields=("deletion_transition_id", "blob"),
                        name="cleanup_blob_transition_unique",
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(("content_record__isnull", False)),
                        fields=("deletion_transition_id", "content_record"),
                        name="cleanup_content_transition_unique",
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(("checkpoint_id__isnull", False)),
                        fields=("deletion_transition_id", "run", "checkpoint_id"),
                        name="cleanup_checkpoint_transition_unique",
                    ),
                ],
            },
        ),
    ]
