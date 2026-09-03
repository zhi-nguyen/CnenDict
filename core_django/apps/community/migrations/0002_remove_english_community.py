from django.db import migrations, models


def delete_english_community_data(apps, schema_editor):
    WordComment = apps.get_model("community", "WordComment")
    ForumPost = apps.get_model("community", "ForumPost")
    WordComment.objects.filter(lang="en").delete()
    ForumPost.objects.filter(lang="en").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("community", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(delete_english_community_data, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="wordcomment",
            name="lang",
            field=models.CharField(
                choices=[("zh", "Chinese")],
                default="zh",
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="forumpost",
            name="lang",
            field=models.CharField(
                choices=[("zh", "Chinese")],
                db_index=True,
                default="zh",
                max_length=10,
            ),
        ),
    ]
