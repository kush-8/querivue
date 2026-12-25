"""Enforce the durable wake's run, result, and configuration ownership."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("storage", "0014_finalization_work")]

    operations = [migrations.RunSQL(sql='''
ALTER TABLE "storage_workintent" ADD CONSTRAINT "work_chat_scope_fk"
  FOREIGN KEY (project_id, chat_id) REFERENCES "storage_chat" (project_id, id)
  ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "storage_workintent" ADD CONSTRAINT "work_run_scope_fk"
  FOREIGN KEY (project_id, chat_id, run_id) REFERENCES "storage_run" (project_id, chat_id, id)
  ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "storage_workintent" ADD CONSTRAINT "work_result_scope_fk"
  FOREIGN KEY (project_id, chat_id, run_id, result_record_id)
  REFERENCES "storage_contentrecord" (project_id, chat_id, run_id, id)
  ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "storage_workintent" ADD CONSTRAINT "work_configuration_scope_fk"
  FOREIGN KEY (project_id, configuration_record_id)
  REFERENCES "storage_contentrecord" (project_id, id)
  ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;
''', reverse_sql='''
ALTER TABLE "storage_workintent" DROP CONSTRAINT "work_configuration_scope_fk";
ALTER TABLE "storage_workintent" DROP CONSTRAINT "work_result_scope_fk";
ALTER TABLE "storage_workintent" DROP CONSTRAINT "work_run_scope_fk";
ALTER TABLE "storage_workintent" DROP CONSTRAINT "work_chat_scope_fk";
''')]
