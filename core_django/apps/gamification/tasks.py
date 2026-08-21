from celery import shared_task
from django.utils import timezone
from datetime import timedelta
from .models import UserStreak, DailyTarget, StudyHistory, DailyActivity
from django.db import transaction

@shared_task
def calculate_daily_streaks():
    # Use timezone.now() which is set to Asia/Ho_Chi_Minh
    today = timezone.now().date()
    yesterday = today - timedelta(days=1)

    # 1. Process users who studied yesterday
    histories_yesterday = StudyHistory.objects.filter(study_date=yesterday).select_related('user', 'user__streak', 'user__daily_target')
    
    streaks_to_update = []
    activities_to_create = []

    for history in histories_yesterday:
        user = history.user
        target = user.daily_target
        streak, _ = UserStreak.objects.get_or_create(user=user)
        
        is_met = False
        if target.target_type == 'words' and history.vocabulary_learned >= target.target_words:
            is_met = True
        elif target.target_type == 'duration' and history.study_duration_seconds >= (target.target_duration * 60):
            is_met = True
        
        if is_met:
            streak.current_streak += 1
            if streak.current_streak > streak.max_streak:
                streak.max_streak = streak.current_streak
            
            # Emit quest action signal for streak_days
            try:
                from .quest_signals import quest_action_signal
                quest_action_signal.send(
                    sender='streak_days',
                    user=user,
                    trigger_type='streak_days',
                    amount=streak.current_streak,
                    lang='all'
                )
            except Exception as sig_err:
                pass
        else:
            streak.current_streak = 0
            
        streaks_to_update.append(streak)
        activities_to_create.append(
            DailyActivity(user=user, activity_date=yesterday, is_target_met=is_met)
        )

    # 2. Process users who DID NOT study yesterday but have current_streak > 0 (they missed a day)
    users_studied_yesterday_ids = [h.user.id for h in histories_yesterday]
    streaks_to_reset = UserStreak.objects.filter(current_streak__gt=0).exclude(user_id__in=users_studied_yesterday_ids)

    for streak in streaks_to_reset:
        streak.current_streak = 0
        streaks_to_update.append(streak)
        activities_to_create.append(
            DailyActivity(user=streak.user, activity_date=yesterday, is_target_met=False)
        )

    # Bulk update and create to optimize DB hits
    with transaction.atomic():
        if streaks_to_update:
            UserStreak.objects.bulk_update(streaks_to_update, ['current_streak', 'max_streak'])
        if activities_to_create:
            DailyActivity.objects.bulk_create(activities_to_create, ignore_conflicts=True)

    return f"Processed {len(histories_yesterday)} active users, reset {streaks_to_reset.count()} inactive streaks."


@shared_task
def weekly_coin_refill():
    """
    ╔══════════════════════════════════════════════╗
    ║  MASTER TASK — Chạy mỗi Thứ 2 (Celery Beat) ║
    ╚══════════════════════════════════════════════╝
    
    Chỉ quét DB để thu thập danh sách (user_id, tier).
    KHÔNG lock row, KHÔNG ghi dữ liệu.
    Dispatch sub-tasks cho Workers xử lý song song.
    """
    from apps.subscriptions.models import UserSubscription
    from django.contrib.auth import get_user_model
    import logging
    
    logger = logging.getLogger(__name__)
    dispatched = 0
    
    # 1. Users có subscription
    for sub in UserSubscription.objects.values_list('user_id', 'tier', 'is_active').iterator(chunk_size=1000):
        user_id, tier, is_active = sub
        effective_tier = tier if is_active else 'Free'
        refill_individual_wallet_task.delay(str(user_id), effective_tier)
        dispatched += 1
    
    # 2. Users chưa có subscription (= Free)
    User = get_user_model()
    users_without_sub = User.objects.filter(
        subscription__isnull=True
    ).values_list('id', flat=True).iterator(chunk_size=1000)
    
    for user_id in users_without_sub:
        refill_individual_wallet_task.delay(str(user_id), 'Free')
        dispatched += 1
    
    logger.info(f"Weekly refill master dispatched {dispatched} sub-tasks")
    return f"Dispatched {dispatched} refill sub-tasks"


