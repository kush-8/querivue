import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('storage', '0010_operational_integrity'),
    ]

    operations = [
        migrations.CreateModel(
            name='BlobTransfer',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('owner', models.UUIDField()),
                ('generation', models.BigIntegerField()),
                ('state', models.CharField(choices=[('active', 'Active'), ('acknowledged', 'Acknowledged')], default='active', max_length=12)),
                ('cleanup_intent', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='abandoned_transfer', to='storage.cleanupintent')),
                ('blob', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='transfers', to='storage.blob')),
                ('project', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='blob_transfers', to='storage.project')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('blob', 'owner', 'generation'), name='blob_transfer_generation_unique'), models.CheckConstraint(condition=models.Q(('generation__range', (1, 9007199254740991))), name='blob_transfer_generation_safe'), models.CheckConstraint(condition=models.Q(('state__in', ('active', 'acknowledged'))), name='blob_transfer_state_valid')],
            },
        ),
        migrations.RunSQL(
            sql='ALTER TABLE "storage_blobtransfer" ADD CONSTRAINT "blob_transfer_owner_fk" '
                'FOREIGN KEY (project_id, blob_id) REFERENCES "storage_blob" (project_id, id) '
                'ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;',
            reverse_sql='ALTER TABLE "storage_blobtransfer" DROP CONSTRAINT "blob_transfer_owner_fk";',
        ),
    ]
