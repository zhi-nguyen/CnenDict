from django.db import migrations


class Migration(migrations.Migration):
    """Squashed initial migration replacing legacy ZhEnMapping migrations
    that depended on the removed dictionary_en app."""

    initial = True

    dependencies = []

    operations = [
        migrations.RunSQL(
            sql="DROP TABLE IF EXISTS media_zhenmapping CASCADE;",
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
