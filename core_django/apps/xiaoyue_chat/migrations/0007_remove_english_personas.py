from django.db import migrations


def delete_english_personas(apps, schema_editor):
    ChatPersona = apps.get_model("xiaoyue_chat", "ChatPersona")
    ChatPersona.objects.filter(learning_language="en").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("xiaoyue_chat", "0006_allow_null_birth_year_age_diff"),
    ]

    operations = [
        migrations.RunPython(delete_english_personas, migrations.RunPython.noop),
    ]
