from datetime import timedelta

from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from storage.models import (
    AcceptedReply, Action, ActionAttempt, ActionOutcome, BudgetReservation,
    BudgetSettlement, Chat, ClarificationWait, ContentRecord, Draft,
    ExecutionOperation, ExecutionOutcome, FinalCandidate, Intake,
    LogicalInvocation, Message, ModelCompletion, OperationIncarnation,
    PhysicalRequest, ProgressApplication, Project, Publication,
    RetirementRecord, Review, Run, RunBudgetSnapshot, Task,
)


DIGEST = bytes(range(32))
OTHER_DIGEST = bytes(reversed(range(32)))


class LedgerSchemaTests(TransactionTestCase):
    def project(self):
        return Project.objects.create(name=b"project")

    def chat(self, project):
        return Chat.objects.create(project=project, title=b"chat")

    def record(self, project, chat, *, run=None, kind="test", payload=b"record"):
        return ContentRecord.objects.create(
            project=project, chat=chat, run=run, kind=kind, schema_version=1,
            canonical_bytes=payload, digest=DIGEST,
        )

    def message(self, project, chat, suffix="message"):
        return Message.objects.create(
            project=project, chat=chat,
            original_content=self.record(project, chat, kind="message", payload=suffix.encode()),
            received_at=timezone.now(),
        )

    def intake(self, project, chat, message, suffix):
        return Intake.objects.create(
            project=project, chat=chat, message=message,
            submission_key=f"submission-{suffix}".encode(), submission_digest=DIGEST,
            received_cutoff=0,
            original_input=self.record(project, chat, kind="intake", payload=suffix.encode()),
            expires_at=timezone.now() + timedelta(hours=1),
        )

    def run_graph(self, *, project=None, chat=None, suffix="a"):
        project = project or self.project()
        chat = chat or self.chat(project)
        with transaction.atomic():
            message = self.message(project, chat, suffix)
            intake = self.intake(project, chat, message, suffix)
            run = Run.objects.create(
                project=project, chat=chat, original_intake=intake, original_message=message,
                basis_record=self.record(project, chat, kind="basis", payload=suffix.encode()),
                configuration_record=ContentRecord.objects.create(
                    project=project, kind="configuration", schema_version=1,
                    canonical_bytes=suffix.encode(), digest=DIGEST,
                ),
                budget_record=self.record(project, chat, kind="budget", payload=suffix.encode()),
                timer_record=self.record(project, chat, kind="timer", payload=suffix.encode()),
                cutoff=0, active_deadline=timezone.now() + timedelta(minutes=30),
                hard_deadline=timezone.now() + timedelta(hours=1),
            )
            intake.entry_status = "admitted"
            intake.admitted_run = run
            intake.save(update_fields=("entry_status", "admitted_run"))
            self.force_constraints()
        return project, chat, message, intake, run

    def execution_graph(self, run, *, ordinal=1):
        task = Task.objects.create(
            project=run.project, chat=run.chat, run=run, type="analysis", ordinal=ordinal,
        )
        action = Action.objects.create(
            project=run.project, chat=run.chat, run=run, task=task,
            type="sql", ordinal=1,
        )
        attempt = ActionAttempt.objects.create(
            project=run.project, chat=run.chat, run=run, task=task, action=action,
            attempt=1, execution_generation=1,
            record=self.record(run.project, run.chat, run=run, kind="attempt"),
        )
        return task, action, attempt

    def invocation(self, run, *, role="answer", key=b"logical"):
        return LogicalInvocation.objects.create(
            project=run.project, chat=run.chat, run=run, role=role,
            invocation_key=key,
            canonical_request=self.record(run.project, run.chat, run=run, kind="request"),
            request_digest=DIGEST,
        )

    def physical(self, invocation, *, ordinal=1, key=b"physical"):
        return PhysicalRequest.objects.create(
            project=invocation.project, chat=invocation.chat, run=invocation.run,
            invocation=invocation, physical_ordinal=ordinal, request_key=key,
            request_hash=DIGEST,
            request_record=self.record(
                invocation.project, invocation.chat, run=invocation.run, kind="physical-request"
            ),
        )

    def force_constraints(self):
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    def assert_rejected(self, write, constraint=None):
        with self.assertRaises(IntegrityError) as raised, transaction.atomic():
            write()
            self.force_constraints()
        if constraint is not None:
            self.assertEqual(raised.exception.__cause__.diag.constraint_name, constraint)

    def test_valid_execution_and_inference_graph(self):
        _, _, _, _, run = self.run_graph()
        _, _, attempt = self.execution_graph(run)
        ActionOutcome.objects.create(
            project=run.project, chat=run.chat, run=run, attempt=attempt,
            canonical_outcome=self.record(run.project, run.chat, run=run, kind="action-outcome"),
        )
        invocation = self.invocation(run)
        physical = self.physical(invocation)
        ModelCompletion.objects.create(
            project=run.project, chat=run.chat, run=run, invocation=invocation,
            physical_request=physical,
            content_record=self.record(run.project, run.chat, run=run, kind="completion"),
            status="completed", recorded_at=timezone.now(),
        )
        operation = ExecutionOperation.objects.create(
            project=run.project, chat=run.chat, run=run, action_attempt=attempt,
            invocation_key=b"operation", request_hash=DIGEST,
            request_record=self.record(run.project, run.chat, run=run, kind="operation-request"),
            deadline=timezone.now() + timedelta(minutes=5), kind="sql_query",
        )
        incarnation = OperationIncarnation.objects.create(
            project=run.project, chat=run.chat, run=run, operation=operation,
            ordinal=1, execution_generation=1,
            canonical_record=self.record(run.project, run.chat, run=run, kind="incarnation"),
            status="running",
        )
        ExecutionOutcome.objects.create(
            project=run.project, chat=run.chat, run=run, incarnation=incarnation,
            canonical_payload=self.record(run.project, run.chat, run=run, kind="execution-outcome"),
            status="succeeded", completed_at=timezone.now(),
        )
        RetirementRecord.objects.create(
            project=run.project, chat=run.chat, run=run, incarnation=incarnation,
            canonical_proof=self.record(run.project, run.chat, run=run, kind="retirement"),
            confirmed_at=timezone.now(),
        )
        self.force_constraints()

    def test_cross_run_and_wrong_attempt_bindings_are_rejected(self):
        project, chat, _, _, first = self.run_graph(suffix="first")
        _, _, _, _, second = self.run_graph(project=project, chat=chat, suffix="second")
        _, _, first_attempt = self.execution_graph(first)
        _, _, second_attempt = self.execution_graph(second)
        first_record = self.record(project, chat, run=first, kind="request")

        self.assert_rejected(lambda: ExecutionOperation.objects.create(
            project=project, chat=chat, run=first, action_attempt=second_attempt,
            invocation_key=b"wrong-attempt", request_hash=DIGEST, request_record=first_record,
            deadline=timezone.now() + timedelta(minutes=5), kind="sql_query",
        ), "operation_attempt_owner_fk")
        operation = ExecutionOperation.objects.create(
            project=project, chat=chat, run=first, action_attempt=first_attempt,
            invocation_key=b"right-attempt", request_hash=DIGEST, request_record=first_record,
            deadline=timezone.now() + timedelta(minutes=5), kind="sql_query",
        )
        self.assert_rejected(lambda: OperationIncarnation.objects.create(
            project=project, chat=chat, run=second, operation=operation,
            ordinal=1, execution_generation=1,
            canonical_record=self.record(project, chat, run=second, kind="wrong-incarnation"),
            status="running",
        ), "incarnation_operation_owner_fk")

    def test_invocation_and_physical_identities_are_distinct_and_exact(self):
        project, chat, _, _, run = self.run_graph()
        invocation = self.invocation(run)
        physical = self.physical(invocation)
        self.assert_rejected(
            lambda: self.physical(invocation, ordinal=1, key=b"other-key"),
            "physical_invocation_ordinal_unique",
        )
        self.assert_rejected(
            lambda: self.physical(invocation, ordinal=2, key=b"physical"),
            "physical_invocation_key_unique",
        )

        other = self.invocation(run, key=b"other-invocation")
        other_physical = self.physical(other, key=b"other-physical")
        self.assert_rejected(lambda: ModelCompletion.objects.create(
            project=project, chat=chat, run=run, invocation=invocation,
            physical_request=other_physical, status="unknown", recorded_at=timezone.now(),
        ), "completion_physical_invocation_fk")
        ModelCompletion.objects.create(
            project=project, chat=chat, run=run, invocation=invocation,
            physical_request=physical, status="unknown", recorded_at=timezone.now(),
        )

    def test_intake_scopes_enforce_xor_and_exact_owner(self):
        project, chat, _, intake, run = self.run_graph()
        other_message = self.message(project, chat, "other-intake")
        other_intake = self.intake(project, chat, other_message, "other-intake")
        request = self.record(project, chat, kind="entry-request")
        invocation = LogicalInvocation.objects.create(
            project=project, chat=chat, intake=intake, role="entry",
            invocation_key=b"entry", canonical_request=request, request_digest=DIGEST,
        )
        self.assert_rejected(lambda: LogicalInvocation.objects.create(
            project=project, chat=chat, role="entry", invocation_key=b"neither",
            canonical_request=request, request_digest=DIGEST,
        ), "logical_exactly_one_scope")
        self.assert_rejected(lambda: LogicalInvocation.objects.create(
            project=project, chat=chat, run=run, intake=intake, role="entry",
            invocation_key=b"both", canonical_request=request, request_digest=DIGEST,
        ), "logical_exactly_one_scope")

        physical = PhysicalRequest.objects.create(
            project=project, chat=chat, intake=intake, invocation=invocation,
            physical_ordinal=1, request_key=b"entry-physical", request_hash=DIGEST,
            request_record=self.record(project, chat, kind="entry-physical"),
        )
        self.assert_rejected(lambda: PhysicalRequest.objects.create(
            project=project, chat=chat, intake=other_intake, invocation=invocation,
            physical_ordinal=2, request_key=b"wrong-intake", request_hash=DIGEST,
            request_record=self.record(project, chat, kind="wrong-intake-physical"),
        ), "physical_invocation_intake_fk")
        self.assert_rejected(lambda: PhysicalRequest.objects.create(
            project=project, chat=chat, invocation=invocation,
            physical_ordinal=3, request_key=b"no-scope", request_hash=DIGEST,
            request_record=self.record(project, chat, kind="no-scope-physical"),
        ), "physical_exactly_one_scope")
        self.assert_rejected(lambda: PhysicalRequest.objects.create(
            project=project, chat=chat, run=run, intake=intake, invocation=invocation,
            physical_ordinal=4, request_key=b"both-scopes", request_hash=DIGEST,
            request_record=self.record(project, chat, run=run, kind="both-scope-physical"),
        ), "physical_exactly_one_scope")
        ModelCompletion.objects.create(
            project=project, chat=chat, intake=intake, invocation=invocation,
            physical_request=physical, status="unknown", recorded_at=timezone.now(),
        )

        reservation = BudgetReservation.objects.create(
            project=project, chat=chat, intake=intake, reservation_key=b"entry-budget",
            canonical_record=self.record(project, chat, kind="entry-budget"),
            created_at=timezone.now(), expires_at=timezone.now() + timedelta(minutes=5),
        )
        BudgetSettlement.objects.create(
            project=project, chat=chat, intake=intake, reservation=reservation,
            settlement_key=b"entry-settlement", ordinal=1,
            canonical_record=self.record(project, chat, kind="entry-settlement"),
            recorded_at=timezone.now(),
        )
        self.assert_rejected(lambda: BudgetSettlement.objects.create(
            project=project, chat=chat, intake=other_intake, reservation=reservation,
            settlement_key=b"wrong-owner", ordinal=2,
            canonical_record=self.record(project, chat, kind="wrong-owner-settlement"),
            recorded_at=timezone.now(),
        ), "settlement_reservation_intake_fk")
        self.assert_rejected(lambda: BudgetReservation.objects.create(
            project=project, chat=chat, reservation_key=b"no-budget-scope",
            canonical_record=self.record(project, chat, kind="no-budget-scope"),
            created_at=timezone.now(), expires_at=timezone.now() + timedelta(minutes=5),
        ), "reservation_exactly_one_scope")

    def test_review_binding_direct_and_operational_publications(self):
        project, chat, _, _, reviewed_run = self.run_graph(suffix="reviewed")
        _, _, attempt = self.execution_graph(reviewed_run)
        invocation = self.invocation(reviewed_run)
        policy = b"render-v1"
        draft = Draft.objects.create(
            project=project, chat=chat, run=reviewed_run, action_attempt=attempt,
            originating_invocation=invocation,
            content_record=self.record(project, chat, run=reviewed_run, kind="draft"),
            content_hash=DIGEST, input_packet_hash=OTHER_DIGEST,
            source_input_hash=DIGEST, rendering_policy=policy, completeness="complete",
        )
        self.assert_rejected(lambda: Review.objects.create(
            project=project, chat=chat, run=reviewed_run, draft=draft, review_pass=1,
            verdict="approved",
            canonical_assessment=self.record(project, chat, run=reviewed_run, kind="bad-review"),
            draft_content_hash=OTHER_DIGEST, draft_input_packet_hash=OTHER_DIGEST,
            rendering_policy=policy, deadline=timezone.now() + timedelta(minutes=5),
        ), "review_draft_binding_fk")
        review = Review.objects.create(
            project=project, chat=chat, run=reviewed_run, draft=draft, review_pass=1,
            verdict="approved",
            canonical_assessment=self.record(project, chat, run=reviewed_run, kind="review"),
            draft_content_hash=DIGEST, draft_input_packet_hash=OTHER_DIGEST,
            rendering_policy=policy, deadline=timezone.now() + timedelta(minutes=5),
        )
        self.assert_rejected(lambda: FinalCandidate.objects.create(
            project=project, chat=chat, run=reviewed_run, kind="reviewed",
            canonical_record=self.record(project, chat, run=reviewed_run, kind="null-approval"),
            originating_invocation=invocation, content_hash=DIGEST,
            source_input_hash=OTHER_DIGEST, rendering_policy=policy,
            valid_until=timezone.now() + timedelta(minutes=10), completeness="complete",
            draft=draft, review=review, approval_verdict=None,
        ), "candidate_kind_binding_valid")
        candidate = FinalCandidate.objects.create(
            project=project, chat=chat, run=reviewed_run, kind="reviewed",
            canonical_record=self.record(project, chat, run=reviewed_run, kind="candidate"),
            originating_invocation=invocation, content_hash=DIGEST,
            source_input_hash=OTHER_DIGEST, rendering_policy=policy,
            valid_until=timezone.now() + timedelta(minutes=10), completeness="complete",
            draft=draft, review=review, approval_verdict="approved",
        )
        other_review = Review.objects.create(
            project=project, chat=chat, run=reviewed_run, draft=draft, review_pass=2,
            verdict="approved",
            canonical_assessment=self.record(project, chat, run=reviewed_run, kind="other-review"),
            draft_content_hash=DIGEST, draft_input_packet_hash=OTHER_DIGEST,
            rendering_policy=policy, deadline=timezone.now() + timedelta(minutes=5),
        )
        self.assert_rejected(lambda: Publication.objects.create(
            project=project, chat=chat, run=reviewed_run, terminal_kind="reviewed",
            canonical_result_record=self.record(
                project, chat, run=reviewed_run, kind="wrong-publication-review"
            ),
            candidate=candidate, review=other_review, published_at=timezone.now(),
        ), "publication_candidate_review_fk")
        Publication.objects.create(
            project=project, chat=chat, run=reviewed_run, terminal_kind="reviewed",
            canonical_result_record=self.record(project, chat, run=reviewed_run, kind="result"),
            candidate=candidate, review=review, published_at=timezone.now(),
        )

        _, _, _, _, direct_run = self.run_graph(project=project, chat=chat, suffix="direct")
        direct_invocation = self.invocation(direct_run, key=b"direct")
        direct = FinalCandidate.objects.create(
            project=project, chat=chat, run=direct_run, kind="direct",
            canonical_record=self.record(project, chat, run=direct_run, kind="direct-candidate"),
            originating_invocation=direct_invocation, content_hash=DIGEST,
            source_input_hash=OTHER_DIGEST, rendering_policy=policy,
            valid_until=timezone.now() + timedelta(minutes=10), completeness="complete",
        )
        Publication.objects.create(
            project=project, chat=chat, run=direct_run, terminal_kind="direct",
            canonical_result_record=self.record(project, chat, run=direct_run, kind="direct-result"),
            candidate=direct, published_at=timezone.now(),
        )
        _, _, _, _, notice_run = self.run_graph(project=project, chat=chat, suffix="notice")
        Publication.objects.create(
            project=project, chat=chat, run=notice_run, terminal_kind="operational_notice",
            canonical_result_record=self.record(project, chat, run=notice_run, kind="notice"),
            published_at=timezone.now(),
        )
        self.force_constraints()

    def test_accepted_reply_requires_actual_intake_message_and_admitted_run(self):
        project, chat, _, _, run = self.run_graph()
        _, _, attempt = self.execution_graph(run)
        wait = ClarificationWait.objects.create(
            project=project, chat=chat, run=run, action_attempt=attempt,
            question_record=self.record(project, chat, run=run, kind="question"), slot=1,
            created_at=timezone.now(), expires_at=timezone.now() + timedelta(minutes=5),
            run_deadline=timezone.now() + timedelta(minutes=10),
        )
        reply_message = self.message(project, chat, "reply")
        reply_intake = self.intake(project, chat, reply_message, "reply")
        reply_intake.entry_status = "admitted"
        reply_intake.admitted_run = run
        reply_intake.save(update_fields=("entry_status", "admitted_run"))
        wrong_message = self.message(project, chat, "wrong")
        self.assert_rejected(lambda: AcceptedReply.objects.create(
            project=project, chat=chat, run=run, wait=wait, intake=reply_intake,
            message=wrong_message,
            reply_record=self.record(project, chat, run=run, kind="wrong-reply"),
            accepted_at=timezone.now(),
        ), "reply_intake_message_fk")
        AcceptedReply.objects.create(
            project=project, chat=chat, run=run, wait=wait, intake=reply_intake,
            message=reply_message,
            reply_record=self.record(project, chat, run=run, kind="reply"),
            accepted_at=timezone.now(),
        )

    def test_accounting_scope_append_identities_and_progress_uniqueness(self):
        project, chat, _, intake, run = self.run_graph()
        run_record = self.record(project, chat, run=run, kind="budget-reservation")
        reservation = BudgetReservation.objects.create(
            project=project, chat=chat, run=run, reservation_key=b"reservation",
            canonical_record=run_record, created_at=timezone.now(),
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        settlement_record = self.record(project, chat, run=run, kind="settlement")
        BudgetSettlement.objects.create(
            project=project, chat=chat, run=run, reservation=reservation,
            settlement_key=b"settlement", ordinal=1, canonical_record=settlement_record,
            recorded_at=timezone.now(),
        )
        self.assert_rejected(lambda: BudgetSettlement.objects.create(
            project=project, chat=chat, run=run, reservation=reservation,
            settlement_key=b"other", ordinal=1, canonical_record=settlement_record,
            recorded_at=timezone.now(),
        ), "settlement_reservation_ordinal_unique")
        self.assert_rejected(lambda: BudgetReservation.objects.create(
            project=project, chat=chat, run=run, intake=intake,
            reservation_key=b"both", canonical_record=run_record,
            created_at=timezone.now(), expires_at=timezone.now() + timedelta(minutes=5),
        ), "reservation_exactly_one_scope")
        RunBudgetSnapshot.objects.create(
            project=project, chat=chat, run=run, revision=1,
            canonical_record=self.record(project, chat, run=run, kind="snapshot"),
        )
        ProgressApplication.objects.create(
            project=project, chat=chat, run=run, cycle=1,
            canonical_progress=self.record(project, chat, run=run, kind="progress"),
        )
        self.assert_rejected(lambda: ProgressApplication.objects.create(
            project=project, chat=chat, run=run, cycle=1,
            canonical_progress=self.record(project, chat, run=run, kind="duplicate-progress"),
        ), "progress_run_cycle_unique")

    def test_ledger_integrity_migration_reverses_and_reapplies(self):
        executor = MigrationExecutor(connection)
        latest = [node for node in executor.loader.graph.leaf_nodes() if node[0] == "storage"]
        try:
            executor.migrate([("storage", "0005_ledger_records")])
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*) FROM pg_constraint WHERE conname = 'candidate_review_exact_fk'"
                )
                self.assertEqual(cursor.fetchone()[0], 0)
            MigrationExecutor(connection).migrate([("storage", "0006_ledger_integrity")])
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*) FROM pg_constraint WHERE conname = 'candidate_review_exact_fk'"
                )
                self.assertEqual(cursor.fetchone()[0], 1)
        finally:
            MigrationExecutor(connection).migrate(latest)
