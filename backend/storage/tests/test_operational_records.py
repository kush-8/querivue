import uuid
from datetime import timedelta

from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from storage.models import (
    Blob,
    Chat,
    CleanupIntent,
    ContentRecord,
    DeliveryRecord,
    Intake,
    Message,
    Project,
    Run,
)


DIGEST = bytes(range(32))
SAFE_COUNT_MAX = 9_007_199_254_740_991


class OperationalRecordTests(TransactionTestCase):
    def force_constraints(self):
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    def assert_rejected(self, write, constraint):
        with self.assertRaises(IntegrityError) as raised, transaction.atomic():
            write()
            self.force_constraints()
        self.assertEqual(raised.exception.__cause__.diag.constraint_name, constraint)

    def project(self, suffix):
        return Project.objects.create(name=f"project-{suffix}".encode())

    def chat(self, project, suffix):
        return Chat.objects.create(project=project, title=f"chat-{suffix}".encode())

    def record(self, project, *, chat=None, run=None, suffix="record"):
        return ContentRecord.objects.create(
            project=project,
            chat=chat,
            run=run,
            kind=suffix,
            schema_version=1,
            canonical_bytes=suffix.encode(),
            digest=DIGEST,
        )

    def blob(self, project, suffix):
        return Blob.objects.create(
            project=project,
            storage_key=f"objects/{suffix}",
            byte_size=1,
            sha256=DIGEST,
            media_type="application/octet-stream",
            state=Blob.State.COMMITTED,
        )

    def create_run(self, project, chat, suffix):
        with transaction.atomic():
            message = Message.objects.create(
                project=project,
                chat=chat,
                original_content=self.record(project, chat=chat, suffix=f"message-{suffix}"),
                received_at=timezone.now(),
            )
            intake = Intake.objects.create(
                project=project,
                chat=chat,
                message=message,
                submission_key=f"submission-{suffix}".encode(),
                submission_digest=DIGEST,
                received_cutoff=0,
                original_input=self.record(project, chat=chat, suffix=f"intake-{suffix}"),
                expires_at=timezone.now() + timedelta(hours=1),
            )
            run = Run.objects.create(
                project=project,
                chat=chat,
                original_intake=intake,
                original_message=message,
                basis_record=self.record(project, chat=chat, suffix=f"basis-{suffix}"),
                configuration_record=self.record(project, suffix=f"config-{suffix}"),
                budget_record=self.record(project, chat=chat, suffix=f"budget-{suffix}"),
                timer_record=self.record(project, chat=chat, suffix=f"timer-{suffix}"),
                cutoff=0,
                active_deadline=timezone.now() + timedelta(minutes=30),
                hard_deadline=timezone.now() + timedelta(hours=1),
            )
            intake.entry_status = Intake.EntryStatus.ADMITTED
            intake.admitted_run = run
            intake.save(update_fields=("entry_status", "admitted_run"))
            self.force_constraints()
        return run

    def cleanup(self, project, transition, expected_revision=0, **target):
        return CleanupIntent.objects.create(
            project=project,
            deletion_transition_id=transition,
            expected_revision=expected_revision,
            **target,
        )

    def test_delivery_replay_key_is_chat_scoped_and_consumer_specific(self):
        project = self.project("delivery")
        first_chat = self.chat(project, "first")
        second_chat = self.chat(project, "second")
        transition = uuid.uuid4()

        DeliveryRecord.objects.create(
            project=project, chat=first_chat, transition_id=transition, consumer="checkpoint"
        )
        DeliveryRecord.objects.create(
            project=project, chat=first_chat, transition_id=transition, consumer="socket"
        )
        DeliveryRecord.objects.create(
            project=project, chat=second_chat, transition_id=transition, consumer="checkpoint"
        )

        self.assert_rejected(
            lambda: DeliveryRecord.objects.create(
                project=project,
                chat=first_chat,
                transition_id=transition,
                consumer="checkpoint",
            ),
            "delivery_transition_consumer_unique",
        )
        self.assert_rejected(
            lambda: DeliveryRecord.objects.create(
                project=project, chat=first_chat, transition_id=uuid.uuid4(), consumer="   "
            ),
            "delivery_consumer_nonblank",
        )

    def test_delivery_owner_scope_is_enforced(self):
        first = self.project("first")
        second = self.project("second")
        chat = self.chat(first, "first")
        self.assert_rejected(
            lambda: DeliveryRecord.objects.create(
                project=second,
                chat=chat,
                transition_id=uuid.uuid4(),
                consumer="checkpoint",
            ),
            "delivery_chat_owner_fk",
        )

    def test_cleanup_target_shape_revision_and_checkpoint_identity(self):
        project = self.project("shape")
        chat = self.chat(project, "shape")
        run = self.create_run(project, chat, "shape")
        transition = uuid.uuid4()

        self.cleanup(
            project,
            transition,
            chat=chat,
            run=run,
            checkpoint_id="checkpoint-1",
            expected_revision=SAFE_COUNT_MAX,
        )
        for target in (
            {},
            {"blob": self.blob(project, "shape"), "checkpoint_id": "checkpoint-2"},
            {"chat": chat, "run": run, "checkpoint_id": "   "},
        ):
            self.assert_rejected(
                lambda target=target: self.cleanup(project, uuid.uuid4(), **target),
                "cleanup_exact_target_shape"
                if target.get("checkpoint_id") != "   "
                else "cleanup_checkpoint_nonblank",
            )
        for revision in (-1, SAFE_COUNT_MAX + 1):
            self.assert_rejected(
                lambda revision=revision: self.cleanup(
                    project,
                    uuid.uuid4(),
                    blob=self.blob(project, f"revision-{revision}"),
                    expected_revision=revision,
                ),
                "cleanup_revision_safe",
            )

    def test_cleanup_replay_uniqueness_is_per_typed_target(self):
        project = self.project("unique")
        chat = self.chat(project, "unique")
        first_run = self.create_run(project, chat, "first")
        second_run = self.create_run(project, chat, "second")
        transition = uuid.uuid4()
        first_blob = self.blob(project, "first")
        second_blob = self.blob(project, "second")
        content = self.record(project, chat=chat, suffix="content")

        self.cleanup(project, transition, blob=first_blob)
        self.cleanup(project, transition, blob=second_blob)
        self.cleanup(project, transition, content_record=content)
        self.cleanup(
            project, transition, chat=chat, run=first_run, checkpoint_id="checkpoint"
        )
        self.cleanup(
            project, transition, chat=chat, run=second_run, checkpoint_id="checkpoint"
        )

        for target, constraint in (
            ({"blob": first_blob}, "cleanup_blob_transition_unique"),
            (
                {"content_record": content},
                "cleanup_content_transition_unique",
            ),
            (
                {"chat": chat, "run": first_run, "checkpoint_id": "checkpoint"},
                "cleanup_checkpoint_transition_unique",
            ),
        ):
            self.assert_rejected(
                lambda target=target: self.cleanup(project, transition, **target), constraint
            )

    def test_cleanup_targets_match_project_and_exact_content_owner(self):
        first = self.project("first-owner")
        second = self.project("second-owner")
        first_chat = self.chat(first, "first-owner")
        content = self.record(first, chat=first_chat, suffix="owned-content")

        self.assert_rejected(
            lambda: self.cleanup(second, uuid.uuid4(), blob=self.blob(first, "foreign")),
            "cleanup_blob_owner_fk",
        )
        self.assert_rejected(
            lambda: self.cleanup(second, uuid.uuid4(), content_record=content),
            "cleanup_content_project_owner_fk",
        )
        self.assert_rejected(
            lambda: self.cleanup(
                first, uuid.uuid4(), chat=first_chat, content_record=content
            ),
            "cleanup_exact_target_shape",
        )

    def test_operational_integrity_migration_reverses_and_reapplies(self):
        executor = MigrationExecutor(connection)
        latest = [node for node in executor.loader.graph.leaf_nodes() if node[0] == "storage"]
        try:
            executor.migrate([("storage", "0009_operational_records")])
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*) FROM pg_constraint "
                    "WHERE conname = 'cleanup_content_project_owner_fk'"
                )
                self.assertEqual(cursor.fetchone()[0], 0)

            MigrationExecutor(connection).migrate([("storage", "0010_operational_integrity")])
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT condeferrable, condeferred FROM pg_constraint "
                    "WHERE conname = 'cleanup_content_project_owner_fk'"
                )
                self.assertEqual(cursor.fetchone(), (True, True))
        finally:
            MigrationExecutor(connection).migrate(latest)
