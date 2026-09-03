from django.db import migrations, models


def delete_english_content_reports(apps, schema_editor):
    ContentReport = apps.get_model("reports", "ContentReport")
    ContentReport.objects.filter(content_type__in=["en_word", "en_example"]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("reports", "0003_featurereport_supportrequest_ticketcomment"),
    ]

    operations = [
        migrations.RunPython(delete_english_content_reports, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="contentreport",
            name="content_type",
            field=models.CharField(
                choices=[
                    ("zh_word", "ZhWord"),
                    ("zh_example", "ZhExample"),
                    ("exam_question", "Exam Question"),
                    ("exam_option", "Exam Option"),
                ],
                max_length=20,
            ),
        ),
    ]
