from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("subscriptions", "0005_volumelimitconfig_translation_en_limit_and_more"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="volumelimitconfig",
            name="translation_en_limit",
        ),
    ]
