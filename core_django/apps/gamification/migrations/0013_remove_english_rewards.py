from django.db import migrations

ENGLISH_REWARD_NAMES = [
    "Danh hiệu: Sơ Cấp (EN)",
    "Danh hiệu: Trung Cấp (EN)",
    "Danh hiệu: Cao Cấp (EN)",
    "Khung Avatar: Sơ Cấp (EN)",
    "Khung Avatar: Trung Cấp (EN)",
    "Khung Avatar: Cao Cấp (EN)",
]


def delete_english_rewards(apps, schema_editor):
    RewardItem = apps.get_model("gamification", "RewardItem")
    RewardItem.objects.filter(name__in=ENGLISH_REWARD_NAMES).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("gamification", "0012_remove_english_gamification"),
    ]

    operations = [
        migrations.RunPython(delete_english_rewards, migrations.RunPython.noop),
    ]
