from django.db import migrations, models


def delete_english_leaderboards(apps, schema_editor):
    LeaderboardSnapshot = apps.get_model("leaderboard", "LeaderboardSnapshot")
    LeaderboardSnapshot.objects.filter(lang="en").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("leaderboard", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(delete_english_leaderboards, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="leaderboardsnapshot",
            name="lang",
            field=models.CharField(
                choices=[("zh", "Chinese")],
                default="zh",
                max_length=10,
            ),
        ),
    ]
