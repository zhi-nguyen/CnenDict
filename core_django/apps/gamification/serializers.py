from rest_framework import serializers
from .models import (
    UserStreak, DailyTarget, StudyHistory, DailyActivity, StudySession, StudySessionCard, CoinWallet, CoinTransaction,
    UserLanguageLevel, EXPTransaction, RewardItem, UserInventory, LevelRewardLog,
    QuestDefinition, UserQuestProgress, QuestClaimLog
)

class UserStreakSerializer(serializers.ModelSerializer):
    class Meta:
        model = UserStreak
        fields = ['current_streak', 'max_streak']

class DailyTargetSerializer(serializers.ModelSerializer):
    class Meta:
        model = DailyTarget
        fields = ['target_words', 'target_duration', 'target_type']

MAX_DAILY_VOCAB_LOG = 10000
MAX_DAILY_DURATION_SECONDS = 86400
MIN_PRONUNCIATION_ACCURACY = 0.0
MAX_PRONUNCIATION_ACCURACY = 1.0


class StudyHistorySerializer(serializers.ModelSerializer):
    class Meta:
        model = StudyHistory
        fields = ['study_date', 'vocabulary_learned', 'pronunciation_accuracy', 'study_duration_seconds']
        read_only_fields = ['study_date']


class StudyHistoryLogInputSerializer(serializers.Serializer):
    vocabulary_learned = serializers.IntegerField(
        min_value=0, max_value=MAX_DAILY_VOCAB_LOG, required=False, default=0
    )
    pronunciation_accuracy = serializers.FloatField(
        min_value=MIN_PRONUNCIATION_ACCURACY, max_value=MAX_PRONUNCIATION_ACCURACY, required=False, default=0.0
    )
    study_duration_seconds = serializers.IntegerField(
        min_value=0, max_value=MAX_DAILY_DURATION_SECONDS, required=False, default=0
    )

class DailyActivitySerializer(serializers.ModelSerializer):
    class Meta:
        model = DailyActivity
        fields = ['activity_date', 'is_target_met']


class StudySessionCardSerializer(serializers.ModelSerializer):
    class Meta:
        model = StudySessionCard
        fields = ['id', 'card_id', 'word', 'status', 'updated_at']


class StudySessionSerializer(serializers.ModelSerializer):
    cards = StudySessionCardSerializer(many=True, read_only=True, source='session_cards')

    class Meta:
        model = StudySession
        fields = ['id', 'lang', 'status', 'total_cards', 'memorized_count', 'coins_earned', 'created_at', 'finished_at', 'cards']
        read_only_fields = ['id', 'status', 'total_cards', 'memorized_count', 'coins_earned', 'created_at', 'finished_at']


class CoinWalletSerializer(serializers.ModelSerializer):
    class Meta:
        model = CoinWallet
        fields = ['lang', 'paid_balance', 'free_balance', 'shop_balance', 'total_balance', 'updated_at']


class CoinTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = CoinTransaction
        fields = ['id', 'group_id', 'transaction_type', 'balance_type', 'amount', 'paid_balance_after', 'free_balance_after', 'shop_balance_after', 'reference_id', 'note', 'created_at']


class UserLanguageLevelSerializer(serializers.ModelSerializer):
    exp_required = serializers.SerializerMethodField()

    class Meta:
        model = UserLanguageLevel
        fields = ['lang', 'level', 'current_exp', 'exp_required', 'total_exp', 'updated_at']

    def get_exp_required(self, obj):
        from .leveling_service import LevelingService
        return LevelingService.exp_required_for_level(obj.level)


class EXPTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = EXPTransaction
        fields = ['id', 'lang', 'source_type', 'amount', 'level_before', 'level_after', 'exp_before', 'exp_after', 'reference_id', 'note', 'created_at']


class RewardItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = RewardItem
        fields = ['id', 'name', 'reward_type', 'description', 'image_url', 'title_text', 'rarity', 'ui_metadata', 'is_sellable', 'price_free', 'price_paid', 'price_shop']


class UserInventorySerializer(serializers.ModelSerializer):
    reward_item = RewardItemSerializer(read_only=True)

    class Meta:
        model = UserInventory
        fields = ['id', 'reward_item', 'quantity', 'is_equipped', 'acquired_at']


class QuestDefinitionSerializer(serializers.ModelSerializer):
    reward_item = RewardItemSerializer(read_only=True)

    class Meta:
        model = QuestDefinition
        fields = [
            'id', 'name', 'description', 'icon', 'quest_type', 'lang',
            'trigger_type', 'target_value', 'reward_exp', 'reward_coins',
            'reward_item', 'reward_item_quantity', 'valid_from', 'valid_to',
            'sort_order', 'is_active', 'created_at'
        ]


class UserQuestProgressSerializer(serializers.ModelSerializer):
    quest = QuestDefinitionSerializer(read_only=True)
    progress_percent = serializers.SerializerMethodField()

    class Meta:
        model = UserQuestProgress
        fields = [
            'id', 'quest', 'current_value', 'status',
            'period_start', 'period_end', 'completed_at',
            'claimed_at', 'updated_at', 'progress_percent'
        ]

    def get_progress_percent(self, obj) -> int:
        if not obj.quest or obj.quest.target_value <= 0:
            return 0
        return min(100, int((obj.current_value / obj.quest.target_value) * 100))


class QuestClaimLogSerializer(serializers.ModelSerializer):
    item_granted = RewardItemSerializer(read_only=True)

    class Meta:
        model = QuestClaimLog
        fields = [
            'id', 'quest_id', 'period_start', 'exp_granted',
            'coins_granted', 'item_granted', 'item_quantity_granted', 'claimed_at'
        ]



