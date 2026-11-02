from django.test import TestCase, TransactionTestCase
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient
from unittest.mock import patch, MagicMock
import uuid
import threading
import time

from apps.gamification.models import (
    CoinWallet, CoinTransaction, CoinConfig, 
    StudySession, StudySessionCard, CoinPurchaseOrder,
    RewardItem, UserInventory
)
from apps.gamification.coin_service import CoinService, InsufficientCoinsError
from apps.subscriptions.models import UserSubscription, SubscriptionPlan
from apps.flashcard_exercises.models import FlashcardExercise
from apps.xiaoyue_chat.models import ChatPersona

User = get_user_model()


class CoinServiceUnitTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser",
            email="testuser@example.com",
            password="testpassword"
        )
        # Create standard CoinConfigs
        CoinConfig.objects.get_or_create(
            tier='Free',
            weekly_refill_cap=5,
            initial_coins_zh=0,
            words_per_coin=5,
            chat_create_cost=5,
            chat_message_cost=1
        )
        CoinConfig.objects.get_or_create(
            tier='Plus',
            weekly_refill_cap=20,
            initial_coins_zh=0,
            words_per_coin=5,
            chat_create_cost=5,
            chat_message_cost=1
        )
        CoinConfig.objects.get_or_create(
            tier='Pro',
            weekly_refill_cap=30,
            initial_coins_zh=0,
            words_per_coin=5,
            chat_create_cost=5,
            chat_message_cost=1
        )

        # Clear wallets created by signal to control tests
        CoinWallet.objects.filter(user=self.user).delete()

    def test_spend_paid_only(self):
        """TC-UNIT-01: Tiêu điểm chỉ từ nguồn Paid (Đủ Paid)"""
        wallet = CoinWallet.objects.create(user=self.user, lang='en', paid_balance=10, free_balance=5)
        txns = CoinService.spend_coins(self.user, 'en', 3, 'SPEND_CHAT_MSG')
        
        wallet.refresh_from_db()
        self.assertEqual(wallet.paid_balance, 7)
        self.assertEqual(wallet.free_balance, 5)
        
        self.assertEqual(len(txns), 1)
        self.assertEqual(txns[0].balance_type, 'paid')
        self.assertEqual(txns[0].amount, -3)

    def test_spend_free_only(self):
        """TC-UNIT-02: Tiêu điểm chỉ từ nguồn Free (Hết Paid)"""
        wallet = CoinWallet.objects.create(user=self.user, lang='en', paid_balance=0, free_balance=10)
        txns = CoinService.spend_coins(self.user, 'en', 4, 'SPEND_CHAT_MSG')
        
        wallet.refresh_from_db()
        self.assertEqual(wallet.paid_balance, 0)
        self.assertEqual(wallet.free_balance, 6)
        
        self.assertEqual(len(txns), 1)
        self.assertEqual(txns[0].balance_type, 'free')
        self.assertEqual(txns[0].amount, -4)

    def test_spend_split_audit_trail(self):
        """TC-UNIT-03: Tiêu điểm phân tách nguồn (Split Giao Dịch)"""
        wallet = CoinWallet.objects.create(user=self.user, lang='en', paid_balance=3, free_balance=5)
        txns = CoinService.spend_coins(self.user, 'en', 5, 'SPEND_CHAT_MSG')
        
        wallet.refresh_from_db()
        self.assertEqual(wallet.paid_balance, 0)
        self.assertEqual(wallet.free_balance, 3)
        
        self.assertEqual(len(txns), 2)
        
        # Check first txn (paid source)
        paid_txn = next(t for t in txns if t.balance_type == 'paid')
        self.assertEqual(paid_txn.amount, -3)
        
        # Check second txn (free source)
        free_txn = next(t for t in txns if t.balance_type == 'free')
        self.assertEqual(free_txn.amount, -2)
        
        # Ensure group_id is identical
        self.assertEqual(paid_txn.group_id, free_txn.group_id)

    def test_spend_insufficient(self):
        """TC-UNIT-04: Xử lý khi không đủ số dư (Insufficient Balance)"""
        wallet = CoinWallet.objects.create(user=self.user, lang='en', paid_balance=2, free_balance=2)
        
        with self.assertRaises(InsufficientCoinsError):
            CoinService.spend_coins(self.user, 'en', 5, 'SPEND_CHAT_MSG')
            
        wallet.refresh_from_db()
        self.assertEqual(wallet.paid_balance, 2)
        self.assertEqual(wallet.free_balance, 2)

    def test_earn_coins(self):
        """TC-UNIT-05: Tích lũy điểm thưởng từ việc học"""
        wallet = CoinWallet.objects.create(user=self.user, lang='zh', paid_balance=0, free_balance=0)
        txn, earned, is_capped = CoinService.earn_coins(self.user, 'zh', 3)
        
        wallet.refresh_from_db()
        self.assertEqual(wallet.free_balance, 3)
        self.assertEqual(wallet.paid_balance, 0)
        self.assertEqual(txn.transaction_type, 'EARN_STUDY')
        self.assertEqual(txn.balance_type, 'free')
        self.assertEqual(txn.amount, 3)
        self.assertEqual(earned, 3)
        self.assertFalse(is_capped)

    def test_refund_coins(self):
        """TC-UNIT-06: Hoàn trả điểm lỗi (Refund)"""
        wallet = CoinWallet.objects.create(user=self.user, lang='zh', paid_balance=0, free_balance=0)
        txn = CoinService.refund_coins(self.user, 'zh', 5)
        
        wallet.refresh_from_db()
        self.assertEqual(wallet.paid_balance, 5)
        self.assertEqual(wallet.free_balance, 0)
        self.assertEqual(txn.transaction_type, 'REFUND')
        self.assertEqual(txn.balance_type, 'paid')
        self.assertEqual(txn.amount, 5)

    def test_add_purchased_coins(self):
        """TC-UNIT-07: Mua coin qua cổng thanh toán (Purchase)"""
        wallet = CoinWallet.objects.create(user=self.user, lang='en', paid_balance=0, free_balance=0)
        txn = CoinService.add_purchased_coins(self.user, 'en', 50)
        
        wallet.refresh_from_db()
        self.assertEqual(wallet.paid_balance, 50)
        self.assertEqual(wallet.free_balance, 0)
        self.assertEqual(txn.transaction_type, 'PURCHASE')
        self.assertEqual(txn.balance_type, 'paid')
        self.assertEqual(txn.amount, 50)

    def test_defensive_legacy_user(self):
        """TC-UNIT-08: Defensive Programming với Legacy User"""
        # User self.user currently has NO CoinWallet records because they were deleted in setUp.
        self.assertFalse(CoinWallet.objects.filter(user=self.user, lang='zh').exists())
        
        # Call earn_coins which will run _get_wallet_for_update()
        CoinService.earn_coins(self.user, 'zh', 5)
        
        # Verify wallet created with default values
        self.assertTrue(CoinWallet.objects.filter(user=self.user, lang='zh').exists())
        wallet = CoinWallet.objects.get(user=self.user, lang='zh')
        self.assertEqual(wallet.free_balance, 5)
        self.assertEqual(wallet.paid_balance, 0)

    def test_lang_isolation(self):
        """TC-UNIT-09: Tách biệt số dư theo ngôn ngữ (lang)"""
        wallet_zh = CoinWallet.objects.create(user=self.user, lang='zh', paid_balance=5, free_balance=5)
        wallet_en = CoinWallet.objects.create(user=self.user, lang='en', paid_balance=5, free_balance=5)
        
        # Earn on zh
        CoinService.earn_coins(self.user, 'zh', 10)
        wallet_zh.refresh_from_db()
        wallet_en.refresh_from_db()
        self.assertEqual(wallet_zh.free_balance, 15)
        self.assertEqual(wallet_en.free_balance, 5)  # unchanged
        
        # Spend on en
        CoinService.spend_coins(self.user, 'en', 2, 'SPEND_CHAT_MSG')
        wallet_zh.refresh_from_db()
        wallet_en.refresh_from_db()
        self.assertEqual(wallet_zh.paid_balance, 5)  # unchanged
        self.assertEqual(wallet_en.paid_balance, 3)

    def test_earn_coins_daily_limit_capped(self):
        """TC-UNIT-10: Kiểm tra giới hạn trần kiếm free coin mỗi ngày"""
        # Configure a daily limit of 10 for Free tier
        config = CoinConfig.objects.get(tier='Free')
        config.daily_free_earn_limit = 10
        config.save()

        wallet = CoinWallet.objects.create(user=self.user, lang='zh', paid_balance=0, free_balance=0)

        # 1. Earn 4 coins (well below limit of 10)
        txn1, earned1, is_capped1 = CoinService.earn_coins(self.user, 'zh', 4)
        self.assertEqual(earned1, 4)
        self.assertFalse(is_capped1)
        self.assertIsNotNone(txn1)
        
        wallet.refresh_from_db()
        self.assertEqual(wallet.free_balance, 4)

        # 2. Earn 8 coins (this should hit the cap of 10, earning only 6 instead of 8)
        txn2, earned2, is_capped2 = CoinService.earn_coins(self.user, 'zh', 8)
        self.assertEqual(earned2, 6)
        self.assertTrue(is_capped2)
        self.assertIsNotNone(txn2)
        
        wallet.refresh_from_db()
        self.assertEqual(wallet.free_balance, 10)

        # 3. Earn another 5 coins (already hit limit, should return None, 0, True)
        txn3, earned3, is_capped3 = CoinService.earn_coins(self.user, 'zh', 5)
        self.assertIsNone(txn3)
        self.assertEqual(earned3, 0)
        self.assertTrue(is_capped3)

        wallet.refresh_from_db()
        self.assertEqual(wallet.free_balance, 10)  # Unchanged

    @patch('django.core.cache.cache.get')
    @patch('django.core.cache.cache.set')
    def test_redis_counter_fallback(self, mock_cache_set, mock_cache_get):
        """TC-UNIT-11: Fallback về DB khi Redis bị cache miss/sự cố"""
        # Configure limit
        config = CoinConfig.objects.get(tier='Free')
        config.daily_free_earn_limit = 10
        config.save()

        # Simulate cache miss by returning None
        mock_cache_get.return_value = None

        wallet = CoinWallet.objects.create(user=self.user, lang='zh', paid_balance=0, free_balance=0)
        
        # Earn 3 coins
        txn, earned, is_capped = CoinService.earn_coins(self.user, 'zh', 3)
        self.assertEqual(earned, 3)
        self.assertFalse(is_capped)

        # Check that cache set was called to cache the sum
        mock_cache_set.assert_any_call(
            f"user:daily_earned:{self.user.id}:zh:{timezone.now().date().isoformat()}",
            0,  # Initially 0 sum from DB
            timeout=86400
        )

    def test_apply_initial_coins(self):
        """Kiểm tra việc cấp coin khởi tạo cho user mới dựa theo tier"""
        pro_config = CoinConfig.objects.get(tier='Pro')
        pro_config.initial_coins_zh = 30
        pro_config.save()

        wallet_zh = CoinWallet.objects.create(user=self.user, lang='zh', paid_balance=0, free_balance=0)

        CoinService.apply_initial_coins(self.user, 'Pro')

        wallet_zh.refresh_from_db()

        self.assertEqual(wallet_zh.paid_balance, 30)

        txns_zh = CoinTransaction.objects.filter(wallet=wallet_zh, transaction_type='ADMIN_ADJUST')
        self.assertEqual(txns_zh.count(), 1)
        self.assertEqual(txns_zh.first().amount, 30)


class GamificationAPIIntegrationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username="testuser",
            email="testuser@example.com",
            password="testpassword"
        )
        self.client.force_authenticate(user=self.user)
        
        # Setup Free tier subscription configs
        CoinConfig.objects.get_or_create(
            tier='Free',
            weekly_refill_cap=5,
            initial_coins_zh=0,
            words_per_coin=5,
            chat_create_cost=5,
            chat_message_cost=1
        )
        
        # Create some flashcard exercises to simulate study cards
        self.exercise1 = FlashcardExercise.objects.create(word="学习", lang="zh", exercise_type="reading", content={})
        self.exercise2 = FlashcardExercise.objects.create(word="汉语", lang="zh", exercise_type="reading", content={})
        self.exercise3 = FlashcardExercise.objects.create(word="写字", lang="zh", exercise_type="reading", content={})
        self.exercise4 = FlashcardExercise.objects.create(word="说话", lang="zh", exercise_type="reading", content={})
        self.exercise5 = FlashcardExercise.objects.create(word="听力", lang="zh", exercise_type="reading", content={})
        self.exercise6 = FlashcardExercise.objects.create(word="阅读", lang="zh", exercise_type="reading", content={})
        self.exercise7 = FlashcardExercise.objects.create(word="词典", lang="zh", exercise_type="reading", content={})

    def test_study_session_earn_coins(self):
        """TC-API-01: Luồng hoàn thành phiên học và nhận điểm thưởng"""
        card_ids = [
            str(self.exercise1.id), str(self.exercise2.id), str(self.exercise3.id),
            str(self.exercise4.id), str(self.exercise5.id), str(self.exercise6.id),
            str(self.exercise7.id)
        ]
        # Create session
        url_create = reverse('create-study-session')
        res_create = self.client.post(url_create, {"card_ids": card_ids, "lang": "zh"}, format='json')
        self.assertEqual(res_create.status_code, status.HTTP_201_CREATED)
        session_id = res_create.data['session_id']
        
        # Verify that patching card is 404 (removed from routes)
        url_card = f"/api/v1/gamification/study-session/{session_id}/cards/{card_ids[0]}/"
        res_card = self.client.patch(url_card, {"status": "memorized"}, format='json')
        self.assertEqual(res_card.status_code, status.HTTP_404_NOT_FOUND)

        # Buffer locally and finish session with card_results in body
        card_results = [{"card_id": cid, "status": "memorized"} for cid in card_ids]
        url_finish = reverse('finish-study-session', kwargs={'session_id': session_id})
        res_finish = self.client.post(url_finish, {"card_results": card_results}, format='json')
        
        self.assertEqual(res_finish.status_code, status.HTTP_200_OK)
        self.assertEqual(res_finish.data['coins_earned'], 1)  # 7 // 5 = 1 coin
        self.assertEqual(res_finish.data['wallet_balances']['zh']['free'], 1)
        
        # Check database
        session = StudySession.objects.get(id=session_id)
        self.assertEqual(session.status, 'FINISHED')
        self.assertEqual(session.coins_earned, 1)

    def test_study_session_zero_coins(self):
        """TC-API-02: Hoàn thành phiên học nhưng không đủ số từ tối thiểu để đổi điểm"""
        card_ids = [str(self.exercise1.id), str(self.exercise2.id), str(self.exercise3.id)]
        
        url_create = reverse('create-study-session')
        res_create = self.client.post(url_create, {"card_ids": card_ids, "lang": "zh"}, format='json')
        session_id = res_create.data['session_id']
        
        # Buffer locally and finish
        card_results = [{"card_id": cid, "status": "memorized"} for cid in card_ids]
        url_finish = reverse('finish-study-session', kwargs={'session_id': session_id})
        res_finish = self.client.post(url_finish, {"card_results": card_results}, format='json')
        
        self.assertEqual(res_finish.status_code, status.HTTP_200_OK)
        self.assertEqual(res_finish.data['coins_earned'], 0)  # 3 // 5 = 0
        self.assertEqual(res_finish.data['wallet_balances']['zh']['free'], 0)

    def test_study_session_updates_words_and_history(self):
        """TC-API-03: Hoàn thành phiên học cập nhật trạng thái từ vựng đã thuộc và lịch sử học tập"""
        from apps.notes.models import Notebook, Word
        from apps.gamification.models import StudyHistory

        notebook = Notebook.objects.create(user=self.user, name="Sổ tay test", lang="zh")
        word1 = Word.objects.create(notebook=notebook, vocabulary="学习", is_mastered=False)
        word2 = Word.objects.create(notebook=notebook, vocabulary="汉语", is_mastered=False)

        card_ids = [str(word1.id), str(word2.id)]
        
        # Create session
        url_create = reverse('create-study-session')
        res_create = self.client.post(url_create, {"card_ids": card_ids, "lang": "zh"}, format='json')
        session_id = res_create.data['session_id']

        # Finish session with cards marked as memorized
        card_results = [
            {"card_id": str(word1.id), "status": "memorized"},
            {"card_id": str(word2.id), "status": "memorized"}
        ]
        url_finish = reverse('finish-study-session', kwargs={'session_id': session_id})
        res_finish = self.client.post(url_finish, {"card_results": card_results}, format='json')
        self.assertEqual(res_finish.status_code, status.HTTP_200_OK)

        # 1. Verify words are marked as mastered in the database
        word1.refresh_from_db()
        word2.refresh_from_db()
        self.assertTrue(word1.is_mastered)
        self.assertTrue(word2.is_mastered)

        # 2. Verify StudyHistory vocabulary_learned count is updated
        history = StudyHistory.objects.get(user=self.user, study_date=timezone.localdate())
        self.assertEqual(history.vocabulary_learned, 2)

    def test_study_session_double_finish(self):
        """TC-API-06: Luồng kết thúc phiên học 2 lần (Double-Finish Study Session)"""
        card_ids = [str(self.exercise1.id), str(self.exercise2.id), str(self.exercise3.id),
                    str(self.exercise4.id), str(self.exercise5.id)]
        
        url_create = reverse('create-study-session')
        res_create = self.client.post(url_create, {"card_ids": card_ids, "lang": "zh"}, format='json')
        session_id = res_create.data['session_id']
        
        # Buffer locally and finish first time
        card_results = [{"card_id": cid, "status": "memorized"} for cid in card_ids]
        url_finish = reverse('finish-study-session', kwargs={'session_id': session_id})
        res_finish_1 = self.client.post(url_finish, {"card_results": card_results}, format='json')
        self.assertEqual(res_finish_1.status_code, status.HTTP_200_OK)
        self.assertEqual(res_finish_1.data['coins_earned'], 1) # 5 // 5 = 1
        
        # Finish session second time
        res_finish_2 = self.client.post(url_finish, {"card_results": card_results}, format='json')
        self.assertEqual(res_finish_2.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("already finished", res_finish_2.data["error"])
        
        # Verify wallet did not get second coin
        wallet = CoinWallet.objects.get(user=self.user, lang='zh')
        self.assertEqual(wallet.free_balance, 1)  # Remains 1, not 2

    def test_coin_config_view(self):
        url = reverse('coin-config')
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['weekly_refill_cap'], 5)
        self.assertEqual(res.data['words_per_coin'], 5)
        self.assertEqual(res.data['chat_create_cost'], 5)
        self.assertEqual(res.data['chat_message_cost'], 1)

    def test_coin_purchase_status_view(self):
        order = CoinPurchaseOrder.objects.create(
            user=self.user,
            lang='zh',
            coin_amount=50,
            price=25000,
            order_code='ORDCWEB_TEST',
            transfer_content='CNEN ORDCWEB_TEST',
            status='PENDING',
            expires_at=timezone.now() + timezone.timedelta(minutes=15)
        )
        url = reverse('coin-purchase-status', kwargs={'order_id': order.id})
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['status'], 'PENDING')
        self.assertEqual(res.data['coin_amount'], 50)




class ChatAPIIntegrationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username="testuser",
            email="testuser@example.com",
            password="testpassword"
        )
        self.client.force_authenticate(user=self.user)
        
        CoinConfig.objects.get_or_create(
            tier='Free',
            weekly_refill_cap=5,
            initial_coins_zh=0,
            words_per_coin=5,
            chat_create_cost=5,
            chat_message_cost=1
        )
        
        # Clean default wallet
        CoinWallet.objects.filter(user=self.user).delete()

    def test_create_persona_success(self):
        """TC-API-03: Tạo AI Persona thành công (Khấu trừ điểm)"""
        # Give enough coins
        wallet = CoinWallet.objects.create(user=self.user, lang='zh', paid_balance=10, free_balance=0)
        
        url = reverse('xiaoyue-chat-persona')
        data = {
            "user_name": "Sư đệ",
            "gender": "male",
            "birth_year": 2000,
            "context_setting": "wuxia",
            "learning_language": "zh",
            "user_level": "Beginner",
            "relation_choice": "master"
        }
        
        with patch('apps.xiaoyue_chat.tasks.generate_persona_avatar_task.delay') as mock_avatar_task:
            res = self.client.post(url, data, format='json')
            self.assertEqual(res.status_code, status.HTTP_201_CREATED)
            
        wallet.refresh_from_db()
        self.assertEqual(wallet.paid_balance, 5) # 10 - 5 = 5

    def test_create_persona_insufficient(self):
        """TC-API-04: Tạo AI Persona thất bại do không đủ điểm"""
        # User has only 3 coins
        CoinWallet.objects.create(user=self.user, lang='zh', paid_balance=3, free_balance=0)
        
        url = reverse('xiaoyue-chat-persona')
        data = {
            "user_name": "Sư huynh",
            "gender": "male",
            "birth_year": 2000,
            "context_setting": "modern",
            "learning_language": "zh",
            "user_level": "Beginner",
            "relation_choice": "default"
        }
        res = self.client.post(url, data, format='json')
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn("Không đủ Linh Thạch", res.data["detail"])
        
        # Verify no persona created
        self.assertEqual(ChatPersona.objects.filter(user=self.user).count(), 0)

    @patch('apps.xiaoyue_chat.views.run_ai_chat_turn.apply_async')
    def test_send_chat_success(self, mock_dispatch):
        """TC-API-05: Gửi tin nhắn AI thành công"""
        wallet = CoinWallet.objects.create(user=self.user, lang='zh', paid_balance=2, free_balance=0)
        
        # Create persona first
        persona = ChatPersona.objects.create(
            user=self.user,
            agent_name="小月",
            personality_type="gentle",
            personality_desc="",
            avatar_emoji="🌸",
            learning_language="zh",
            user_level="Beginner"
        )
        
        url = reverse('xiaoyue-chat-send')
        data = {
            "user_text": "你好",
            "persona_id": str(persona.id)
        }
        
        res = self.client.post(url, data, format='json')
        self.assertEqual(res.status_code, status.HTTP_202_ACCEPTED)
        
        # Verification
        wallet.refresh_from_db()
        self.assertEqual(wallet.paid_balance, 1) # 2 - 1 = 1
        mock_dispatch.assert_called_once()


class AsyncTasksAndLifecycleTests(TestCase):
    def setUp(self):
        # Create configs
        CoinConfig.objects.get_or_create(tier='Free', weekly_refill_cap=5)
        CoinConfig.objects.get_or_create(tier='Plus', weekly_refill_cap=20)
        CoinConfig.objects.get_or_create(tier='Pro', weekly_refill_cap=30)
        CoinConfig.objects.get_or_create(tier='Premium', weekly_refill_cap=50)

        # Create plans
        SubscriptionPlan.objects.get_or_create(tier='Premium', price=50000, vat=10)
        SubscriptionPlan.objects.get_or_create(tier='Pro', price=30000, vat=10)

    @patch('apps.gamification.tasks.refill_individual_wallet_task.delay')
    def test_master_dispatch_count(self, mock_refill_delay):
        """TC-ASYNC-01: Master Task quét đúng đối tượng"""
        # Create 3 users
        u1 = User.objects.create_user(username="u1", email="u1@e.com", password="pwd")
        u2 = User.objects.create_user(username="u2", email="u2@e.com", password="pwd")
        u3 = User.objects.create_user(username="u3", email="u3@e.com", password="pwd")
        
        # u1: Plus sub active
        sub1, _ = UserSubscription.objects.get_or_create(user=u1)
        sub1.tier = 'Plus'
        sub1.is_active = True
        sub1.save()

        # u2: Pro sub inactive
        sub2, _ = UserSubscription.objects.get_or_create(user=u2)
        sub2.tier = 'Pro'
        sub2.is_active = False
        sub2.save()

        # u3: No sub (Free)
        
        # Execute master task
        from apps.gamification.tasks import weekly_coin_refill
        weekly_coin_refill()
        
        # Verify dispatched calls
        # 3 users total, so delay must be called 3 times
        self.assertEqual(mock_refill_delay.call_count, 3)
        
        called_args = [call[0] for call in mock_refill_delay.call_args_list]
        called_user_ids = [args[0] for args in called_args]
        called_tiers = [args[1] for args in called_args]
        
        self.assertIn(str(u1.id), called_user_ids)
        self.assertIn(str(u2.id), called_user_ids)
        self.assertIn(str(u3.id), called_user_ids)
        
        # u1 gets 'Plus', u2 gets 'Free' (because inactive), u3 gets 'Free' (because no sub)
        self.assertEqual(called_tiers[called_user_ids.index(str(u1.id))], 'Plus')
        self.assertEqual(called_tiers[called_user_ids.index(str(u2.id))], 'Free')
        self.assertEqual(called_tiers[called_user_ids.index(str(u3.id))], 'Free')

    def test_worker_refill_below_cap(self):
        """TC-ASYNC-02: Worker Refill - Số dư hiện tại dưới mức Cap"""
        user = User.objects.create_user(username="u2", email="u2@e.com", password="pwd")
        wallet_zh = CoinWallet.objects.get_or_create(user=user, lang='zh')[0]
        wallet_zh.paid_balance = 10
        wallet_zh.save()
        
        from apps.gamification.tasks import refill_individual_wallet_task
        refill_individual_wallet_task(str(user.id), 'Pro')
        
        wallet_zh.refresh_from_db()
        self.assertEqual(wallet_zh.paid_balance, 30) # Refilled to cap=30

    def test_worker_refill_above_cap(self):
        """TC-ASYNC-03: Worker Refill - Số dư hiện tại vượt mức Cap (Do mua thêm)"""
        user = User.objects.create_user(username="u3", email="u3@e.com", password="pwd")
        wallet_zh = CoinWallet.objects.get_or_create(user=user, lang='zh')[0]
        wallet_zh.paid_balance = 25
        wallet_zh.save()
        
        from apps.gamification.tasks import refill_individual_wallet_task
        refill_individual_wallet_task(str(user.id), 'Plus')  # Plus cap=20
        
        wallet_zh.refresh_from_db()
        self.assertEqual(wallet_zh.paid_balance, 25) # Unchanged

    def test_upgrade_tier_refill(self):
        """TC-ASYNC-04: Nâng cấp gói cước thành công (Upgrade)"""
        user = User.objects.create_user(username="u4", email="u4@e.com", password="pwd")
        wallet_zh = CoinWallet.objects.get_or_create(user=user, lang='zh')[0]
        wallet_zh.paid_balance = 0
        wallet_zh.save()
        
        from apps.subscriptions.services import SePayPaymentService
        from apps.subscriptions.models import PaymentOrder
        
        plan = SubscriptionPlan.objects.get(tier='Premium')
        order = PaymentOrder.objects.create(
            user=user,
            target_tier='Premium',
            amount=55000,
            order_code='ORDUPG1',
            expires_at=timezone.now() + timezone.timedelta(days=1)
        )
        
        service = SePayPaymentService()
        service._upgrade_user_subscription(order)
        
        # Verify refilled
        wallet_zh.refresh_from_db()
        self.assertEqual(wallet_zh.paid_balance, 50) # Premium refill cap = 50

    def test_expired_tier_reset(self):
        """TC-ASYNC-05: Hết hạn gói cước (Subscription Expired / Downgrade)"""
        user = User.objects.create_user(username="u5", email="u5@e.com", password="pwd")
        sub, _ = UserSubscription.objects.get_or_create(user=user)
        sub.tier = 'Pro'
        sub.is_active = True
        sub.end_date = timezone.now() - timezone.timedelta(seconds=1)
        sub.save()
        
        wallet = CoinWallet.objects.get_or_create(user=user, lang='zh')[0]
        wallet.paid_balance = 20
        wallet.free_balance = 15
        wallet.save()
        
        # Run expiration task
        from apps.subscriptions.tasks import process_expired_subscriptions
        process_expired_subscriptions()
        
        wallet.refresh_from_db()
        # paid_balance reset to Free cap (5)
        self.assertEqual(wallet.paid_balance, 5)
        # free_balance unchanged
        self.assertEqual(wallet.free_balance, 15)

    @patch('apps.xiaoyue_chat.tasks.get_redis_client')
    def test_refund_on_chat_dispatch_failure(self, mock_redis_func):
        """TC-ASYNC-06: Hoàn trả điểm khi kết nối AI Chat gặp sự cố bất ngờ"""
        user = User.objects.create_user(username="u6", email="u6@e.com", password="pwd")
        wallet = CoinWallet.objects.get_or_create(user=user, lang='zh')[0]
        wallet.paid_balance = 5
        wallet.save()
        
        # Spend 1 coin and get coin_group_id
        txns = CoinService.spend_coins(user, 'zh', 1, 'SPEND_CHAT_MSG')
        coin_group_id = str(txns[0].group_id)
        
        # Verify paid_balance is now 4
        wallet.refresh_from_db()
        self.assertEqual(wallet.paid_balance, 4)
        
        # Mock Redis to throw exception during chat turn execution
        mock_redis = MagicMock()
        mock_redis.incr.side_effect = Exception("Redis Connection Refused")
        mock_redis_func.return_value = mock_redis
        
        from apps.xiaoyue_chat.tasks import run_ai_chat_turn
        
        # Run task - it should catch exception and trigger refund
        with patch('django.db.close_old_connections'), \
             patch('apps.xiaoyue_chat.services.chat_runner.execute_chat_turn', side_effect=Exception("AI error")):
            run_ai_chat_turn(
                user_id=str(user.id),
                user_text="你好",
                persona_id=str(uuid.uuid4()),
                coin_group_id=coin_group_id,
                coin_lang='zh',
                coin_cost=1
            )
        
        # Check refund complete
        wallet.refresh_from_db()
        self.assertEqual(wallet.paid_balance, 5)


class ConcurrencyAndEdgeCaseTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="conuser",
            email="conuser@e.com",
            password="pwd"
        )
        
        # Setup configs
        CoinConfig.objects.get_or_create(
            tier='Free',
            weekly_refill_cap=5,
            initial_coins_zh=0,
            words_per_coin=5,
            chat_create_cost=5,
            chat_message_cost=1
        )
        
        CoinWallet.objects.filter(user=self.user).delete()

    def test_concurrent_spend_race_condition(self):
        """TC-EDGE-01: Race Condition khi tiêu điểm đồng thời (Concurrent Spend)"""
        wallet = CoinWallet.objects.create(user=self.user, lang='zh', paid_balance=1, free_balance=0)
        
        errors = []
        successes = []
        
        def attempt_spend():
            try:
                # Attempt to spend 1 coin
                CoinService.spend_coins(self.user, 'zh', 1, 'SPEND_CHAT_MSG')
                successes.append(1)
            except InsufficientCoinsError as e:
                errors.append(e)
            except Exception as ex:
                errors.append(ex)
                
        # Fire 2 threads concurrently
        t1 = threading.Thread(target=attempt_spend)
        t2 = threading.Thread(target=attempt_spend)
        
        t1.start()
        t2.start()
        
        t1.join()
        t2.join()
        
        wallet.refresh_from_db()
        
        # Exactly one thread should succeed, and one should fail with InsufficientCoinsError
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(errors), 1)
        self.assertTrue(isinstance(errors[0], InsufficientCoinsError))
        self.assertEqual(wallet.paid_balance, 0)
        self.assertEqual(wallet.free_balance, 0)

    @patch('apps.subscriptions.services.SePayPaymentService.verify_webhook_signature')
    def test_sepay_webhook_coin_purchase(self, mock_verify):
        """TC-EDGE-02: Đồng bộ cổng thanh toán SePay Webhook"""
        mock_verify.return_value = True
        
        wallet = CoinWallet.objects.get_or_create(user=self.user, lang='zh')[0]
        wallet.paid_balance = 0
        wallet.save()
        
        # Create coin purchase order
        order = CoinPurchaseOrder.objects.create(
            user=self.user,
            lang='zh',
            coin_amount=50,
            price=25000,
            order_code='ORDCWEB1234',
            transfer_content='CNEN ORDCWEB1234',
            status='PENDING',
            expires_at=timezone.now() + timezone.timedelta(minutes=15)
        )
        
        # Post webhook
        client = APIClient()
        url = reverse('sepay-webhook')
        payload = {
            "transferType": "in",
            "content": "CNEN ORDCWEB1234",
            "transferAmount": 25000,
            "id": "sepay_txn_12345",
            "referenceCode": "bank_ref_9999"
        }
        
        # We need headers for webhook verification mock to succeed
        headers = {
            'HTTP_X_SEPAY_SIGNATURE': 'fake-sig',
            'HTTP_X_SEPAY_TIMESTAMP': '12345678'
        }
        
        response = client.post(url, payload, format='json', **headers)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        
        # Verify order state
        order.refresh_from_db()
        self.assertEqual(order.status, 'PAID')
        self.assertEqual(order.sepay_transaction_id, 'sepay_txn_12345')
        
        # Verify coins added to wallet
        wallet.refresh_from_db()
        self.assertEqual(wallet.paid_balance, 50)

    @patch('apps.subscriptions.services.SePayPaymentService.verify_webhook_signature')
    def test_sepay_webhook_coin_purchase_idempotency(self, mock_verify):
        """TC-EDGE-03: Webhook SePay Idempotency (Không cộng trùng lặp)"""
        mock_verify.return_value = True
        
        wallet = CoinWallet.objects.get_or_create(user=self.user, lang='zh')[0]
        wallet.paid_balance = 0
        wallet.save()
        
        # Create coin purchase order
        order = CoinPurchaseOrder.objects.create(
            user=self.user,
            lang='zh',
            coin_amount=50,
            price=25000,
            order_code='ORDCWEB5555',
            transfer_content='CNEN ORDCWEB5555',
            status='PENDING',
            expires_at=timezone.now() + timezone.timedelta(minutes=15)
        )
        
        # Post webhook first time
        client = APIClient()
        url = reverse('sepay-webhook')
        payload = {
            "transferType": "in",
            "content": "CNEN ORDCWEB5555",
            "transferAmount": 25000,
            "id": "sepay_txn_55555",
            "referenceCode": "bank_ref_5555"
        }
        
        headers = {
            'HTTP_X_SEPAY_SIGNATURE': 'fake-sig',
            'HTTP_X_SEPAY_TIMESTAMP': '12345678'
        }
        
        response1 = client.post(url, payload, format='json', **headers)
        self.assertEqual(response1.status_code, status.HTTP_200_OK)
        
        wallet.refresh_from_db()
        self.assertEqual(wallet.paid_balance, 50)
        
        # Post webhook second time (duplicate txn check)
        response2 = client.post(url, payload, format='json', **headers)
        self.assertEqual(response2.status_code, status.HTTP_200_OK)
        
        wallet.refresh_from_db()
        # Should remain 50, not double to 100!
        self.assertEqual(wallet.paid_balance, 50)


class LevelingServiceUnitTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="leveluser",
            email="leveluser@example.com",
            password="testpassword"
        )
        # Clear signal-created levels to control tests
        from apps.gamification.models import UserLanguageLevel
        UserLanguageLevel.objects.filter(user=self.user).delete()
        
        CoinConfig.objects.get_or_create(
            tier='Free',
            weekly_refill_cap=5,
            initial_coins_zh=0,
            words_per_coin=5,
            chat_create_cost=5,
            chat_message_cost=1
        )
        from apps.gamification.models import RewardItem, RewardRule
        # Create some reward items and rules
        self.title_item = RewardItem.objects.create(
            name="Danh hiệu: Sơ Nhập Giang Hồ",
            reward_type="title",
            title_text="Sơ Nhập Giang Hồ"
        )
        self.rule2 = RewardRule.objects.create(
            lang="zh",
            required_level=2,  # Let's reward at level 2 for testing
            reward_item=self.title_item,
            quantity=1
        )

    # ── I. Unit Tests: Core Leveling Logic ──

    def test_exp_required_for_level_ut_01(self):
        """UT-01: Công thức EXP theo bracket"""
        from apps.gamification.leveling_service import LevelingService
        # LV 1, LV 5, LV 10 (cần 100 EXP)
        self.assertEqual(LevelingService.exp_required_for_level(1), 100)
        self.assertEqual(LevelingService.exp_required_for_level(5), 100)
        self.assertEqual(LevelingService.exp_required_for_level(10), 100)
        # LV 11, LV 15, LV 20 (cần 200 EXP)
        self.assertEqual(LevelingService.exp_required_for_level(11), 200)
        self.assertEqual(LevelingService.exp_required_for_level(15), 200)
        self.assertEqual(LevelingService.exp_required_for_level(20), 200)
        # LV 21, LV 30 (cần 400 EXP)
        self.assertEqual(LevelingService.exp_required_for_level(21), 400)
        self.assertEqual(LevelingService.exp_required_for_level(30), 400)
        # LV 31 (cần 800 EXP)
        self.assertEqual(LevelingService.exp_required_for_level(31), 800)

    def test_add_exp_accumulate_ut_02(self):
        """UT-02: Cộng EXP tích lũy thông thường"""
        from apps.gamification.leveling_service import LevelingService
        from apps.gamification.models import UserLanguageLevel
        
        LevelingService.get_or_create_level(self.user, 'zh')
        res = LevelingService.add_exp(self.user, 'zh', 50, 'CHAT_PEER')
        self.assertEqual(res['level_after'], 1)
        self.assertEqual(res['exp_after'], 50)
        self.assertFalse(res['leveled_up'])
        
        # Verify db
        lvl = UserLanguageLevel.objects.get(user=self.user, lang='zh')
        self.assertEqual(lvl.current_exp, 50)
        self.assertEqual(lvl.total_exp, 50)
        self.assertEqual(lvl.level, 1)

    def test_add_exp_level_up_single_ut_03(self):
        """UT-03: Cơ chế Level Up đơn cấp"""
        from apps.gamification.leveling_service import LevelingService
        from apps.gamification.models import UserLanguageLevel, EXPTransaction

        LevelingService.get_or_create_level(self.user, 'zh')
        # Cộng 110 EXP (đủ 100 EXP lên LV 2, dư 10 EXP)
        res = LevelingService.add_exp(self.user, 'zh', 110, 'CHAT_PEER')
        self.assertEqual(res['level_after'], 2)
        self.assertEqual(res['exp_after'], 10)
        self.assertTrue(res['leveled_up'])
        
        # Verify db state
        lvl = UserLanguageLevel.objects.get(user=self.user, lang='zh')
        self.assertEqual(lvl.level, 2)
        self.assertEqual(lvl.current_exp, 10)
        
        # Verify transaction log
        self.assertTrue(EXPTransaction.objects.filter(user=self.user, lang='zh', source_type='CHAT_PEER').exists())

    def test_add_exp_level_up_multiple_ut_04(self):
        """UT-04: Cơ chế Level Up đa cấp"""
        from apps.gamification.leveling_service import LevelingService
        from apps.gamification.models import RewardRule, RewardItem

        # Tạo thêm RewardRule cho LV 3, 4, 5
        for lv in [3, 4, 5]:
            item = RewardItem.objects.create(name=f"Danh hiệu LV{lv}", reward_type="title", title_text=f"LV{lv}")
            RewardRule.objects.create(lang="zh", required_level=lv, reward_item=item)

        LevelingService.get_or_create_level(self.user, 'zh')
        # Cộng 1000 EXP vào thẳng LV 1
        # LV1 needs 100, LV2 needs 100, LV3 needs 100, LV4 needs 100, LV5 needs 100, LV6 needs 100, LV7 needs 100, LV8 needs 100...
        # 1000 EXP will get us past level 10 (100 * 10 = 1000). Let's see:
        # LV1 to LV11: 10 * 100 = 1000 EXP
        # Total EXP = 1000 -> Level 11, current_exp = 0
        res = LevelingService.add_exp(self.user, 'zh', 1000, 'CHAT_PEER')
        self.assertTrue(res['level_after'] >= 8)
        self.assertTrue(res['leveled_up'])
        # Trả về danh sách rewards của tất cả các level trung gian đã vượt qua
        self.assertTrue(len(res['rewards_granted']) > 0)

    def test_add_exp_clamping_floor_ut_05(self):
        """UT-05: EXP Clamping (Chặn dưới)"""
        from apps.gamification.leveling_service import LevelingService
        from apps.gamification.models import UserLanguageLevel

        LevelingService.get_or_create_level(self.user, 'zh')
        # Cộng 50 EXP
        LevelingService.add_exp(self.user, 'zh', 50, 'CHAT_PEER')
        # Trừ 70 EXP
        res = LevelingService.add_exp(self.user, 'zh', -70, 'CHAT_PUNISH')
        
        self.assertEqual(res['exp_after'], 0) # Bị chặn dưới ở mức 0 của LV hiện tại
        self.assertEqual(res['level_after'], 1) # Không bị hạ cấp
        
        lvl = UserLanguageLevel.objects.get(user=self.user, lang='zh')
        self.assertEqual(lvl.current_exp, 0)
        self.assertEqual(lvl.level, 1)

    def test_add_exp_total_not_decreased_ut_06(self):
        """UT-06: Không giảm tổng EXP"""
        from apps.gamification.leveling_service import LevelingService
        from apps.gamification.models import UserLanguageLevel

        LevelingService.get_or_create_level(self.user, 'zh')
        LevelingService.add_exp(self.user, 'zh', 100, 'CHAT_PEER') # total_exp = 100
        LevelingService.add_exp(self.user, 'zh', -50, 'CHAT_PUNISH') # current_exp decreases
        
        lvl = UserLanguageLevel.objects.get(user=self.user, lang='zh')
        self.assertEqual(lvl.total_exp, 100) # total_exp tuyệt đối không được giảm

    # ── II. Integration Tests: AI Chat EXP & Emotion Engine ──

    def test_calculate_chat_exp_it_01(self):
        """IT-01: Chat đồng cấp (Peer) thông thường"""
        from apps.gamification.leveling_service import LevelingService
        self.assertEqual(LevelingService.calculate_chat_exp('peer', 'neutral', 0.5, 0.5), 10)

    def test_calculate_chat_exp_it_02(self):
        """IT-02: Chat cấp trên (Superior)"""
        from apps.gamification.leveling_service import LevelingService
        self.assertEqual(LevelingService.calculate_chat_exp('master', 'neutral', 0.5, 0.5), 20)

    def test_calculate_chat_exp_it_03(self):
        """IT-03: Thưởng mặc định (Equal Emotion)"""
        from apps.gamification.leveling_service import LevelingService
        self.assertEqual(LevelingService.calculate_chat_exp('peer', 'reward', 0.5, 0.5), 20)

    def test_calculate_chat_exp_it_04(self):
        """IT-04: Phạt mặc định (Equal Emotion)"""
        from apps.gamification.leveling_service import LevelingService
        self.assertEqual(LevelingService.calculate_chat_exp('peer', 'punish', 0.5, 0.5), 0)

    def test_calculate_chat_exp_it_05(self):
        """IT-05: Thưởng theo công thức"""
        from apps.gamification.leveling_service import LevelingService
        # 10 base + ceil(0.8 * 10 / 0.2) = 10 + 40 = 50
        self.assertEqual(LevelingService.calculate_chat_exp('peer', 'reward', 0.8, 0.2), 50)

    def test_calculate_chat_exp_it_06(self):
        """IT-06: Thưởng đạt đỉnh (Cap bonus)"""
        from apps.gamification.leveling_service import LevelingService
        # 10 base + ceil(1.0 * 10 / max(0.0, 0.1)) = 10 + 100 = 110 (capped at 50 bonus -> 60 total)
        self.assertEqual(LevelingService.calculate_chat_exp('peer', 'reward', 1.0, 0.0), 60)

    def test_calculate_chat_exp_it_07(self):
        """IT-07: Phạt theo công thức"""
        from apps.gamification.leveling_service import LevelingService
        # 10 base - ceil(0.4 * 10 / 0.2) = 10 - 20 = -10
        self.assertEqual(LevelingService.calculate_chat_exp('peer', 'punish', 0.2, 0.4), -10)

    def test_calculate_chat_exp_it_08(self):
        """IT-08: Phạt chạm sàn (Cap penalty)"""
        from apps.gamification.leveling_service import LevelingService
        # 10 base - ceil(0.9 * 10 / max(0.0, 0.1)) = 10 - 90 (capped at 30 penalty -> -20 total)
        self.assertEqual(LevelingService.calculate_chat_exp('peer', 'punish', 0.0, 0.9), -20)


class StudySessionIntegrationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="studyuser", password="testpassword")
        from django.core.cache import cache
        cache.clear()
        
        # Tạo test study session
        self.exercise = FlashcardExercise.objects.create(
            word="test", lang="zh", exercise_type="reading",
            content={"question": "test", "options": ["test"], "answer": "test"}
        )
        self.session = StudySession.objects.create(
            user=self.user, lang="zh", status="IN_PROGRESS", total_cards=1
        )
        self.session_card = StudySessionCard.objects.create(
            session=self.session, card_id=self.exercise.id, word="test", status="pending"
        )
        
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    # ── III. Integration Tests: Study Session (Daily Limit) ──

    def test_study_session_first_of_day_st_01(self):
        """ST-01: Session hợp lệ đầu ngày"""
        url = reverse('finish-study-session', kwargs={'session_id': str(self.session.id)})
        payload = {
            "card_results": [{"card_id": str(self.exercise.id), "status": "memorized"}]
        }
        response = self.client.post(url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['exp_earned'], 100)
        self.assertEqual(response.data['study_exp_today'], 1)
        self.assertFalse(response.data['exp_capped'])

    def test_study_session_limit_reached_st_02_and_st_03(self):
        """ST-02 & ST-03: Session chạm mốc giới hạn và Vượt mốc giới hạn"""
        # Hoàn thành liên tiếp 5 session (ST-02)
        for i in range(5):
            sess = StudySession.objects.create(user=self.user, lang="zh", status="IN_PROGRESS", total_cards=1)
            StudySessionCard.objects.create(session=sess, card_id=self.exercise.id, word="test", status="pending")
            url = reverse('finish-study-session', kwargs={'session_id': str(sess.id)})
            payload = {
                "card_results": [{"card_id": str(self.exercise.id), "status": "memorized"}]
            }
            res = self.client.post(url, payload, format='json')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
            self.assertEqual(res.data['exp_earned'], 100)
            self.assertEqual(res.data['study_exp_today'], i + 1)
            self.assertFalse(res.data['exp_capped'])

        # Hoàn thành session thứ 6 (ST-03)
        sess6 = StudySession.objects.create(user=self.user, lang="zh", status="IN_PROGRESS", total_cards=1)
        StudySessionCard.objects.create(session=sess6, card_id=self.exercise.id, word="test", status="pending")
        url6 = reverse('finish-study-session', kwargs={'session_id': str(sess6.id)})
        res6 = self.client.post(url6, {"card_results": [{"card_id": str(self.exercise.id), "status": "memorized"}]}, format='json')
        self.assertEqual(res6.status_code, status.HTTP_200_OK)
        self.assertEqual(res6.data['exp_earned'], 0)
        self.assertTrue(res6.data['exp_capped'])
        self.assertEqual(res6.data['study_exp_today'], 5)

    def test_study_session_language_isolation_st_04(self):
        """ST-04: Phân tách ngôn ngữ"""
        # Hoàn thành 5 session zh
        from django.core.cache import cache
        today = timezone.localdate()
        cache.set(f"user:study_session_exp_count:{self.user.id}:zh:{today.isoformat()}", 5)
        
        # Học tiếp tiếng Anh (en)
        sess_en = StudySession.objects.create(user=self.user, lang="en", status="IN_PROGRESS", total_cards=1)
        StudySessionCard.objects.create(session=sess_en, card_id=self.exercise.id, word="test", status="pending")
        url = reverse('finish-study-session', kwargs={'session_id': str(sess_en.id)})
        res = self.client.post(url, {"card_results": [{"card_id": str(self.exercise.id), "status": "memorized"}]}, format='json')
        
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['exp_earned'], 100) # Vẫn được cộng bình thường
        self.assertFalse(res.data['exp_capped'])

    def test_study_session_redis_fallback_db_st_05(self):
        """ST-05: Fallback đếm từ DB"""
        from apps.gamification.models import EXPTransaction
        from django.core.cache import cache
        today = timezone.localdate()
        
        # Giả lập 3 giao dịch học từ trong DB
        for _ in range(3):
            EXPTransaction.objects.create(
                user=self.user, lang='zh', source_type='STUDY_SESSION', amount=100,
                level_before=1, level_after=1, exp_before=0, exp_after=100
            )
            
        # Xóa key trên Redis
        cache.delete(f"user:study_session_exp_count:{self.user.id}:zh:{today.isoformat()}")
        
        # Học tiếp session thứ 4
        sess4 = StudySession.objects.create(user=self.user, lang="zh", status="IN_PROGRESS", total_cards=1)
        StudySessionCard.objects.create(session=sess4, card_id=self.exercise.id, word="test", status="pending")
        url = reverse('finish-study-session', kwargs={'session_id': str(sess4.id)})
        res = self.client.post(url, {"card_results": [{"card_id": str(self.exercise.id), "status": "memorized"}]}, format='json')
        
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['exp_earned'], 100)
        self.assertEqual(res.data['study_exp_today'], 4)


class IdempotencyConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="idempuser", password="testpassword")
        from django.core.cache import cache
        cache.clear()

    # ── IV. Concurrency & Idempotency Tests ──

    def test_idempotency_redis_lock_id_01(self):
        """ID-01: Lớp 1: Chặn Redis Lock"""
        from apps.gamification.tasks import process_chat_exp
        message_id = "msg_12345"
        payload = {
            "message_id": message_id,
            "user_id": str(self.user.id),
            "lang": "zh",
            "relation_type": "peer",
            "is_reward": "neutral",
            "joy": 0.5,
            "sad": 0.1
        }
        
        # Request 1 chạy thành công
        res1 = process_chat_exp(payload)
        self.assertEqual(res1['status'], 'success')
        
        # Request 2 bị chặn ngay tại Redis lock
        res2 = process_chat_exp(payload)
        self.assertEqual(res2['status'], 'skipped')
        self.assertEqual(res2['reason'], 'redis_dedup')

    @patch('apps.gamification.leveling_service.EXPTransaction.objects.filter')
    def test_idempotency_db_unique_constraint_id_02(self, mock_filter):
        """ID-02: Lớp 2: Chặn DB Unique Constraint"""
        from apps.gamification.tasks import process_chat_exp
        from django.core.cache import cache
        from apps.gamification.models import EXPTransaction
        
        message_id = "msg_54321"
        payload = {
            "message_id": message_id,
            "user_id": str(self.user.id),
            "lang": "zh",
            "relation_type": "peer",
            "is_reward": "neutral",
            "joy": 0.5,
            "sad": 0.1
        }
        
        # Chạy lần 1 thành công (không mock)
        mock_filter.return_value = EXPTransaction.objects.none() # mock trả về none để bypass check đầu tiên
        process_chat_exp(payload)
        
        # Xóa Redis lock giả lập lock bị mất
        cache.delete(f"exp_dedup:CHAT:{self.user.id}:zh:{message_id}")
        
        # Chạy lần 2 -> Vì mock_filter trả về none, nó sẽ cố tạo lại bản ghi trùng, gây ra IntegrityError
        res2 = process_chat_exp(payload)
        self.assertEqual(res2['status'], 'skipped')
        self.assertEqual(res2['reason'], 'db_idempotency')

    def test_idempotency_rewards_log_id_03(self):
        """ID-03: Lớp 3: Chặn Reward trùng"""
        from apps.gamification.models import RewardItem, RewardRule, UserInventory, LevelRewardLog
        from apps.gamification.leveling_service import LevelingService
        
        # Seed reward
        item = RewardItem.objects.create(name="Khung Vàng", reward_type="avatar_frame")
        rule = RewardRule.objects.create(lang="zh", required_level=5, reward_item=item)
        
        # Chạy lần 1
        LevelingService._grant_level_rewards(self.user, 'zh', 5)
        self.assertEqual(UserInventory.objects.filter(user=self.user, reward_item=item).count(), 1)
        
        # Giả lập chạy lại mốc level 5
        LevelingService._grant_level_rewards(self.user, 'zh', 5)
        
        # Không được tạo thêm trong Inventory
        self.assertEqual(UserInventory.objects.get(user=self.user, reward_item=item).quantity, 1)

    def test_idempotency_study_session_id_04(self):
        """ID-04: Idempotency của Study Session"""
        from apps.flashcard_exercises.models import FlashcardExercise
        from apps.gamification.models import StudySession, StudySessionCard
        
        exercise = FlashcardExercise.objects.create(
            word="test", lang="zh", exercise_type="reading",
            content={"question": "test", "options": ["test"], "answer": "test"}
        )
        sess = StudySession.objects.create(user=self.user, lang="zh", status="IN_PROGRESS", total_cards=1)
        StudySessionCard.objects.create(session=sess, card_id=exercise.id, word="test", status="pending")
        
        client = APIClient()
        client.force_authenticate(user=self.user)
        
        url = reverse('finish-study-session', kwargs={'session_id': str(sess.id)})
        payload = {"card_results": [{"card_id": str(exercise.id), "status": "memorized"}]}
        
        # Gửi liên tiếp 2 request cùng session.id
        res1 = client.post(url, payload, format='json')
        res2 = client.post(url, payload, format='json')
        
        self.assertEqual(res1.status_code, status.HTTP_200_OK)
        # Session đã ở trạng thái FINISHED ở lần 2 nên trả về Bad Request
        self.assertEqual(res2.status_code, status.HTTP_400_BAD_REQUEST)


class APIInventoryFunctionalTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="apiuser", password="testpassword")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    # ── V. API & Inventory Functional Tests ──

    def test_auto_create_level_signal_ap_01(self):
        """AP-01: Khởi tạo Level tự động"""
        # Tạo user mới
        new_user = User.objects.create_user(username="newuser", email="newuser@example.com", password="testpassword")
        from apps.gamification.models import UserLanguageLevel
        
        # Signal tự động tạo bản ghi zh
        zh_lvl = UserLanguageLevel.objects.get(user=new_user, lang='zh')
        
        self.assertEqual(zh_lvl.level, 1)
        self.assertEqual(zh_lvl.current_exp, 0)

    def test_api_get_level_info_ap_02(self):
        """AP-02: API Get Level Info"""
        url = reverse('level-info-all')
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        # Chỉ còn 1 ngôn ngữ: zh
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['level'], 1)
        self.assertEqual(response.data[0]['exp_required'], 100)

    def test_api_equip_avatar_frame_ap_03(self):
        """AP-03: API Trang bị vật phẩm"""
        from apps.gamification.models import RewardItem, UserInventory
        item1 = RewardItem.objects.create(name="Khung 1", reward_type="avatar_frame")
        item2 = RewardItem.objects.create(name="Khung 2", reward_type="avatar_frame")
        
        inv1 = UserInventory.objects.create(user=self.user, reward_item=item1, quantity=1, is_equipped=True)
        inv2 = UserInventory.objects.create(user=self.user, reward_item=item2, quantity=1, is_equipped=False)
        
        # Trang bị Khung 2
        url = reverse('equip-inventory-item', kwargs={'item_id': str(inv2.id)})
        response = self.client.post(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        
        inv1.refresh_from_db()
        inv2.refresh_from_db()
        
        self.assertTrue(inv2.is_equipped)
        self.assertFalse(inv1.is_equipped) # Khung 1 tự động bị tháo

    def test_api_unequip_avatar_frame_ap_04(self):
        """AP-04: API Tháo trang bị"""
        from apps.gamification.models import RewardItem, UserInventory
        item = RewardItem.objects.create(name="Khung", reward_type="avatar_frame")
        inv = UserInventory.objects.create(user=self.user, reward_item=item, quantity=1, is_equipped=True)
        
        # Tháo trang bị (gọi lại API khi đang equipped)
        url = reverse('equip-inventory-item', kwargs={'item_id': str(inv.id)})
        response = self.client.post(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data['is_equipped'])
        
        inv.refresh_from_db()
        self.assertFalse(inv.is_equipped)

    def test_api_preview_rewards_ap_05(self):
        """AP-05: API Preview Phần thưởng"""
        from apps.gamification.models import RewardItem, RewardRule
        item = RewardItem.objects.create(
            name="Khung VIP", reward_type="avatar_frame",
            ui_metadata={"frame_type": "divine_glow", "style": {"boxShadow": "0 0 10px red"}}
        )
        RewardRule.objects.create(lang="zh", required_level=10, reward_item=item)
        
        url = reverse('rewards-preview')
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(len(response.data) > 0)
        self.assertEqual(response.data[0]['required_level'], 10)
        self.assertEqual(response.data[0]['reward_item']['ui_metadata']['frame_type'], "divine_glow")

    @patch('core_project.ws_utils.ws_notify')
    def test_websocket_notify_level_up_ap_06(self, mock_ws_notify):
        """AP-06: WebSocket Notify Level Up"""
        from apps.gamification.tasks import process_chat_exp
        message_id = "msg_ws_123"
        payload = {
            "message_id": message_id,
            "user_id": str(self.user.id),
            "lang": "zh",
            "relation_type": "peer",
            "is_reward": "reward",
            "joy": 0.9,
            "sad": 0.1
        }
        
        # Giả lập user đang có 90 EXP ở LV 1, chuẩn bị lên cấp
        from apps.gamification.models import UserLanguageLevel
        lvl = UserLanguageLevel.objects.get(user=self.user, lang='zh')
        lvl.current_exp = 90
        lvl.save()

        # Cộng lượng lớn EXP qua chat để level up
        # Lần này joy=0.9, sad=0.1 -> calculate_chat_exp = 10 + 50 = 60 EXP -> Lên LV 2 (90 + 60 = 150 EXP)
        process_chat_exp(payload)
        
        # Verify ws_notify được gọi (2 lần: 1 lần level_up, 1 lần exp_gain)
        self.assertEqual(mock_ws_notify.call_count, 2)
        first_call_kwargs = mock_ws_notify.call_args_list[0][1]
        self.assertEqual(first_call_kwargs['user_id'], str(self.user.id))
        self.assertEqual(first_call_kwargs['event_type'], 'level_up')
        self.assertEqual(first_call_kwargs['payload']['level_after'], 2)


class ShopAndCurrencyTests(TransactionTestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username="shopuser",
            email="shopuser@example.com",
            password="testpassword"
        )
        self.client.force_authenticate(user=self.user)
        
        # Đảm bảo có ví
        CoinWallet.objects.filter(user=self.user).delete()
        self.wallet_zh = CoinWallet.objects.create(user=self.user, lang='zh', paid_balance=0, free_balance=0, shop_balance=0)
        self.wallet_en = CoinWallet.objects.create(user=self.user, lang='en', paid_balance=0, free_balance=0, shop_balance=0)

    def test_sepay_purchased_coins_updates_shop_balance(self):
        """AT-01: test_sepay_purchased_coins_updates_shop_balance"""
        CoinService.add_purchased_coins(self.user, 'zh', 100, reference_id="order_123")
        self.wallet_zh.refresh_from_db()
        self.assertEqual(self.wallet_zh.paid_balance, 100)
        self.assertEqual(self.wallet_zh.shop_balance, 100)
        
        # Verify transaction log
        txn = CoinTransaction.objects.filter(user=self.user, wallet=self.wallet_zh, transaction_type='PURCHASE').first()
        self.assertIsNotNone(txn)
        self.assertEqual(txn.shop_balance_after, 100)

    def test_purchase_utility_item_full_free(self):
        """AT-02: test_purchase_utility_item_full_free"""
        item = RewardItem.objects.create(
            name="Khung Common Test", reward_type="avatar_frame", rarity="common",
            is_sellable=True, is_active=True, price_free=30
        )
        self.wallet_zh.free_balance = 50
        self.wallet_zh.save()
        
        from apps.gamification.shop_service import ShopService
        inv, txns = ShopService.purchase_item(self.user, item.id, 'zh', 'free')
        
        self.wallet_zh.refresh_from_db()
        self.assertEqual(self.wallet_zh.free_balance, 20)
        self.assertEqual(len(txns), 1)
        self.assertEqual(txns[0].balance_type, 'free')
        self.assertEqual(txns[0].amount, -30)
        self.assertEqual(inv.reward_item, item)

    def test_purchase_legendary_item_insufficient_shop_balance(self):
        """AT-03: test_purchase_legendary_item_insufficient_shop_balance"""
        item = RewardItem.objects.create(
            name="Khung Legendary Test", reward_type="avatar_frame", rarity="legendary",
            is_sellable=True, is_active=True, price_shop=100
        )
        self.wallet_zh.shop_balance = 50
        self.wallet_zh.save()
        
        from apps.gamification.shop_service import ShopService
        with self.assertRaises(InsufficientCoinsError):
            ShopService.purchase_item(self.user, item.id, 'zh', 'shop')

    def test_purchase_item_already_owned(self):
        """AT-04: test_purchase_item_already_owned"""
        item = RewardItem.objects.create(
            name="Khung Avatar Tinh Anh", reward_type="avatar_frame", rarity="rare",
            is_sellable=True, is_active=True, price_free=100
        )
        UserInventory.objects.create(user=self.user, reward_item=item, quantity=1)
        
        from apps.gamification.shop_service import ShopService, AlreadyOwnedError
        with self.assertRaises(AlreadyOwnedError):
            ShopService.purchase_item(self.user, item.id, 'zh', 'free')

    def test_purchase_elite_item_with_free_split(self):
        """AT-05: test_purchase_elite_item_with_free_split"""
        item = RewardItem.objects.create(
            name="Khung Rare Test", reward_type="avatar_frame", rarity="rare",
            is_sellable=True, is_active=True, price_free=100
        )
        self.wallet_zh.free_balance = 70
        self.wallet_zh.paid_balance = 50
        self.wallet_zh.save()
        
        from apps.gamification.shop_service import ShopService
        inv, txns = ShopService.purchase_item(self.user, item.id, 'zh', 'free')
        
        self.wallet_zh.refresh_from_db()
        self.assertEqual(self.wallet_zh.free_balance, 0)
        self.assertEqual(self.wallet_zh.paid_balance, 20)
        self.assertEqual(len(txns), 2)
        
        txn_free = next(t for t in txns if t.balance_type == 'free')
        txn_paid = next(t for t in txns if t.balance_type == 'paid')
        self.assertEqual(txn_free.amount, -70)
        self.assertEqual(txn_paid.amount, -30)
        self.assertEqual(txn_free.group_id, txn_paid.group_id)

    def test_purchase_elite_item_with_shop(self):
        """AT-06: test_purchase_elite_item_with_shop"""
        item = RewardItem.objects.create(
            name="Khung Epic Test", reward_type="avatar_frame", rarity="epic",
            is_sellable=True, is_active=True, price_shop=50
        )
        self.wallet_zh.shop_balance = 80
        self.wallet_zh.save()
        
        from apps.gamification.shop_service import ShopService
        inv, txns = ShopService.purchase_item(self.user, item.id, 'zh', 'shop')
        
        self.wallet_zh.refresh_from_db()
        self.assertEqual(self.wallet_zh.shop_balance, 30)
        self.assertEqual(len(txns), 1)
        self.assertEqual(txns[0].balance_type, 'shop')

    def test_purchase_common_item_wrong_payment_method(self):
        """AT-07: test_purchase_common_item_wrong_payment_method"""
        item = RewardItem.objects.create(
            name="Khung Common Test 2", reward_type="avatar_frame", rarity="common",
            is_sellable=True, is_active=True, price_free=10, price_shop=5
        )
        from apps.gamification.shop_service import ShopService, InvalidPaymentMethodError
        with self.assertRaises(InvalidPaymentMethodError):
            ShopService.purchase_item(self.user, item.id, 'zh', 'shop')

    def test_purchase_legendary_with_free(self):
        """AT-08: test_purchase_legendary_with_free"""
        item = RewardItem.objects.create(
            name="Khung Legendary Test 2", reward_type="avatar_frame", rarity="legendary",
            is_sellable=True, is_active=True, price_shop=200
        )
        from apps.gamification.shop_service import ShopService, InvalidPaymentMethodError
        with self.assertRaises(InvalidPaymentMethodError):
            ShopService.purchase_item(self.user, item.id, 'zh', 'free')

    def test_purchase_inactive_item(self):
        """AT-09: test_purchase_inactive_item"""
        item = RewardItem.objects.create(
            name="Khung Inactive", reward_type="avatar_frame", rarity="common",
            is_sellable=True, is_active=False, price_free=10
        )
        from apps.gamification.shop_service import ShopService, ItemNotFoundError
        with self.assertRaises(ItemNotFoundError):
            ShopService.purchase_item(self.user, item.id, 'zh', 'free')

    def test_purchase_level_reward_item_not_sellable(self):
        """AT-10: test_purchase_level_reward_item_not_sellable"""
        item = RewardItem.objects.create(
            name="Danh hiệu: Cao Cấp (ZH) 2", reward_type="title", rarity="legendary",
            is_sellable=False, is_active=True, price_shop=100
        )
        from apps.gamification.shop_service import ShopService, ItemNotFoundError
        with self.assertRaises(ItemNotFoundError):
            ShopService.purchase_item(self.user, item.id, 'zh', 'shop')

    def test_split_spend_audit_trail_integrity(self):
        """AT-11: test_split_spend_audit_trail_integrity"""
        item = RewardItem.objects.create(
            name="Khung Utility Hủy Diệt", reward_type="avatar_frame", rarity="common",
            is_sellable=True, is_active=True, price_free=100
        )
        self.wallet_zh.free_balance = 70
        self.wallet_zh.paid_balance = 50
        self.wallet_zh.shop_balance = 10
        self.wallet_zh.save()

        from apps.gamification.shop_service import ShopService
        inv, txns = ShopService.purchase_item(self.user, item.id, 'zh', 'free')

        self.wallet_zh.refresh_from_db()
        self.assertEqual(self.wallet_zh.free_balance, 0)
        self.assertEqual(self.wallet_zh.paid_balance, 20)

        # Kiểm tra audit log
        self.assertEqual(len(txns), 2)
        txn_free = next(t for t in txns if t.balance_type == 'free')
        txn_paid = next(t for t in txns if t.balance_type == 'paid')

        self.assertEqual(txn_free.amount, -70)
        self.assertEqual(txn_paid.amount, -30)
        
        # Check snapshot logic
        self.assertEqual(txn_paid.paid_balance_after, 20)
        self.assertEqual(txn_paid.free_balance_after, 0)
        self.assertEqual(txn_paid.shop_balance_after, 10)

    def test_sepay_dual_deposit_precision(self):
        """AT-12: test_sepay_dual_deposit_precision"""
        # atomic check
        amount = 99999
        CoinService.add_purchased_coins(self.user, 'zh', amount, reference_id="order_precision")
        self.wallet_zh.refresh_from_db()
        self.assertEqual(self.wallet_zh.paid_balance, amount)
        self.assertEqual(self.wallet_zh.shop_balance, amount)

    def test_cosmetic_block_after_level_grant(self):
        """AT-13: test_cosmetic_block_after_level_grant"""
        item = RewardItem.objects.create(
            name="Luyện Khí Kỳ", reward_type="title", rarity="rare",
            is_sellable=True, is_active=True, price_free=100
        )
        
        # User nhận được Danh hiệu "Luyện Khí Kỳ" từ level grant
        UserInventory.objects.create(user=self.user, reward_item=item, quantity=1, source_rule=None)
        
        from apps.gamification.shop_service import ShopService, AlreadyOwnedError
        with self.assertRaises(AlreadyOwnedError):
            ShopService.purchase_item(self.user, item.id, 'zh', 'free')

    def test_non_cosmetic_multiple_purchase(self):
        """AT-14: test_non_cosmetic_multiple_purchase"""
        item = RewardItem.objects.create(
            name="Gói 50 Coin Khởi Nghiệp", reward_type="bonus_coins", rarity="rare",
            is_sellable=True, is_active=True, price_shop=30, coin_amount=50
        )
        self.wallet_zh.shop_balance = 100
        self.wallet_zh.save()
        
        from apps.gamification.shop_service import ShopService
        # Mua lần 1
        inv1, _ = ShopService.purchase_item(self.user, item.id, 'zh', 'shop')
        # Mua lần 2
        inv2, _ = ShopService.purchase_item(self.user, item.id, 'zh', 'shop')
        # Mua lần 3
        inv3, _ = ShopService.purchase_item(self.user, item.id, 'zh', 'shop')
        
        self.wallet_zh.refresh_from_db()
        # shop_balance còn lại: 100 - 30*3 = 10. Nhưng được nạp 50 * 3 = 150 vào free_balance!
        self.assertEqual(self.wallet_zh.shop_balance, 10)
        self.assertEqual(self.wallet_zh.free_balance, 150)
        
        # Mua thành công nhiều lần, quantity của inventory tăng lên
        inv3.refresh_from_db()
        self.assertEqual(inv3.quantity, 3)

    def test_shop_balance_isolation(self):
        """AT-15: test_shop_balance_isolation"""
        item = RewardItem.objects.create(
            name="Khung Thần Thoại Tối Cao", reward_type="avatar_frame", rarity="legendary",
            is_sellable=True, is_active=True, price_shop=100
        )
        self.wallet_zh.free_balance = 200
        self.wallet_zh.paid_balance = 200
        self.wallet_zh.shop_balance = 10
        self.wallet_zh.save()
        
        from apps.gamification.shop_service import ShopService, InvalidPaymentMethodError
        with self.assertRaises(InvalidPaymentMethodError):
            ShopService.purchase_item(self.user, item.id, 'zh', 'free')
            
        with self.assertRaises(InvalidPaymentMethodError):
            ShopService.purchase_item(self.user, item.id, 'zh', 'paid')

    def test_concurrent_purchase_race_condition(self):
        """AT-16: test_concurrent_purchase_race_condition"""
        item = RewardItem.objects.create(
            name="Khung Giới Hạn Cực Hiếm", reward_type="avatar_frame", rarity="epic",
            is_sellable=True, is_active=True, price_shop=50
        )
        self.wallet_zh.shop_balance = 80
        self.wallet_zh.save()

        # Tạo thread giả lập race condition
        errors = []
        
        def run_purchase():
            import django
            django.db.close_old_connections()
            from apps.gamification.shop_service import ShopService
            try:
                ShopService.purchase_item(self.user, item.id, 'zh', 'shop')
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=run_purchase) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # Giao dịch thứ 2 sẽ bị từ chối
        self.assertEqual(len(errors), 1)
        from apps.gamification.shop_service import AlreadyOwnedError
        self.assertIsInstance(errors[0], AlreadyOwnedError)


