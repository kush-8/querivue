from django.db import migrations


FOREIGN_KEYS = (
    (
        "run_active_task_owner_fk",
        "active_task_id",
        "storage_task",
    ),
    (
        "run_final_candidate_owner_fk",
        "final_candidate_id",
        "storage_finalcandidate",
    ),
    (
        "run_clarification_wait_owner_fk",
        "clarification_wait_id",
        "storage_clarificationwait",
    ),
)


def _add_sql():
    return ";\n".join(
        f'ALTER TABLE "storage_run" ADD CONSTRAINT "{name}" '
        f'FOREIGN KEY (project_id, chat_id, id, {column}) '
        f'REFERENCES "{target}" (project_id, chat_id, run_id, id) '
        "ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED"
        for name, column, target in FOREIGN_KEYS
    ) + ";"


def _drop_sql():
    return ";\n".join(
        f'ALTER TABLE "storage_run" DROP CONSTRAINT "{name}"'
        for name, _, _ in reversed(FOREIGN_KEYS)
    ) + ";"


class Migration(migrations.Migration):
    dependencies = [("storage", "0007_run_pointers")]

    operations = [migrations.RunSQL(sql=_add_sql(), reverse_sql=_drop_sql())]
