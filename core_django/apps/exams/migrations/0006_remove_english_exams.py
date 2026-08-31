from django.db import migrations, models


def delete_english_exams(apps, schema_editor):
    Exam = apps.get_model("exams", "Exam")
    Exam.objects.filter(language="en").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("exams", "0005_remove_question_paragraph_section_passage_and_more"),
    ]

    operations = [
        migrations.RunPython(delete_english_exams, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="exam",
            name="language",
            field=models.CharField(
                choices=[("zh", "Chinese")],
                default="zh",
                help_text="Ngôn ngữ của đề thi (zh)",
                max_length=5,
            ),
        ),
    ]