@shared_task(bind=True, max_retries=2, default_retry_delay=10)
def refill_individual_wallet_task(self, user_id: str, tier: str):
    """
    ╔═══════════════════════════════════════════╗
    ║  WORKER SUB-TASK — 1 user, cả 2 ví       ║
    ╚═══════════════════════════════════════════╝
    
    Lock scope: 1 row × vài ms. Xử lý song song bởi N workers.
    """
    from django.contrib.auth import get_user_model
    from .coin_service import CoinService
    import logging
    
    logger = logging.getLogger(__name__)
    User = get_user_model()
    try:
        user = User.objects.get(id=user_id)
    except User.DoesNotExist:
        logger.warning(f"User {user_id} not found for weekly refill")
        return
    
    try:
        for lang in ['zh', 'en']:
            CoinService.apply_weekly_refill_for_wallet(user, lang, tier)
    except Exception as e:
        logger.error(f"Failed refill for user {user_id} (tier={tier}): {e}", exc_info=True)
        raise self.retry(exc=e)


@shared_task(bind=True, max_retries=2, default_retry_delay=10, queue='queue_default')
def process_chat_exp(self, payload: dict) -> dict:
    """
    Celery task xử lý EXP từ chat AI.
    
    Idempotency 3 lớp:
      Lớp 1: Redis SET NX lock (fast-fail, 5 phút TTL) qua cache.add()
      Lớp 2: EXPTransaction.idempotency_key UNIQUE constraint
      Lớp 3: LevelRewardLog unique_together
    """
    from django.core.cache import cache
    from django.contrib.auth import get_user_model
    from django.db import IntegrityError
    from .leveling_service import LevelingService
    import logging

    logger = logging.getLogger(__name__)
    User = get_user_model()
    
    message_id = payload.get('message_id')
    user_id = payload.get('user_id')
    lang = payload.get('lang')
    relation_type = payload.get('relation_type', 'peer')
    is_reward = payload.get('is_reward', 'neutral')  # 'reward' / 'punish' / 'neutral'
    joy = float(payload.get('joy', 0.5))
    sad = float(payload.get('sad', 0.1))
    
    if not message_id or not user_id or not lang:
        logger.error(f"Invalid chat EXP payload: {payload}")
        return {'status': 'error', 'reason': 'missing_fields'}
    
    # ── Lớp 1: Redis Dedup Lock ──
    # cache.add() trả về True nếu key chưa tồn tại và set thành công.
    # An toàn trên mọi cache backend của Django (Memcached, django-redis, ...)
    dedup_key = f"exp_dedup:CHAT:{user_id}:{lang}:{message_id}"
    try:
        lock_acquired = cache.add(dedup_key, '1', timeout=300)
    except Exception as cache_err:
        logger.warning(f"Cache.add failed, bypassing Lớp 1 cache check: {cache_err}")
        lock_acquired = True  # Nếu Redis lỗi, bypass Lớp 1 và dựa vào Lớp 2 (Postgres unique key) để an toàn
    
    if not lock_acquired:
        logger.warning(
            f"Redis dedup hit for message_id={message_id}. "
            f"Task already processed or in-progress. Skipping."
        )
        return {'status': 'skipped', 'reason': 'redis_dedup'}
    
    try:
        user = User.objects.get(id=user_id)
        
        # Tính EXP tổng hợp (net exp)
        SUPERIOR_ROLES = {'master', 'professor', 'interviewer'}
        is_superior = relation_type in SUPERIOR_ROLES
        
        exp_amount = LevelingService.calculate_chat_exp(
            relation_type, is_reward, joy, sad
        )
        
        # Xác định source_type và idempotency key dựa trên việc thưởng, phạt hay bình thường
        if is_reward == 'reward':
            source_type = 'CHAT_REWARD'
        elif is_reward == 'punish':
            source_type = 'CHAT_PUNISH'
        else:
            source_type = 'CHAT_SUPERIOR' if is_superior else 'CHAT_PEER'
            
        idemp_key = f"{source_type}:{user_id}:{lang}:{message_id}"
        
        # Thực hiện 1 giao dịch EXP hợp nhất duy nhất
        result = LevelingService.add_exp(
            user=user, lang=lang, amount=exp_amount,
            source_type=source_type,
            idempotency_key=idemp_key,
            reference_id=message_id,
            note=f'Chat EXP ({relation_type}, is_reward={is_reward}, joy={joy}, sad={sad})'
        )
        
        # WebSocket notification nếu level up
        if result.get('leveled_up') and not result.get('already_processed'):
            from core_project.ws_utils import ws_notify
            ws_notify(
                user_id=user_id,
                event_type='level_up',
                title=f'Chúc mừng! Bạn đã đạt Level {result["level_after"]}!',
                payload={
                    'lang': lang,
                    'level_before': result['level_before'],
                    'level_after': result['level_after'],
                    'rewards': result.get('rewards_granted', []),
                },
                persist=True,
            )
        
        # WebSocket notification cho EXP change
        if not result.get('already_processed'):
            from core_project.ws_utils import ws_notify
            net_change = exp_amount
            event_type = 'exp_gain' if net_change > 0 else 'exp_deduct'
            lang_label = 'tiếng Trung' if lang == 'zh' else 'tiếng Anh'
            if net_change > 0:
                title = f"Nhận được +{net_change} EXP {lang_label}"
            else:
                title = f"Bị trừ {abs(net_change)} EXP {lang_label}"
            
            ws_notify(
                user_id=user_id,
                event_type=event_type,
                title=title,
                payload={
                    'lang': lang,
                    'amount': net_change,
                    'source': 'chat',
                },
                persist=False,
            )

        # ── Phát Quest Action Signal cho Chat AI ──
        if not result.get('already_processed'):
            try:
                from .quest_signals import quest_action_signal
                quest_action_signal.send(
                    sender='chat_messages',
                    user=user,
                    trigger_type='chat_messages',
                    amount=1,
                    lang=lang
                )
            except Exception as sig_err:
                logger.debug(f"Could not send chat_messages quest signal: {sig_err}")
        
        return {'status': 'success', **result}
        
    except IntegrityError:
        # Lớp 2 đã chặn — không retry, trả về skipped
        logger.warning(f"DB IntegrityError for message_id={message_id}. Already processed.")
        return {'status': 'skipped', 'reason': 'db_idempotency'}
    except User.DoesNotExist:
        logger.error(f"User {user_id} not found for chat EXP.")
        return {'status': 'error', 'reason': 'user_not_found'}
    except Exception as e:
        logger.error(f"Failed to process chat EXP: {e}", exc_info=True)
        # Xóa Redis lock để cho phép retry
        try:
            cache.delete(dedup_key)
        except Exception:
            pass
        raise self.retry(exc=e)


@shared_task
def cleanup_expired_quests():
    """
    Celery task chạy định kỳ lúc nửa đêm để dọn dẹp các quest đã hết hạn chu kỳ.
    - Không batch tạo trước (Lazy Initialization xử lý).
    - Vô hiệu hóa các event quest đã quá valid_to.
    """
    from .models import UserQuestProgress, QuestDefinition
    import logging
    
    logger = logging.getLogger(__name__)
    today = timezone.localdate()
    now = timezone.now()

    expired_events = QuestDefinition.objects.filter(
        quest_type='event',
        is_active=True,
        valid_to__lt=now
    )
    expired_event_count = expired_events.count()
    if expired_event_count > 0:
        expired_events.update(is_active=False)

    logger.info(f"Cleanup expired quests completed. Deactivated {expired_event_count} expired event quests.")
    return f"Deactivated {expired_event_count} event quests."



