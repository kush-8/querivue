from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from uuid import uuid4

from django.db import close_old_connections, connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from storage.intake_admission import (IntakeAdmissionError, admit_new_run, claim_admitted_run,
                                      lock_operator_guard, record_intake_receipt)
from storage.models import (Chat, ContentRecord, Intake, IntakeAdmissionEvidence,
                            OperatorGuard, Project, Run, RunBudgetSnapshot, RunSource)
from storage.tests import test_runtime_schema


class IntakeAdmissionStorageTests(TransactionTestCase):
    def setUp(self):
        OperatorGuard.objects.get_or_create(pk=1)

    def test_operator_guard_is_seeded_and_requires_transaction(self):
        self.assertEqual(list(OperatorGuard.objects.values_list("pk", flat=True)), [1])
        with self.assertRaises(ValueError):
            lock_operator_guard()
        with transaction.atomic():
            self.assertEqual(lock_operator_guard().pk, 1)

    def test_receipt_fence_is_durable_and_scoped_to_intake(self):
        fixture = test_runtime_schema.RuntimeSchemaTests()
        project, chat, _, intake, _ = fixture.graph()
        record = fixture.record(project, chat=chat, kind="intake_receipt")
        evidence = IntakeAdmissionEvidence.objects.create(
            intake=intake, project=project, chat=chat, receipt_record=record,
            owner=uuid4(), generation=1, attempt=1,
            lease_expires_at=timezone.now() + timedelta(minutes=2),
        )
        evidence.refresh_from_db()
        self.assertEqual(evidence.receipt_record_id, record.id)
        self.assertEqual(evidence.intake_id, intake.id)
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class IntakeAdmissionServiceTests(TransactionTestCase):
    def setUp(self):
        from querivue_agent.codec import canonical_bytes
        from querivue_agent.config import RunConfig, load_config

        OperatorGuard.objects.get_or_create(pk=1)
        self.project = Project.objects.create(name=b"admission")
        self.chat = Chat.objects.create(project=self.project, title=b"chat")
        sample = Path(__file__).parents[3] / "agent" / "config" / "development.toml"
        payload = load_config(sample, {}).model_dump(mode="json")
        payload["operational"] = dict(coordinator_lease_seconds=30, heartbeat_seconds=5,
            db_busy_timeout_ms=1000, operator_concurrent_runs=1, project_concurrent_runs=1,
            operator_intakes_per_hour=1, project_intakes_per_hour=1,
            concurrent_assessments=1, entry_wait_seconds=30, analytical_wait_seconds=30,
            unadmitted_upload_retention_seconds=60)
        self.config = RunConfig.model_validate(payload)
        raw = canonical_bytes(self.config.model_dump(mode="json"))
        self.configuration = ContentRecord.objects.create(project=self.project, kind="configuration",
            schema_version=1, canonical_bytes=raw, digest=sha256(raw).digest())

    def receipt(self, key="first", question="question", dataset_ids=()):
        from querivue_agent.codec import canonical_bytes
        from querivue_agent.contracts.entry import EntryInput

        entry = EntryInput(project_id=str(self.project.id), chat_id=str(self.chat.id),
            question=question, eligible_dataset_ids=[str(value) for value in dataset_ids])
        return record_intake_receipt(project_id=self.project.id, chat_id=self.chat.id,
            entry_input_bytes=canonical_bytes(dict(entry)), submission_key=key,
            intake_id=uuid4(), owner=uuid4(), generation=1, attempt=1,
            expires_at=timezone.now() + timedelta(minutes=5),
            configuration_record_id=self.configuration.id)

    def test_duplicate_exact_receipt_and_changed_payload(self):
        first = self.receipt()
        self.assertEqual(self.receipt().id, first.id)
        self.assertEqual(Intake.objects.count(), 1)
        with self.assertRaises(IntakeAdmissionError):
            self.receipt(question="changed")
        self.assertEqual(Intake.objects.count(), 1)

    def test_rolling_hour_boundary(self):
        first = self.receipt()
        with self.assertRaises(IntakeAdmissionError):
            self.receipt(key="second")
        Intake.objects.filter(submission_key=b"first").update(
            created_at=timezone.now() - timedelta(minutes=61))
        self.assertIsNotNone(self.receipt(key="second"))

    def test_concurrent_final_intake_slot(self):
        gate = Barrier(2)

        def submit(index):
            close_old_connections()
            gate.wait()
            try:
                return self.receipt(key=f"parallel-{index}").id
            except IntakeAdmissionError:
                return None
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(submit, (1, 2)))
        self.assertEqual(sum(value is not None for value in outcomes), 1)
        self.assertEqual(Intake.objects.count(), 1)

    def admission_args(self, dataset_ids=()):
        from querivue_agent.codec import canonical_bytes, decode_record, record_digest
        from querivue_agent.contracts.budgets import BudgetSnapshot, BudgetCounters, CounterSnapshot, MoneySnapshot
        from querivue_agent.contracts.entry import EntryAccept
        from querivue_agent.contracts.records import IntakeAdmission, IntakeReceipt, NewRunTarget

        receipt_record = self.receipt(dataset_ids=dataset_ids)
        receipt = decode_record(bytes(receipt_record.canonical_bytes), IntakeReceipt)
        run_id = uuid4()
        admission = IntakeAdmission(admission_id=str(uuid4()), intake_id=receipt.intake_id,
            submission_hash=receipt.original_hash, scope=receipt.input.scope,
            assessment=EntryAccept(disposition="accept", policy_reason="relevant", explanation="accepted"),
            context_hash=sha256(b"{}").hexdigest(),
            configuration_hash=record_digest("configuration", 1, self.config.model_dump(mode="json")),
            policy_version="v1", target=NewRunTarget(kind="new_run", run_id=str(run_id)),
            fence=receipt.fence, accepted_at=timezone.now().isoformat(), question=receipt.input.question)
        admission_bytes = canonical_bytes(dict(admission))
        admission_record = ContentRecord.objects.create(project=self.project, chat=self.chat,
            kind="intake_admission", schema_version=1, canonical_bytes=admission_bytes,
            digest=sha256(admission_bytes).digest())
        context = ContentRecord.objects.create(project=self.project, chat=self.chat, kind="context",
            schema_version=1, canonical_bytes=b"{}", digest=sha256(b"{}").digest())
        counts = {name: CounterSnapshot(limit=1, used=0, reserved=0, unknown_reserved=0)
                  for name in BudgetCounters.model_fields}
        budget = BudgetSnapshot(scope=receipt.input.scope.model_copy(update={"run_id": str(run_id)}),
            revision=0, counters=BudgetCounters(**counts),
            cost=MoneySnapshot(limit="0", used="0", reserved="0", unknown_reserved="0", currency="USD"),
            protected_reserves=[])
        budget_bytes = canonical_bytes(dict(budget))
        kwargs = dict(intake_id=receipt.intake_id, admission_record_id=admission_record.id,
            configuration_record_id=self.configuration.id, context_record_id=context.id,
            budget_bytes=budget_bytes)
        return run_id, kwargs

    def published_source(self):
        from storage.models import Dataset, DatasetAttempt
        from storage.r2 import ObjectRef

        dataset, snapshot = test_runtime_schema.RuntimeSchemaTests().published_graph(self.project)
        blob = snapshot.prepared_blob
        blob.storage_key = ObjectRef.object(self.project.id, blob.id).key
        blob.save(update_fields=("storage_key",))
        digest = sha256(b"{}").digest()
        for name in ("catalog", "settings", "profile"):
            record = getattr(snapshot, f"{name}_record")
            record.canonical_bytes = b"{}"
            record.digest = digest
            record.save(update_fields=("canonical_bytes", "digest"))
            setattr(snapshot, f"{name}_digest", digest)
        snapshot.save(update_fields=("catalog_digest", "settings_digest", "profile_digest"))
        attempt = snapshot.attempt
        attempt.settings_digest = digest
        manifest = attempt.manifest_record
        manifest.canonical_bytes = b"{}"
        manifest.digest = digest
        manifest.save(update_fields=("canonical_bytes", "digest"))
        attempt.manifest_digest = digest
        attempt.lifecycle = DatasetAttempt.Lifecycle.SUCCEEDED
        attempt.save(update_fields=("settings_digest", "manifest_digest", "lifecycle"))
        dataset.current_attempt = attempt
        dataset.ready_snapshot = snapshot
        dataset.status = Dataset.Status.READY
        dataset.preparation_phase = Dataset.PreparationPhase.PUBLISHED
        dataset.save(update_fields=("current_attempt", "ready_snapshot", "status", "preparation_phase"))
        return dataset

    def test_ready_source_freezes_exact_snapshot(self):
        dataset = self.published_source()
        run_id, kwargs = self.admission_args((dataset.id,))
        admit_new_run(**kwargs)
        self.assertEqual(list(RunSource.objects.filter(run_id=run_id).values_list(
            "dataset_id", "snapshot_id")), [(dataset.id, dataset.ready_snapshot_id)])

    def test_revoked_source_rolls_back_run_and_budget(self):
        dataset = self.published_source()
        _, kwargs = self.admission_args((dataset.id,))
        dataset.lifecycle = dataset.Lifecycle.DELETING
        dataset.save(update_fields=("lifecycle",))
        with self.assertRaises(IntakeAdmissionError):
            admit_new_run(**kwargs)
        self.assertEqual(Run.objects.count(), 0)
        self.assertEqual(RunBudgetSnapshot.objects.count(), 0)

    def test_new_run_source_free_admission_and_exact_replay(self):
        run_id, kwargs = self.admission_args()
        first = admit_new_run(**kwargs)
        self.assertEqual(admit_new_run(**kwargs).id, first.id)
        self.assertEqual(Run.objects.count(), 1)
        self.assertEqual(RunBudgetSnapshot.objects.count(), 1)
        self.assertEqual(Run.objects.get().cutoff, 0)
        owner = uuid4()
        claim = claim_admitted_run(run_id=run_id, owner=owner, expected_revision=0)
        self.assertEqual(claim_admitted_run(run_id=run_id, owner=owner, expected_revision=0), claim)
        self.assertEqual(claim.generation, 1)
        self.assertEqual(Run.objects.get().status, Run.Status.RUNNING)
        with self.assertRaises(IntakeAdmissionError):
            claim_admitted_run(run_id=run_id, owner=uuid4(), expected_revision=0)
