import uuid
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta
from rest_framework import status
from rest_framework.test import APITestCase, APIClient

from .models import LeaderboardSnapshot, LeaderboardEntry
from .tasks import refresh_all_leaderboards
from apps.gamification.models import CoinWallet, CoinTransaction, StudySession, StudySessionCard, UserStreak

User = get_user_model()

@override_settings(COMMUNITY_MODE='enable')
class LeaderboardAPITests(APITestCase):

    def setUp(self):
        self.client = APIClient()
        
        # Tạo 3 users để test xếp hạng
        self.user1 = User.objects.create_user(username="alex", password="password123")
        self.user2 = User.objects.create_user(username="bob", password="password123")
        self.user3 = User.objects.create_user(username="charlie", password="password123")
        
        # Thiết lập ví coin/Linh Thạch cho user1 và user2
        self.wallet1, _ = CoinWallet.objects.get_or_create(user=self.user1, lang="zh")
        self.wallet1.paid_balance = 100
        self.wallet1.free_balance = 50
        self.wallet1.save()

        self.wallet2, _ = CoinWallet.objects.get_or_create(user=self.user2, lang="zh")
        self.wallet2.paid_balance = 200
        self.wallet2.free_balance = 30
        self.wallet2.save()
        
        # Giao dịch tiêu dùng để test tính "điểm tổng" (paid_balance + tiêu dùng)
        # user1 tiêu dùng 20 paid coins
        CoinTransaction.objects.create(
            wallet=self.wallet1,
            user=self.user1,
            transaction_type='SPEND_CHAT_CREATE',
            balance_type='paid',
            amount=-20,
            paid_balance_after=80,
            free_balance_after=50
        )
        self.wallet1.paid_balance = 80
        self.wallet1.save()

        # Thiết lập StudySession để test weekly words và streaks
        # user1 học tiếng Trung trong tuần này
        self.session1 = StudySession.objects.create(user=self.user1, lang="zh", status="FINISHED")
        StudySessionCard.objects.create(session=self.session1, card_id=uuid.uuid4(), word="nihao", status="memorized")
        StudySessionCard.objects.create(session=self.session1, card_id=uuid.uuid4(), word="xiexie", status="memorized")

        # user2 học tiếng Trung trong tuần này
        self.session2 = StudySession.objects.create(user=self.user2, lang="zh", status="FINISHED")
        StudySessionCard.objects.create(session=self.session2, card_id=uuid.uuid4(), word="zaoshang", status="memorized")

        self.streak1, _ = UserStreak.objects.get_or_create(user=self.user1)
        self.streak1.current_streak = 5
        self.streak1.max_streak = 10
        self.streak1.save()

        self.streak2, _ = UserStreak.objects.get_or_create(user=self.user2)
        self.streak2.current_streak = 8
        self.streak2.max_streak = 8
        self.streak2.save()

        self.client.force_authenticate(user=self.user1)

    # ═══════════════════════════════════════════
    #  LEADERBOARD TASKS & API TESTS
    # ═══════════════════════════════════════════

    def test_leaderboard_refresh_and_query_api(self):
        # 1. Chạy Celery task để refresh các leaderboard
        refresh_all_leaderboards()

        # 2. Kiểm tra xem snapshot đã được tạo ra trong DB chưa
        snapshots = LeaderboardSnapshot.objects.filter(lang="zh")
        self.assertGreater(snapshots.count(), 0)

        # 3. Test API GET leaderboard (coin_paid)
        url = reverse('leaderboard:leaderboard-get')
        res = self.client.get(f"{url}?board_type=coin_paid&lang=zh")
        
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertIn("entries", res.data)
        
        # Kiểm tra thứ tự xếp hạng của coin_paid
        # user2: paid_balance(200) + spent(0) = 200 (Rank 1)
        # user1: paid_balance(80) + spent(20) = 100 (Rank 2)
        entries = res.data['entries']
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]['username'], "bob")
        self.assertEqual(entries[0]['rank'], 1)
        self.assertEqual(entries[0]['score'], 200)
        self.assertEqual(entries[1]['username'], "alex")
        self.assertEqual(entries[1]['rank'], 2)
        self.assertEqual(entries[1]['score'], 100)

        # Kiểm tra trường my_entry của user1 (alex)
        self.assertEqual(res.data['my_entry']['username'], "alex")
        self.assertEqual(res.data['my_entry']['rank'], 2)

        # 4. Test API GET leaderboard (weekly_words)
        res_words = self.client.get(f"{url}?board_type=weekly_words&lang=zh")
        self.assertEqual(res_words.status_code, status.HTTP_200_OK)
        # user1: 2 distinct words (Rank 1)
        # user2: 1 distinct word (Rank 2)
        entries_words = res_words.data['entries']
        self.assertEqual(entries_words[0]['username'], "alex")
        self.assertEqual(entries_words[0]['score'], 2)
        self.assertEqual(entries_words[1]['username'], "bob")
        self.assertEqual(entries_words[1]['score'], 1)

        # 5. Test API GET leaderboard (max_streak)
        res_streak = self.client.get(f"{url}?board_type=max_streak&lang=zh")
        self.assertEqual(res_streak.status_code, status.HTTP_200_OK)
        # user1: max_streak(10) (Rank 1)
        # user2: max_streak(8) (Rank 2)
        entries_streak = res_streak.data['entries']
        self.assertEqual(entries_streak[0]['username'], "alex")
        self.assertEqual(entries_streak[0]['score'], 10)
        
        # 6. Test My Entry khi nằm ngoài top 50 (hoặc khi không có record trong snapshot)
        # user3 (charlie) không học tiếng Trung và không có wallet/streak tiếng Trung
        # Đăng nhập với user3
        self.client.force_authenticate(user=self.user3)
        res_charlie = self.client.get(f"{url}?board_type=max_streak&lang=zh")
        self.assertEqual(res_charlie.status_code, status.HTTP_200_OK)
        self.assertEqual(res_charlie.data['my_entry']['username'], "charlie")
        self.assertIsNone(res_charlie.data['my_entry']['rank']) # rank = null
        self.assertEqual(res_charlie.data['my_entry']['score'], 0)

    @override_settings(COMMUNITY_MODE='disabled')
    def test_leaderboard_refresh_skipped_when_community_disabled(self):
        refresh_all_leaderboards()
        self.assertEqual(LeaderboardSnapshot.objects.count(), 0)
