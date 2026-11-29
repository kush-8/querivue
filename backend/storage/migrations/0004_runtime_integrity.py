from django.db import migrations


FOREIGN_KEYS = (
    ("storage_message", "message_chat_owner_fk", "project_id, chat_id", "storage_chat", "project_id, id"),
    ("storage_message", "message_original_content_owner_fk", "project_id, chat_id, original_content_id", "storage_contentrecord", "project_id, chat_id, id"),
    ("storage_message", "message_target_content_owner_fk", "project_id, chat_id, target_content_id", "storage_contentrecord", "project_id, chat_id, id"),
    ("storage_intake", "intake_chat_owner_fk", "project_id, chat_id", "storage_chat", "project_id, id"),
    ("storage_intake", "intake_message_owner_fk", "project_id, chat_id, message_id", "storage_message", "project_id, chat_id, id"),
    ("storage_intake", "intake_original_input_owner_fk", "project_id, chat_id, original_input_id", "storage_contentrecord", "project_id, chat_id, id"),
    ("storage_intake", "intake_target_record_owner_fk", "project_id, chat_id, target_record_id", "storage_contentrecord", "project_id, chat_id, id"),
    ("storage_intake", "intake_admitted_run_owner_fk", "project_id, chat_id, admitted_run_id", "storage_run", "project_id, chat_id, id"),
    ("storage_run", "run_chat_owner_fk", "project_id, chat_id", "storage_chat", "project_id, id"),
    ("storage_run", "run_origin_intake_message_cutoff_fk", "project_id, chat_id, original_intake_id, original_message_id, cutoff", "storage_intake", "project_id, chat_id, id, message_id, received_cutoff"),
    ("storage_run", "run_origin_admission_reciprocal_fk", "project_id, chat_id, id, original_intake_id", "storage_intake", "project_id, chat_id, admitted_run_id, id"),
    ("storage_run", "run_basis_owner_fk", "project_id, chat_id, basis_record_id", "storage_contentrecord", "project_id, chat_id, id"),
    ("storage_run", "run_configuration_project_fk", "project_id, configuration_record_id", "storage_contentrecord", "project_id, id"),
    ("storage_run", "run_budget_owner_fk", "project_id, chat_id, budget_record_id", "storage_contentrecord", "project_id, chat_id, id"),
    ("storage_run", "run_timer_owner_fk", "project_id, chat_id, timer_record_id", "storage_contentrecord", "project_id, chat_id, id"),
    ("storage_contentrecord", "content_run_owner_fk", "project_id, chat_id, run_id", "storage_run", "project_id, chat_id, id"),
    ("storage_chatvisibility", "visibility_chat_owner_fk", "project_id, chat_id", "storage_chat", "project_id, id"),
    ("storage_chatvisibility", "visibility_record_owner_fk", "project_id, chat_id, record_id", "storage_contentrecord", "project_id, chat_id, id"),
    ("storage_runsource", "run_source_chat_owner_fk", "project_id, chat_id", "storage_chat", "project_id, id"),
    ("storage_runsource", "run_source_run_owner_fk", "project_id, chat_id, run_id", "storage_run", "project_id, chat_id, id"),
    ("storage_runsource", "run_source_snapshot_owner_fk", "project_id, dataset_id, snapshot_id", "storage_datasetsnapshot", "project_id, dataset_id, id"),
)

CHECKS = (
    ("storage_intake", "intake_submission_digest_32_bytes", "octet_length(submission_digest) = 32"),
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
    dependencies = [("storage", "0003_runtime_schema")]

    operations = [migrations.RunSQL(sql=_add_sql(), reverse_sql=_drop_sql())]
