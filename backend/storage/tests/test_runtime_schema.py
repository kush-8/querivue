import uuid
from datetime import timedelta

from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from storage.models import (
    Blob, Chat, ChatVisibility, ContentRecord, Dataset, DatasetAttempt,
    DatasetSnapshot, Intake, Message, Project, Run, RunSource, Upload,
)


DIGEST = bytes(range(32))


class RuntimeSchemaTests(TransactionTestCase):
    def project(self, marker=b"project"):
        return Project.objects.create(name=marker)

    def chat(self, project, marker=b"chat"):
        return Chat.objects.create(project=project, title=marker)

    def record(self, project, *, chat=None, dataset=None, run=None, kind="test", payload=b"record"):
        return ContentRecord.objects.create(
            project=project, chat=chat, dataset=dataset, run=run, kind=kind,
            schema_version=1, canonical_bytes=payload, digest=DIGEST,
        )

    def message(self, project, chat, record=None):
        return Message.objects.create(
            project=project, chat=chat,
            original_content=record or self.record(project, chat=chat, kind="message"),
            received_at=timezone.now(),
        )

    def intake(self, project, chat, message, *, cutoff=0, suffix="a"):
        return Intake.objects.create(
            project=project, chat=chat, message=message,
            submission_key=f"submission-{suffix}".encode(), submission_digest=DIGEST,
            received_cutoff=cutoff,
            original_input=self.record(project, chat=chat, kind="intake", payload=suffix.encode()),
            expires_at=timezone.now() + timedelta(minutes=10),
        )

    def run_kwargs(self, project, chat, intake, *, message=None, cutoff=None):
        return {
            "project": project, "chat": chat, "original_intake": intake,
            "original_message": message or intake.message,
            "basis_record": self.record(project, chat=chat, kind="basis"),
            "configuration_record": self.record(project, kind="configuration"),
            "budget_record": self.record(project, chat=chat, kind="budget"),
            "timer_record": self.record(project, chat=chat, kind="timer"),
            "cutoff": intake.received_cutoff if cutoff is None else cutoff,
            "active_deadline": timezone.now() + timedelta(minutes=5),
            "hard_deadline": timezone.now() + timedelta(minutes=10),
        }

    def graph(self, *, project=None, chat=None, suffix="a", cutoff=0):
        project = project or self.project(suffix.encode())
        chat = chat or self.chat(project, suffix.encode())
        with transaction.atomic():
            message = self.message(project, chat)
            intake = self.intake(project, chat, message, cutoff=cutoff, suffix=suffix)
            run = Run.objects.create(**self.run_kwargs(project, chat, intake))
            intake.entry_status = Intake.EntryStatus.ADMITTED
            intake.admitted_run = run
            intake.save(update_fields=("entry_status", "admitted_run"))
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        return project, chat, message, intake, run

    def published_graph(self, project, suffix="a"):
        blob = Blob.objects.create(
            project=project, storage_key=f"objects/{project.id}/{suffix}", byte_size=17,
            sha256=DIGEST, media_type="application/octet-stream", state=Blob.State.COMMITTED,
        )
        upload = Upload.objects.create(
            project=project, blob=blob, filename=b"source.csv", declared_length=17,
            received_length=17, actual_sha256=DIGEST, submission_key=f"upload-{suffix}".encode(),
        )
        dataset = Dataset.objects.create(project=project, upload=upload)
        settings = self.record(project, kind="settings")
        manifest = self.record(project, dataset=dataset, kind="manifest")
        catalog = self.record(project, dataset=dataset, kind="catalog")
        profile = self.record(project, dataset=dataset, kind="profile")
        attempt = DatasetAttempt.objects.create(
            project=project, dataset=dataset, ordinal=1, settings_record=settings,
            settings_digest=DIGEST, manifest_record=manifest, manifest_digest=DIGEST,
            owner_generation=1, owner_deadline=timezone.now() + timedelta(minutes=5),
        )
        snapshot = DatasetSnapshot.objects.create(
            project=project, dataset=dataset, attempt=attempt, prepared_blob=blob,
            catalog_record=catalog, catalog_digest=DIGEST, settings_record=settings,
            settings_digest=DIGEST, profile_record=profile, profile_digest=DIGEST,
            published_at=timezone.now(),
        )
        return dataset, snapshot

    def assert_rejected(self, write):
        with self.assertRaises(IntegrityError), transaction.atomic():
            write()
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    def test_valid_circular_graph_and_reply_intakes_share_run(self):
        project, chat, _, _, run = self.graph()
        for suffix in ("reply-1", "reply-2"):
            message = self.message(project, chat)
            intake = self.intake(project, chat, message, suffix=suffix)
            intake.entry_status = Intake.EntryStatus.ADMITTED
            intake.admitted_run = run
            intake.save(update_fields=("entry_status", "admitted_run"))
        self.assertEqual(run.admitted_intakes.count(), 3)

    def test_scoped_message_intake_visibility_and_content_run(self):
        project, chat, _, _, run = self.graph()
        other_project = self.project(b"other")
        other_chat = self.chat(project, b"other-chat")
        foreign_chat = self.chat(other_project, b"foreign-chat")
        other_record = self.record(project, chat=other_chat)
        foreign_record = self.record(other_project, chat=foreign_chat)

        for bad_record in (other_record, foreign_record):
            self.assert_rejected(lambda record=bad_record: Message.objects.create(
                project=project, chat=chat, original_content=record, received_at=timezone.now()
            ))
        message = self.message(project, chat)
        self.assert_rejected(lambda: Intake.objects.create(
            project=project, chat=chat, message=message, submission_key=b"bad-input",
            submission_digest=DIGEST, received_cutoff=0, original_input=other_record,
            expires_at=timezone.now() + timedelta(minutes=5),
        ))
        self.assert_rejected(lambda: Intake.objects.create(
            project=project, chat=chat, message=message, submission_key=b"foreign-input",
            submission_digest=DIGEST, received_cutoff=0, original_input=foreign_record,
            expires_at=timezone.now() + timedelta(minutes=5),
        ))
        self.assert_rejected(lambda: ChatVisibility.objects.create(
            project=project, chat=chat, sequence=0, event_kind="receipt",
            record=other_record, transition_id=uuid.uuid4(),
        ))
        self.assert_rejected(lambda: ChatVisibility.objects.create(
            project=project, chat=chat, sequence=1, event_kind="receipt",
            record=foreign_record, transition_id=uuid.uuid4(),
        ))
        self.assert_rejected(lambda: ContentRecord.objects.create(
            project=project, run=run, kind="invalid", schema_version=1,
            canonical_bytes=b"invalid", digest=DIGEST,
        ))
        self.assert_rejected(lambda: ContentRecord.objects.create(
            project=project, chat=other_chat, run=run, kind="wrong-chat", schema_version=1,
            canonical_bytes=b"invalid", digest=DIGEST,
        ))
        self.assert_rejected(lambda: ContentRecord.objects.create(
            project=other_project, chat=foreign_chat, run=run, kind="wrong-project", schema_version=1,
            canonical_bytes=b"invalid", digest=DIGEST,
        ))

    def test_run_origin_cutoff_admission_and_payload_scope(self):
        project, chat, message, intake, run = self.graph()
        wrong_message = self.message(project, chat)
        other_project = self.project(b"other-project")
        wrong_record = self.record(project, chat=self.chat(project, b"other"))
        self.assert_rejected(lambda: Run.objects.filter(pk=run.pk).update(original_message=wrong_message))
        self.assert_rejected(lambda: Run.objects.filter(pk=run.pk).update(cutoff=intake.received_cutoff + 1))
        self.assert_rejected(lambda: Run.objects.filter(pk=run.pk).update(basis_record=wrong_record))
        self.assert_rejected(lambda: Run.objects.filter(pk=run.pk).update(chat=wrong_record.chat))
        self.assert_rejected(lambda: Run.objects.filter(pk=run.pk).update(project=other_project))

        _, _, _, _, second_run = self.graph(project=project, chat=chat, suffix="second")
        self.assert_rejected(lambda: Intake.objects.filter(pk=intake.pk).update(admitted_run=second_run))
        self.assertEqual(Intake.objects.get(pk=intake.pk).admitted_run_id, run.id)
        self.assertEqual(Run.objects.get(pk=run.pk).original_message_id, message.id)

    def test_visibility_uniqueness_and_cutoff_survives_later_events(self):
        project, chat, _, intake, run = self.graph(cutoff=7)
        record = self.record(project, chat=chat, kind="visible")
        transition = uuid.uuid4()
        ChatVisibility.objects.create(
            project=project, chat=chat, sequence=8, event_kind="publication",
            record=record, transition_id=transition,
        )
        self.assert_rejected(lambda: ChatVisibility.objects.create(
            project=project, chat=chat, sequence=8, event_kind="receipt",
            record=record, transition_id=uuid.uuid4(),
        ))
        self.assert_rejected(lambda: ChatVisibility.objects.create(
            project=project, chat=chat, sequence=9, event_kind="publication",
            record=record, transition_id=transition,
        ))
        ChatVisibility.objects.create(
            project=project, chat=chat, sequence=9, event_kind="revocation",
            record=record, transition_id=transition,
        )
        run.refresh_from_db()
        intake.refresh_from_db()
        self.assertEqual((run.cutoff, intake.received_cutoff), (7, 7))

    def test_lease_release_preserves_generation_and_revocation_preserves_message(self):
        _, _, message, _, run = self.graph()
        original_content_id = message.original_content_id
        Run.objects.filter(pk=run.pk).update(lease_generation=4)
        Run.objects.filter(pk=run.pk).update(
            owner=uuid.uuid4(), lease_expires_at=timezone.now() + timedelta(minutes=1),
            lease_generation=5,
        )
        Run.objects.filter(pk=run.pk).update(owner=None, lease_expires_at=None)
        run.refresh_from_db()
        self.assertEqual(run.lease_generation, 5)
        self.assertIsNone(run.owner)
        self.assert_rejected(lambda: Run.objects.filter(pk=run.pk).update(
            owner=uuid.uuid4(), lease_expires_at=None, lease_generation=6
        ))
        Run.objects.filter(pk=run.pk).update(generated_content_revoked=True)
        message.refresh_from_db()
        self.assertEqual(message.original_content_id, original_content_id)

    def test_digest_expiry_counter_and_deadline_bounds(self):
        project, chat, message, _, run = self.graph()
        self.assert_rejected(lambda: Intake.objects.create(
            project=project, chat=chat, message=message, submission_key=b"short-digest",
            submission_digest=b"short", received_cutoff=0,
            original_input=self.record(project, chat=chat, kind="short-digest"),
            expires_at=timezone.now() + timedelta(minutes=5),
        ))
        self.assert_rejected(lambda: Intake.objects.create(
            project=project, chat=chat, message=message, submission_key=b"expired",
            submission_digest=DIGEST, received_cutoff=0,
            original_input=self.record(project, chat=chat, kind="expired"),
            expires_at=timezone.now() - timedelta(minutes=1),
        ))
        self.assert_rejected(lambda: Intake.objects.create(
            project=project, chat=chat, message=message, submission_key=b"negative-cutoff",
            submission_digest=DIGEST, received_cutoff=-1,
            original_input=self.record(project, chat=chat, kind="negative-cutoff"),
            expires_at=timezone.now() + timedelta(minutes=5),
        ))
        self.assert_rejected(lambda: Run.objects.filter(pk=run.pk).update(
            hard_deadline=run.active_deadline - timedelta(seconds=1)
        ))

    def test_run_sources_enforce_snapshot_and_uniqueness_and_allow_sourcefree(self):
        project, chat, _, _, run = self.graph()
        dataset_a, snapshot_a = self.published_graph(project, "a")
        dataset_b, snapshot_b = self.published_graph(project, "b")
        self.assertEqual(run.sources.count(), 0)
        RunSource.objects.create(
            project=project, chat=chat, run=run, dataset=dataset_a, snapshot=snapshot_a, ordinal=0
        )
        self.assert_rejected(lambda: RunSource.objects.create(
            project=project, chat=chat, run=run, dataset=dataset_a, snapshot=snapshot_b, ordinal=1
        ))
        self.assert_rejected(lambda: RunSource.objects.create(
            project=project, chat=chat, run=run, dataset=dataset_a, snapshot=snapshot_a, ordinal=1
        ))
        self.assert_rejected(lambda: RunSource.objects.create(
            project=project, chat=chat, run=run, dataset=dataset_b, snapshot=snapshot_b, ordinal=0
        ))

    def test_runtime_integrity_migration_reverses_reapplies_and_catalog(self):
        expected = {
            "message_original_content_owner_fk", "intake_admitted_run_owner_fk",
            "run_origin_intake_message_cutoff_fk", "run_origin_admission_reciprocal_fk",
            "content_run_owner_fk", "visibility_record_owner_fk",
            "run_source_snapshot_owner_fk", "intake_submission_digest_32_bytes",
        }
        with connection.cursor() as cursor:
            cursor.execute("SELECT conname FROM pg_constraint WHERE connamespace = current_schema()::regnamespace")
            installed = {row[0] for row in cursor.fetchall()}
        self.assertTrue(expected <= installed, expected - installed)

        executor = MigrationExecutor(connection)
        latest = [node for node in executor.loader.graph.leaf_nodes() if node[0] == "storage"]
        try:
            executor.migrate([("storage", "0003_runtime_schema")])
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM pg_constraint WHERE conname = 'content_run_owner_fk'")
                self.assertEqual(cursor.fetchone()[0], 0)
            executor = MigrationExecutor(connection)
            executor.migrate([("storage", "0004_runtime_integrity")])
            with connection.cursor() as cursor:
                cursor.execute("SELECT condeferrable, condeferred FROM pg_constraint WHERE conname = 'content_run_owner_fk'")
                self.assertEqual(cursor.fetchone(), (True, True))
        finally:
            MigrationExecutor(connection).migrate(latest)
