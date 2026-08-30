from django.db import migrations


class Migration(migrations.Migration):
    """Drop removed dictionary_en and legacy ZhEnMapping tables if they still exist."""

    dependencies = [
        ("dictionary_zh", "0010_zhword_zhword_radical_gin"),
    ]

    operations = [
        migrations.RunSQL(
            sql=(
                "DROP TABLE IF EXISTS media_zhenmapping CASCADE;\n"
                "DROP TABLE IF EXISTS dictionary_en_enexample CASCADE;\n"
                "DROP TABLE IF EXISTS dictionary_en_enword CASCADE;\n"
                "DELETE FROM django_migrations WHERE app = 'dictionary_en';"
            ),
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
