from django.db import migrations, models


def create_guard(apps, schema_editor):
    apps.get_model("storage", "OperatorGuard").objects.using(schema_editor.connection.alias).get_or_create(id=1)


class Migration(migrations.Migration):
    dependencies = [("storage", "0015_work_integrity")]

    operations = [
        migrations.CreateModel(
            name="OperatorGuard",
            fields=[("id", models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False))],
            options={"constraints": [models.CheckConstraint(condition=models.Q(id=1), name="operator_guard_singleton")]},
        ),
        migrations.RunPython(create_guard, migrations.RunPython.noop),
        migrations.CreateModel(
            name="IntakeAdmissionEvidence",
            fields=[
                ("intake", models.OneToOneField(primary_key=True, serialize=False,
                    on_delete=models.deletion.PROTECT, related_name="admission_evidence", to="storage.intake")),
                ("project", models.ForeignKey(on_delete=models.deletion.PROTECT, to="storage.project")),
                ("chat", models.ForeignKey(on_delete=models.deletion.PROTECT, to="storage.chat")),
                ("receipt_record", models.ForeignKey(on_delete=models.deletion.PROTECT,
                    related_name="intake_receipt_evidence", to="storage.contentrecord")),
                ("owner", models.UUIDField()),
                ("generation", models.BigIntegerField()),
                ("attempt", models.BigIntegerField()),
                ("lease_expires_at", models.DateTimeField()),
                ("admission_record", models.ForeignKey(blank=True, null=True,
                    on_delete=models.deletion.PROTECT, related_name="intake_admission_evidence",
                    to="storage.contentrecord")),
                ("context_record", models.ForeignKey(blank=True, null=True,
                    on_delete=models.deletion.PROTECT, related_name="intake_context_evidence",
                    to="storage.contentrecord")),
                ("admitted_receipt_record", models.ForeignKey(blank=True, null=True,
                    on_delete=models.deletion.PROTECT, related_name="admission_receipt_evidence",
                    to="storage.contentrecord")),
            ],
            options={"constraints": [models.CheckConstraint(
                condition=(models.Q(admission_record__isnull=True, context_record__isnull=True,
                    admitted_receipt_record__isnull=True)
                    | models.Q(admission_record__isnull=False, context_record__isnull=False,
                        admitted_receipt_record__isnull=False)),
                name="intake_admission_evidence_pair"),
                models.CheckConstraint(condition=models.Q(generation__range=(1, 9_007_199_254_740_991)),
                    name="intake_evidence_generation_safe"),
                models.CheckConstraint(condition=models.Q(attempt__range=(1, 9_007_199_254_740_991)),
                    name="intake_evidence_attempt_safe")]},
        ),
        migrations.RunSQL(sql='''
ALTER TABLE "storage_intakeadmissionevidence" ADD CONSTRAINT "intake_evidence_scope_fk"
  FOREIGN KEY (project_id, chat_id, intake_id) REFERENCES "storage_intake" (project_id, chat_id, id)
  ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "storage_intakeadmissionevidence" ADD CONSTRAINT "intake_receipt_scope_fk"
  FOREIGN KEY (project_id, chat_id, receipt_record_id) REFERENCES "storage_contentrecord" (project_id, chat_id, id)
  ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "storage_intakeadmissionevidence" ADD CONSTRAINT "intake_admission_scope_fk"
  FOREIGN KEY (project_id, chat_id, admission_record_id) REFERENCES "storage_contentrecord" (project_id, chat_id, id)
  ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "storage_intakeadmissionevidence" ADD CONSTRAINT "intake_context_scope_fk"
  FOREIGN KEY (project_id, chat_id, context_record_id) REFERENCES "storage_contentrecord" (project_id, chat_id, id)
  ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "storage_intakeadmissionevidence" ADD CONSTRAINT "intake_admitted_receipt_scope_fk"
  FOREIGN KEY (project_id, chat_id, admitted_receipt_record_id) REFERENCES "storage_contentrecord" (project_id, chat_id, id)
  ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;
''', reverse_sql='''
ALTER TABLE "storage_intakeadmissionevidence" DROP CONSTRAINT "intake_admitted_receipt_scope_fk";
ALTER TABLE "storage_intakeadmissionevidence" DROP CONSTRAINT "intake_admission_scope_fk";
ALTER TABLE "storage_intakeadmissionevidence" DROP CONSTRAINT "intake_context_scope_fk";
ALTER TABLE "storage_intakeadmissionevidence" DROP CONSTRAINT "intake_receipt_scope_fk";
ALTER TABLE "storage_intakeadmissionevidence" DROP CONSTRAINT "intake_evidence_scope_fk";
'''),
    ]
