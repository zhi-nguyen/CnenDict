from django.db import migrations, models


def delete_english_notebooks(apps, schema_editor):
    Notebook = apps.get_model("notes", "Notebook")
    Notebook.objects.filter(lang="en").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("notes", "0004_word_is_mastered"),
    ]

    operations = [
        migrations.RunPython(delete_english_notebooks, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="notebook",
            name="lang",
            field=models.CharField(
                choices=[("zh", "Chinese")],
                default="zh",
                max_length=10,
                verbose_name="Ngôn ngữ",
            ),
        ),
    ]
