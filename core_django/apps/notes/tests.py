from django.test import TestCase
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient
from apps.notes.models import Notebook, Word
from apps.dictionary_zh.models import ZhWord
from apps.subscriptions.models import UserSubscription, SubscriptionPlan

User = get_user_model()

class CloneSystemNotebookTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        
        # Create users
        self.free_user = User.objects.create_user(
            username="freeuser",
            email="freeuser@example.com",
            password="testpassword"
        )
        self.premium_user = User.objects.create_user(
            username="premiumuser",
            email="premiumuser@example.com",
            password="testpassword"
        )
        
        # Create subscriptions
        # In django signals or custom manager, free subscription might be created automatically.
        # Let's ensure they have subscriptions.
        UserSubscription.objects.update_or_create(
            user=self.free_user,
            defaults={'tier': 'Free', 'is_active': True}
        )
        UserSubscription.objects.update_or_create(
            user=self.premium_user,
            defaults={'tier': 'Premium', 'is_active': True}
        )
        
        # Reload users to clear cached subscription relations
        self.free_user = User.objects.get(pk=self.free_user.pk)
        self.premium_user = User.objects.get(pk=self.premium_user.pk)
        
        # Create dummy HSK/POS words in database
        ZhWord.objects.create(
            word="学习",
            pinyin="xuexi",
            translation_vi="học tập",
            hsk_level="1",
            part_of_speech="verb",
            tags="教育"
        )
        
        self.clone_url = reverse('clone_system_notebook')

    def test_clone_hsk_notebook_as_free_user(self):
        """Free user should be allowed to clone HSK notebooks (free content)."""
        self.client.force_authenticate(user=self.free_user)
        
        response = self.client.post(self.clone_url, {
            "system_notebook_key": "hsk_1",
            "lang": "zh"
        }, format='json')
        
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(Notebook.objects.filter(user=self.free_user, name__contains="HSK 1").exists())

    def test_clone_cefr_notebook_is_rejected(self):
        """CEFR / English notebooks are no longer supported and should return 400."""
        self.client.force_authenticate(user=self.free_user)
        
        response = self.client.post(self.clone_url, {
            "system_notebook_key": "cefr_a1",
            "lang": "en"
        }, format='json')
        
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_clone_pos_notebook_as_free_user_fails(self):
        """Free user should be BLOCKED when trying to clone POS/Tag notebooks (premium content)."""
        self.client.force_authenticate(user=self.free_user)
        
        # Try cloning zh pos_verb
        response = self.client.post(self.clone_url, {
            "system_notebook_key": "pos_verb",
            "lang": "zh"
        }, format='json')
        
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn("Tính năng sao chép sổ tay Từ loại / Chủ đề yêu cầu tài khoản Premium hoặc Pro.", response.data['detail'])

    def test_clone_pos_notebook_as_premium_user(self):
        """Premium user should be allowed to clone POS notebooks."""
        self.client.force_authenticate(user=self.premium_user)
        
        response = self.client.post(self.clone_url, {
            "system_notebook_key": "pos_verb",
            "lang": "zh"
        }, format='json')
        
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(Notebook.objects.filter(user=self.premium_user, name__contains="Từ loại").exists())
