from django.db import migrations, models


def delete_english_flashcard_data(apps, schema_editor):
    FlashcardExercise = apps.get_model("flashcard_exercises", "FlashcardExercise")
    UserFlashcardHistory = apps.get_model("flashcard_exercises", "UserFlashcardHistory")
    WritingTask = apps.get_model("flashcard_exercises", "WritingTask")
    UserFlashcardHistory.objects.filter(lang="en").delete()
    FlashcardExercise.objects.filter(lang="en").delete()
    WritingTask.objects.filter(lang="en").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("flashcard_exercises", "0003_writingtask"),
    ]

    operations = [
        migrations.RunPython(delete_english_flashcard_data, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="flashcardexercise",
            name="lang",
            field=models.CharField(
                choices=[("zh", "Chinese")],
                default="zh",
                max_length=10,
                verbose_name="Ngôn ngữ",
            ),
        ),
    ]
