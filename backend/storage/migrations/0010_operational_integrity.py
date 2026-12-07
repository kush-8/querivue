from django.db import migrations


FOREIGN_KEYS = (
    ("storage_deliveryrecord", "delivery_chat_owner_fk", "project_id, chat_id", "storage_chat", "project_id, id"),
    ("storage_deliveryrecord", "delivery_run_owner_fk", "project_id, chat_id, run_id", "storage_run", "project_id, chat_id, id"),
    ("storage_cleanupintent", "cleanup_chat_owner_fk", "project_id, chat_id", "storage_chat", "project_id, id"),
    ("storage_cleanupintent", "cleanup_run_owner_fk", "project_id, chat_id, run_id", "storage_run", "project_id, chat_id, id"),
    ("storage_cleanupintent", "cleanup_blob_owner_fk", "project_id, blob_id", "storage_blob", "project_id, id"),
    ("storage_cleanupintent", "cleanup_content_project_owner_fk", "project_id, content_record_id", "storage_contentrecord", "project_id, id"),
)


def _add_sql():
    foreign_keys = ";\n".join(
        f'ALTER TABLE "{table}" ADD CONSTRAINT "{name}" '
        f"FOREIGN KEY ({columns}) REFERENCES \"{target}\" ({target_columns}) "
        "ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED"
        for table, name, columns, target, target_columns in FOREIGN_KEYS
    )
    return foreign_keys + ";"


def _drop_sql():
    foreign_keys = ";\n".join(
        f'ALTER TABLE "{table}" DROP CONSTRAINT "{name}"'
        for table, name, _, _, _ in reversed(FOREIGN_KEYS)
    )
    return foreign_keys + ";"


class Migration(migrations.Migration):
    dependencies = [("storage", "0009_operational_records")]

    operations = [migrations.RunSQL(sql=_add_sql(), reverse_sql=_drop_sql())]
