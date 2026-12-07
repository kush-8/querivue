from django.db import migrations


FOREIGN_KEYS = (
    # Typed execution graph.
    ("storage_task", "task_run_owner_fk", "project_id, chat_id, run_id", "storage_run", "project_id, chat_id, id"),
    ("storage_action", "action_run_owner_fk", "project_id, chat_id, run_id", "storage_run", "project_id, chat_id, id"),
    ("storage_action", "action_task_owner_fk", "project_id, chat_id, run_id, task_id", "storage_task", "project_id, chat_id, run_id, id"),
    ("storage_actionattempt", "attempt_task_owner_fk", "project_id, chat_id, run_id, task_id", "storage_task", "project_id, chat_id, run_id, id"),
    ("storage_actionattempt", "attempt_action_owner_fk", "project_id, chat_id, run_id, task_id, action_id", "storage_action", "project_id, chat_id, run_id, task_id, id"),
    ("storage_actionattempt", "attempt_record_owner_fk", "project_id, chat_id, run_id, record_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_actionoutcome", "action_outcome_attempt_owner_fk", "project_id, chat_id, run_id, attempt_id", "storage_actionattempt", "project_id, chat_id, run_id, id"),
    ("storage_actionoutcome", "action_outcome_content_owner_fk", "project_id, chat_id, run_id, canonical_outcome_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_taskprerequisite", "prerequisite_task_owner_fk", "project_id, chat_id, run_id, task_id", "storage_task", "project_id, chat_id, run_id, id"),
    ("storage_taskprerequisite", "prerequisite_attempt_owner_fk", "project_id, chat_id, run_id, required_attempt_id", "storage_actionattempt", "project_id, chat_id, run_id, id"),
    ("storage_executionoperation", "operation_attempt_owner_fk", "project_id, chat_id, run_id, action_attempt_id", "storage_actionattempt", "project_id, chat_id, run_id, id"),
    ("storage_executionoperation", "operation_request_owner_fk", "project_id, chat_id, run_id, request_record_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_operationincarnation", "incarnation_operation_owner_fk", "project_id, chat_id, run_id, operation_id", "storage_executionoperation", "project_id, chat_id, run_id, id"),
    ("storage_operationincarnation", "incarnation_record_owner_fk", "project_id, chat_id, run_id, canonical_record_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_executionoutcome", "execution_outcome_incarnation_fk", "project_id, chat_id, run_id, incarnation_id", "storage_operationincarnation", "project_id, chat_id, run_id, id"),
    ("storage_executionoutcome", "execution_outcome_content_fk", "project_id, chat_id, run_id, canonical_payload_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_retirementrecord", "retirement_incarnation_owner_fk", "project_id, chat_id, run_id, incarnation_id", "storage_operationincarnation", "project_id, chat_id, run_id, id"),
    ("storage_retirementrecord", "retirement_content_owner_fk", "project_id, chat_id, run_id, canonical_proof_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),

    # Logical and physical inference attempts.  Scope FKs are deliberately split:
    # MATCH SIMPLE would make a combined (run, intake) FK vacuous for every XOR row.
    ("storage_logicalinvocation", "logical_chat_owner_fk", "project_id, chat_id", "storage_chat", "project_id, id"),
    ("storage_logicalinvocation", "logical_run_owner_fk", "project_id, chat_id, run_id", "storage_run", "project_id, chat_id, id"),
    ("storage_logicalinvocation", "logical_intake_owner_fk", "project_id, chat_id, intake_id", "storage_intake", "project_id, chat_id, id"),
    ("storage_logicalinvocation", "logical_request_chat_owner_fk", "project_id, chat_id, canonical_request_id", "storage_contentrecord", "project_id, chat_id, id"),
    ("storage_logicalinvocation", "logical_request_run_owner_fk", "project_id, chat_id, run_id, canonical_request_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_physicalrequest", "physical_invocation_chat_fk", "project_id, chat_id, invocation_id", "storage_logicalinvocation", "project_id, chat_id, id"),
    ("storage_physicalrequest", "physical_invocation_run_fk", "project_id, chat_id, run_id, invocation_id", "storage_logicalinvocation", "project_id, chat_id, run_id, id"),
    ("storage_physicalrequest", "physical_invocation_intake_fk", "project_id, chat_id, intake_id, invocation_id", "storage_logicalinvocation", "project_id, chat_id, intake_id, id"),
    ("storage_physicalrequest", "physical_record_chat_owner_fk", "project_id, chat_id, request_record_id", "storage_contentrecord", "project_id, chat_id, id"),
    ("storage_physicalrequest", "physical_record_run_owner_fk", "project_id, chat_id, run_id, request_record_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_modelcompletion", "completion_invocation_chat_fk", "project_id, chat_id, invocation_id", "storage_logicalinvocation", "project_id, chat_id, id"),
    ("storage_modelcompletion", "completion_invocation_run_fk", "project_id, chat_id, run_id, invocation_id", "storage_logicalinvocation", "project_id, chat_id, run_id, id"),
    ("storage_modelcompletion", "completion_invocation_intake_fk", "project_id, chat_id, intake_id, invocation_id", "storage_logicalinvocation", "project_id, chat_id, intake_id, id"),
    ("storage_modelcompletion", "completion_physical_invocation_fk", "invocation_id, physical_request_id", "storage_physicalrequest", "invocation_id, id"),
    ("storage_modelcompletion", "completion_content_chat_owner_fk", "project_id, chat_id, content_record_id", "storage_contentrecord", "project_id, chat_id, id"),
    ("storage_modelcompletion", "completion_content_run_owner_fk", "project_id, chat_id, run_id, content_record_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),

    # Draft, review, clarification and publication bindings.
    ("storage_draft", "draft_attempt_owner_fk", "project_id, chat_id, run_id, action_attempt_id", "storage_actionattempt", "project_id, chat_id, run_id, id"),
    ("storage_draft", "draft_invocation_owner_fk", "project_id, chat_id, run_id, originating_invocation_id", "storage_logicalinvocation", "project_id, chat_id, run_id, id"),
    ("storage_draft", "draft_content_owner_fk", "project_id, chat_id, run_id, content_record_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_review", "review_draft_binding_fk", "project_id, chat_id, run_id, draft_id, draft_content_hash, draft_input_packet_hash, rendering_policy", "storage_draft", "project_id, chat_id, run_id, id, content_hash, input_packet_hash, rendering_policy"),
    ("storage_review", "review_assessment_owner_fk", "project_id, chat_id, run_id, canonical_assessment_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_clarificationwait", "wait_attempt_owner_fk", "project_id, chat_id, run_id, action_attempt_id", "storage_actionattempt", "project_id, chat_id, run_id, id"),
    ("storage_clarificationwait", "wait_question_owner_fk", "project_id, chat_id, run_id, question_record_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_acceptedreply", "reply_wait_owner_fk", "project_id, chat_id, run_id, wait_id", "storage_clarificationwait", "project_id, chat_id, run_id, id"),
    ("storage_acceptedreply", "reply_intake_message_fk", "project_id, chat_id, intake_id, message_id", "storage_intake", "project_id, chat_id, id, message_id"),
    ("storage_acceptedreply", "reply_intake_admitted_run_fk", "project_id, chat_id, run_id, intake_id", "storage_intake", "project_id, chat_id, admitted_run_id, id"),
    ("storage_acceptedreply", "reply_content_owner_fk", "project_id, chat_id, run_id, reply_record_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_finalcandidate", "candidate_invocation_owner_fk", "project_id, chat_id, run_id, originating_invocation_id", "storage_logicalinvocation", "project_id, chat_id, run_id, id"),
    ("storage_finalcandidate", "candidate_content_owner_fk", "project_id, chat_id, run_id, canonical_record_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_finalcandidate", "candidate_draft_exact_fk", "project_id, chat_id, run_id, draft_id, content_hash, source_input_hash, rendering_policy", "storage_draft", "project_id, chat_id, run_id, id, content_hash, input_packet_hash, rendering_policy"),
    ("storage_finalcandidate", "candidate_review_exact_fk", "project_id, chat_id, run_id, review_id, draft_id, approval_verdict, content_hash, source_input_hash, rendering_policy", "storage_review", "project_id, chat_id, run_id, id, draft_id, verdict, draft_content_hash, draft_input_packet_hash, rendering_policy"),
    ("storage_publication", "publication_candidate_kind_fk", "project_id, chat_id, run_id, candidate_id, terminal_kind", "storage_finalcandidate", "project_id, chat_id, run_id, id, kind"),
    ("storage_publication", "publication_candidate_review_fk", "project_id, chat_id, run_id, candidate_id, review_id", "storage_finalcandidate", "project_id, chat_id, run_id, id, review_id"),
    ("storage_publication", "publication_content_owner_fk", "project_id, chat_id, run_id, canonical_result_record_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),

    # Budget and progress ledger.
    ("storage_budgetreservation", "reservation_chat_owner_fk", "project_id, chat_id", "storage_chat", "project_id, id"),
    ("storage_budgetreservation", "reservation_run_owner_fk", "project_id, chat_id, run_id", "storage_run", "project_id, chat_id, id"),
    ("storage_budgetreservation", "reservation_intake_owner_fk", "project_id, chat_id, intake_id", "storage_intake", "project_id, chat_id, id"),
    ("storage_budgetreservation", "reservation_content_chat_fk", "project_id, chat_id, canonical_record_id", "storage_contentrecord", "project_id, chat_id, id"),
    ("storage_budgetreservation", "reservation_content_run_fk", "project_id, chat_id, run_id, canonical_record_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_budgetsettlement", "settlement_reservation_chat_fk", "project_id, chat_id, reservation_id", "storage_budgetreservation", "project_id, chat_id, id"),
    ("storage_budgetsettlement", "settlement_reservation_run_fk", "project_id, chat_id, run_id, reservation_id", "storage_budgetreservation", "project_id, chat_id, run_id, id"),
    ("storage_budgetsettlement", "settlement_reservation_intake_fk", "project_id, chat_id, intake_id, reservation_id", "storage_budgetreservation", "project_id, chat_id, intake_id, id"),
    ("storage_budgetsettlement", "settlement_content_chat_fk", "project_id, chat_id, canonical_record_id", "storage_contentrecord", "project_id, chat_id, id"),
    ("storage_budgetsettlement", "settlement_content_run_fk", "project_id, chat_id, run_id, canonical_record_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_runbudgetsnapshot", "snapshot_run_owner_fk", "project_id, chat_id, run_id", "storage_run", "project_id, chat_id, id"),
    ("storage_runbudgetsnapshot", "snapshot_content_owner_fk", "project_id, chat_id, run_id, canonical_record_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
    ("storage_progressapplication", "progress_run_owner_fk", "project_id, chat_id, run_id", "storage_run", "project_id, chat_id, id"),
    ("storage_progressapplication", "progress_content_owner_fk", "project_id, chat_id, run_id, canonical_progress_id", "storage_contentrecord", "project_id, chat_id, run_id, id"),
)


CHECKS = (
    ("storage_executionoperation", "operation_request_hash_32_bytes", "request_hash IS NOT NULL AND octet_length(request_hash) = 32"),
    ("storage_logicalinvocation", "logical_request_digest_32_bytes", "request_digest IS NOT NULL AND octet_length(request_digest) = 32"),
    ("storage_physicalrequest", "physical_request_hash_32_bytes", "request_hash IS NOT NULL AND octet_length(request_hash) = 32"),
    ("storage_draft", "draft_content_hash_32_bytes", "content_hash IS NOT NULL AND octet_length(content_hash) = 32"),
    ("storage_draft", "draft_input_hash_32_bytes", "input_packet_hash IS NOT NULL AND octet_length(input_packet_hash) = 32"),
    ("storage_draft", "draft_source_hash_32_bytes", "source_input_hash IS NOT NULL AND octet_length(source_input_hash) = 32"),
    ("storage_review", "review_content_hash_32_bytes", "draft_content_hash IS NOT NULL AND octet_length(draft_content_hash) = 32"),
    ("storage_review", "review_input_hash_32_bytes", "draft_input_packet_hash IS NOT NULL AND octet_length(draft_input_packet_hash) = 32"),
    ("storage_finalcandidate", "candidate_content_hash_32_bytes", "content_hash IS NOT NULL AND octet_length(content_hash) = 32"),
    ("storage_finalcandidate", "candidate_source_hash_32_bytes", "source_input_hash IS NOT NULL AND octet_length(source_input_hash) = 32"),
)


def _add_sql():
    statements = [
        f'ALTER TABLE "{table}" ADD CONSTRAINT "{name}" FOREIGN KEY ({columns}) '
        f'REFERENCES "{parent}" ({parent_columns}) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED'
        for table, name, columns, parent, parent_columns in FOREIGN_KEYS
    ]
    statements.extend(
        f'ALTER TABLE "{table}" ADD CONSTRAINT "{name}" CHECK ({expression})'
        for table, name, expression in CHECKS
    )
    return ";\n".join(statements) + ";"


def _drop_sql():
    constraints = [(table, name) for table, name, _ in CHECKS]
    constraints.extend((table, name) for table, name, *_ in FOREIGN_KEYS)
    return ";\n".join(
        f'ALTER TABLE "{table}" DROP CONSTRAINT "{name}"' for table, name in reversed(constraints)
    ) + ";"


class Migration(migrations.Migration):
    dependencies = [("storage", "0005_ledger_records")]

    operations = [migrations.RunSQL(sql=_add_sql(), reverse_sql=_drop_sql())]
