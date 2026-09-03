from django.db import migrations, models


def delete_english_assessments(apps, schema_editor):
    AssessmentTask = apps.get_model("assessments", "AssessmentTask")
    AssessmentTask.objects.filter(language="en").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("assessments", "0006_assessmenttask_refund_status"),
    ]

    operations = [
        migrations.RunPython(delete_english_assessments, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="assessmenttask",
            name="language",
            field=models.CharField(
                choices=[("zh", "Chinese")],
                default="zh",
                max_length=5,
            ),
        ),
    ]