class QuestSystemTests(TestCase):
    """
    Bộ kiểm thử toàn diện cho Hệ Thống Nhiệm Vụ (Quest System).
    Cover:
    - Lazy initialization
    - F() atomic increment & completion
    - Signal event listening
    - Claim reward idempotency & rewards granting
    - API endpoints
    """

    def setUp(self):
        from django.contrib.auth import get_user_model
        from apps.gamification.models import QuestDefinition, CoinWallet, UserLanguageLevel, RewardItem
        from apps.gamification.coin_service import CoinService

        User = get_user_model()
        self.user = User.objects.create_user(
            username='quest_tester',
            email='quest@test.com',
            password='testpassword123'
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

        self.wallet_zh = CoinWallet.objects.get(user=self.user, lang='zh')
        self.level_zh = UserLanguageLevel.objects.get(user=self.user, lang='zh')

        self.reward_item = RewardItem.objects.create(
            name="Khung Thợ Săn Nhiệm Vụ",
            reward_type="avatar_frame",
            rarity="rare",
            is_active=True
        )

        self.daily_quest = QuestDefinition.objects.create(
            name="Học 5 từ vựng",
            quest_type="daily",
            lang="all",
            trigger_type="study_words",
            target_value=5,
            reward_exp=50,
            reward_coins=2,
            sort_order=1
        )

        self.achievement_quest = QuestDefinition.objects.create(
            name="Chinh phục danh hiệu",
            quest_type="achievement",
            lang="all",
            trigger_type="study_sessions",
            target_value=2,
            reward_exp=100,
            reward_coins=5,
            reward_item=self.reward_item,
            reward_item_quantity=1,
            sort_order=2
        )

    def test_lazy_initialization(self):
        """Kiểm tra cơ chế Lazy Initialization khi gọi get_user_quests"""
        from apps.gamification.quest_service import QuestService
        from apps.gamification.models import UserQuestProgress

        self.assertEqual(UserQuestProgress.objects.filter(user=self.user).count(), 0)

        quests = QuestService.get_user_quests(self.user)
        self.assertGreaterEqual(len(quests), 2)
        self.assertEqual(UserQuestProgress.objects.filter(user=self.user).count(), 2)

        # Record daily phải có period_start = today
        daily_p = UserQuestProgress.objects.get(user=self.user, quest=self.daily_quest)
        self.assertEqual(daily_p.period_start, timezone.localdate())
        self.assertEqual(daily_p.status, 'in_progress')
        self.assertEqual(daily_p.current_value, 0)

    def test_increment_progress_and_completion(self):
        """Kiểm tra cập nhật tiến độ và tự động hoàn thành khi đạt target"""
        from apps.gamification.quest_service import QuestService
        from apps.gamification.models import UserQuestProgress

        # Tăng 3 từ
        QuestService.increment_progress(self.user, trigger_type='study_words', amount=3, lang='zh')
        p = UserQuestProgress.objects.get(user=self.user, quest=self.daily_quest)
        self.assertEqual(p.current_value, 3)
        self.assertEqual(p.status, 'in_progress')

        # Tăng thêm 2 từ -> đạt 5/5 -> hoàn thành
        QuestService.increment_progress(self.user, trigger_type='study_words', amount=2, lang='zh')
        p.refresh_from_db()
        self.assertEqual(p.current_value, 5)
        self.assertEqual(p.status, 'completed')
        self.assertIsNotNone(p.completed_at)

    def test_claim_reward_success_and_idempotency(self):
        """Kiểm tra nhận thưởng thành công, cập nhật EXP, Coin, Inventory và chống nhận đúp"""
        from apps.gamification.quest_service import QuestService, AlreadyClaimedError, QuestNotCompletedError
        from apps.gamification.models import UserQuestProgress, UserInventory, QuestClaimLog

        # Hoàn thành quest achievement
        QuestService.increment_progress(self.user, trigger_type='study_sessions', amount=2, lang='zh')
        p = UserQuestProgress.objects.get(user=self.user, quest=self.achievement_quest)
        self.assertEqual(p.status, 'completed')

        exp_before = self.level_zh.total_exp
        coins_before = self.wallet_zh.free_balance

        # Nhận thưởng lần 1
        res = QuestService.claim_reward(self.user, p.id, target_lang='zh')
        self.assertEqual(res['status'], 'success')
        self.assertEqual(res['exp_granted'], 100)
        self.assertEqual(res['coins_granted'], 5)
        self.assertIsNotNone(res['item_granted'])

        # Kiểm tra ví & level
        self.level_zh.refresh_from_db()
        self.wallet_zh.refresh_from_db()
        self.assertEqual(self.level_zh.total_exp, exp_before + 100)
        self.assertEqual(self.wallet_zh.free_balance, coins_before + 5)

        # Kiểm tra Inventory
        self.assertTrue(UserInventory.objects.filter(user=self.user, reward_item=self.reward_item).exists())

        # Kiểm tra ClaimLog
        self.assertTrue(QuestClaimLog.objects.filter(user=self.user, quest=self.achievement_quest).exists())

        # Nhận thưởng lần 2 -> Bị từ chối
        with self.assertRaises(AlreadyClaimedError):
            QuestService.claim_reward(self.user, p.id, target_lang='zh')

    def test_claim_uncompleted_quest_fails(self):
        """Không cho phép nhận thưởng quest chưa hoàn thành"""
        from apps.gamification.quest_service import QuestService, QuestNotCompletedError
        from apps.gamification.models import UserQuestProgress

        p = QuestService.ensure_user_progress(self.user, self.daily_quest)
        with self.assertRaises(QuestNotCompletedError):
            QuestService.claim_reward(self.user, p.id, target_lang='zh')

    def test_quest_signals_integration(self):
        """Kiểm tra phát signal tự động kích hoạt QuestService consumer"""
        from apps.gamification.quest_signals import quest_action_signal
        from apps.gamification.models import UserQuestProgress

        quest_action_signal.send(
            sender='test_caller',
            user=self.user,
            trigger_type='study_words',
            amount=5,
            lang='zh'
        )

        p = UserQuestProgress.objects.get(user=self.user, quest=self.daily_quest)
        self.assertEqual(p.current_value, 5)
        self.assertEqual(p.status, 'completed')

    def test_api_quest_endpoints(self):
        """Kiểm tra các API endpoints: GET /quests/ và POST /quests/<id>/claim/"""
        from apps.gamification.quest_service import QuestService
        from apps.gamification.models import UserQuestProgress

        # 1. GET /quests/
        res = self.client.get('/api/v1/gamification/quests/')
        self.assertEqual(res.status_code, 200)
        self.assertIn('quests', res.data)
        self.assertIn('summary', res.data)
        self.assertGreaterEqual(res.data['summary']['total'], 2)

        # 2. Hoàn thành quest daily
        QuestService.increment_progress(self.user, trigger_type='study_words', amount=5, lang='zh')
        p = UserQuestProgress.objects.get(user=self.user, quest=self.daily_quest)

        # 3. POST /quests/<id>/claim/
        claim_res = self.client.post(f'/api/v1/gamification/quests/{p.id}/claim/', {'lang': 'zh'})
        self.assertEqual(claim_res.status_code, 200)
        self.assertEqual(claim_res.data['status'], 'success')
        self.assertEqual(claim_res.data['exp_granted'], 50)
        self.assertEqual(claim_res.data['coins_granted'], 2)

        # 4. POST lại lần nữa -> 400 Bad Request
        claim_again_res = self.client.post(f'/api/v1/gamification/quests/{p.id}/claim/', {'lang': 'zh'})
        self.assertEqual(claim_again_res.status_code, 400)





