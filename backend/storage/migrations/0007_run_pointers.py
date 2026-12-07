from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("storage", "0006_ledger_integrity")]

    operations = [
        migrations.AddField(
            model_name="run",
            name="active_task",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="storage.task",
            ),
        ),
        migrations.AddField(
            model_name="run",
            name="final_candidate",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="storage.finalcandidate",
            ),
        ),
        migrations.AddField(
            model_name="run",
            name="clarification_wait",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="storage.clarificationwait",
            ),
        ),
    ]
