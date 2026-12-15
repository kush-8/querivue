import django.db.models.deletion
import uuid
from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    dependencies = [('storage', '0012_artifactbinding')]

    operations = [
        migrations.CreateModel(
            name='FinalizationReceipt',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('fingerprint', models.BinaryField(max_length=32)),
                ('publication', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='finalization_receipt', to='storage.publication')),
            ],
        ),
        migrations.CreateModel(
            name='BlobRunProvenance',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('staging_owner', models.UUIDField()),
                ('staging_generation', models.BigIntegerField()),
                ('staging_revision', models.BigIntegerField()),
                ('run_lease_generation', models.BigIntegerField()),
                ('blob', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='run_provenance', to='storage.blob')),
                ('chat', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='blob_run_provenances', to='storage.chat')),
                ('project', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='blob_run_provenances', to='storage.project')),
                ('run', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='blob_run_provenances', to='storage.run')),
            ],
            options={'constraints': [
                models.CheckConstraint(condition=Q(staging_generation__gte=1), name='provenance_staging_generation_positive'),
                models.CheckConstraint(condition=Q(run_lease_generation__gte=1), name='provenance_run_generation_positive'),
                models.CheckConstraint(condition=Q(staging_revision__gte=0), name='provenance_staging_revision_safe'),
            ]},
        ),
        migrations.RunSQL(
            sql='''
ALTER TABLE "storage_blobrunprovenance" ADD CONSTRAINT "provenance_run_scope_fk" FOREIGN KEY (project_id, chat_id, run_id) REFERENCES "storage_run" (project_id, chat_id, id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "storage_blobrunprovenance" ADD CONSTRAINT "provenance_blob_scope_fk" FOREIGN KEY (project_id, blob_id) REFERENCES "storage_blob" (project_id, id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;
''',
            reverse_sql='''
ALTER TABLE "storage_blobrunprovenance" DROP CONSTRAINT "provenance_blob_scope_fk";
ALTER TABLE "storage_blobrunprovenance" DROP CONSTRAINT "provenance_run_scope_fk";
''',
        ),
    ]
