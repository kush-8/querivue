from datetime import timedelta

from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from storage.models import (
    Action,
    ActionAttempt,
    Chat,
    ClarificationWait,
    ContentRecord,
    FinalCandidate,
    Intake,
    LogicalInvocation,
    Message,
    Project,
    Run,
    Task,
)


DIGEST = bytes(range(32))


class RunPointerTests(TransactionTestCase):
    def record(self, project, chat=None, *, run=None, kind="test", payload=b"record"):
        return ContentRecord.objects.create(
            project=project,
            chat=chat,
            run=run,
            kind=kind,
            schema_version=1,
            canonical_bytes=payload,
            digest=DIGEST,
        )

    def run_graph(self, *, project=None, chat=None, suffix="a"):
        project = project or Project.objects.create(name=f"project-{suffix}".encode())
        chat = chat or Chat.objects.create(project=project, title=f"chat-{suffix}".encode())
        with transaction.atomic():
            message = Message.objects.create(
                project=project,
                chat=chat,
                original_content=self.record(
                    project, chat, kind="message", payload=f"message-{suffix}".encode()
                ),
                received_at=timezone.now(),
            )
            intake = Intake.objects.create(
                project=project,
                chat=chat,
                message=message,
                submission_key=f"submission-{suffix}".encode(),
                submission_digest=DIGEST,
                received_cutoff=0,
                original_input=self.record(
                    project, chat, kind="intake", payload=f"intake-{suffix}".encode()
                ),
                expires_at=timezone.now() + timedelta(hours=1),
            )
            run = Run.objects.create(
                project=project,
                chat=chat,
                original_intake=intake,
                original_message=message,
                basis_record=self.record(
                    project, chat, kind="basis", payload=f"basis-{suffix}".encode()
                ),
                configuration_record=self.record(
                    project, kind="configuration", payload=f"configuration-{suffix}".encode()
                ),
                budget_record=self.record(
                    project, chat, kind="budget", payload=f"budget-{suffix}".encode()
                ),
                timer_record=self.record(
                    project, chat, kind="timer", payload=f"timer-{suffix}".encode()
                ),
                cutoff=0,
                active_deadline=timezone.now() + timedelta(minutes=30),
                hard_deadline=timezone.now() + timedelta(hours=1),
            )
            intake.entry_status = Intake.EntryStatus.ADMITTED
            intake.admitted_run = run
            intake.save(update_fields=("entry_status", "admitted_run"))
            self.force_constraints()
        return project, chat, run

    def targets(self, run, ordinal):
        task = Task.objects.create(
            project=run.project,
            chat=run.chat,
            run=run,
            type="analysis",
            ordinal=ordinal,
        )
        action = Action.objects.create(
            project=run.project,
            chat=run.chat,
            run=run,
            task=task,
            type="sql",
            ordinal=1,
        )
        attempt = ActionAttempt.objects.create(
            project=run.project,
            chat=run.chat,
            run=run,
            task=task,
            action=action,
            attempt=1,
            execution_generation=1,
            record=self.record(run.project, run.chat, run=run, kind=f"attempt-{ordinal}"),
        )
        invocation = LogicalInvocation.objects.create(
            project=run.project,
            chat=run.chat,
            run=run,
            role="answer",
            invocation_key=f"invocation-{ordinal}".encode(),
            canonical_request=self.record(
                run.project, run.chat, run=run, kind=f"request-{ordinal}"
            ),
            request_digest=DIGEST,
        )
        candidate = FinalCandidate.objects.create(
            project=run.project,
            chat=run.chat,
            run=run,
            kind="direct",
            canonical_record=self.record(
                run.project, run.chat, run=run, kind=f"candidate-{ordinal}"
            ),
            originating_invocation=invocation,
            content_hash=DIGEST,
            source_input_hash=DIGEST,
            rendering_policy=f"policy-{ordinal}".encode(),
            valid_until=timezone.now() + timedelta(minutes=20),
            completeness="complete",
        )
        now = timezone.now()
        wait = ClarificationWait.objects.create(
            project=run.project,
            chat=run.chat,
            run=run,
            action_attempt=attempt,
            question_record=self.record(
                run.project, run.chat, run=run, kind=f"question-{ordinal}"
            ),
            slot=ordinal,
            created_at=now,
            expires_at=now + timedelta(minutes=10),
            run_deadline=now + timedelta(minutes=20),
        )
        self.force_constraints()
        return task, candidate, wait

    def force_constraints(self):
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    def assert_rejected(self, write, constraint):
        with self.assertRaises(IntegrityError) as raised, transaction.atomic():
            write()
            self.force_constraints()
        self.assertEqual(raised.exception.__cause__.diag.constraint_name, constraint)

    def test_pointers_are_nullable_and_accept_same_run_targets(self):
        _, _, run = self.run_graph()
        self.assertIsNone(run.active_task_id)
        self.assertIsNone(run.final_candidate_id)
        self.assertIsNone(run.clarification_wait_id)

        task, candidate, wait = self.targets(run, 1)
        Run.objects.filter(pk=run.pk).update(
            active_task=task,
            final_candidate=candidate,
            clarification_wait=wait,
        )
        self.force_constraints()
        run.refresh_from_db()
        self.assertEqual(
            (run.active_task_id, run.final_candidate_id, run.clarification_wait_id),
            (task.id, candidate.id, wait.id),
        )

    def test_same_chat_different_run_targets_are_rejected_by_named_constraints(self):
        project, chat, first = self.run_graph(suffix="first")
        _, _, second = self.run_graph(project=project, chat=chat, suffix="second")
        task, candidate, wait = self.targets(second, 1)

        for field, target, constraint in (
            ("active_task", task, "run_active_task_owner_fk"),
            ("final_candidate", candidate, "run_final_candidate_owner_fk"),
            ("clarification_wait", wait, "run_clarification_wait_owner_fk"),
        ):
            self.assert_rejected(
                lambda field=field, target=target: Run.objects.filter(pk=first.pk).update(
                    **{field: target}
                ),
                constraint,
            )

    def test_pointers_can_be_cleared_and_repointed_within_the_run(self):
        _, _, run = self.run_graph()
        first = self.targets(run, 1)
        second = self.targets(run, 2)
        fields = ("active_task", "final_candidate", "clarification_wait")

        Run.objects.filter(pk=run.pk).update(**dict(zip(fields, first)))
        self.force_constraints()
        Run.objects.filter(pk=run.pk).update(**dict.fromkeys(fields))
        self.force_constraints()
        Run.objects.filter(pk=run.pk).update(**dict(zip(fields, second)))
        self.force_constraints()

        run.refresh_from_db()
        self.assertEqual(
            (run.active_task_id, run.final_candidate_id, run.clarification_wait_id),
            tuple(target.id for target in second),
        )
