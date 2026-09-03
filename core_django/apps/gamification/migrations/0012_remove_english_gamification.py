from django.db import migrations, models


def delete_english_gamification_data(apps, schema_editor):
    CoinWallet = apps.get_model("gamification", "CoinWallet")
    CoinPurchaseOrder = apps.get_model("gamification", "CoinPurchaseOrder")
    StudySession = apps.get_model("gamification", "StudySession")
    UserLanguageLevel = apps.get_model("gamification", "UserLanguageLevel")
    EXPTransaction = apps.get_model("gamification", "EXPTransaction")
    RewardRule = apps.get_model("gamification", "RewardRule")
    LevelRewardLog = apps.get_model("gamification", "LevelRewardLog")
    QuestDefinition = apps.get_model("gamification", "QuestDefinition")

    CoinWallet.objects.filter(lang="en").delete()
    CoinPurchaseOrder.objects.filter(lang="en").delete()
    StudySession.objects.filter(lang="en").delete()
    LevelRewardLog.objects.filter(lang="en").delete()
    RewardRule.objects.filter(lang="en").delete()
    EXPTransaction.objects.filter(lang="en").delete()
    UserLanguageLevel.objects.filter(lang="en").delete()
    QuestDefinition.objects.filter(lang="en").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("gamification", "0011_questdefinition_userquestprogress_questclaimlog_and_more"),
    ]

    operations = [
        migrations.RunPython(delete_english_gamification_data, migrations.RunPython.noop),
        migrations.RemoveField(model_name="coinconfig", name="initial_coins_en"),
        migrations.RemoveField(model_name="coinconfig", name="writing_base_cost_en"),
        migrations.RemoveField(model_name="coinconfig", name="writing_increment_cost_en"),
        migrations.AlterField(
            model_name="coinwallet",
            name="lang",
            field=models.CharField(
                choices=[("zh", "Linh Thạch")],
                default="zh",
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="coinpurchaseorder",
            name="lang",
            field=models.CharField(
                choices=[("zh", "Linh Thạch")],
                default="zh",
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="userlanguagelevel",
            name="lang",
            field=models.CharField(
                choices=[("zh", "Tiếng Trung")],
                default="zh",
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="rewardrule",
            name="lang",
            field=models.CharField(
                choices=[("zh", "Tiếng Trung"), ("all", "Tất cả")],
                default="zh",
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="questdefinition",
            name="lang",
            field=models.CharField(
                choices=[("zh", "Tiếng Trung"), ("all", "Tất cả")],
                default="all",
                max_length=10,
            ),
        ),
    ]
