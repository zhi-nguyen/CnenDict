import uuid
import hashlib
import json
from unittest.mock import patch, MagicMock
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient
from django.core.cache import cache
from apps.subscriptions.models import UserSubscription

User = get_user_model()

class MediaEndpointsTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username="mediauser",
            email="mediauser@example.com",
            password="testpassword"
        )
        UserSubscription.objects.update_or_create(
            user=self.user,
            defaults={'tier': 'Free', 'is_active': True}
        )
        self.user.refresh_from_db()
        cache.clear()

    def tearDown(self):
        cache.clear()

    @patch('apps.media.views.generate_word_image_task.apply_async')
    def test_get_word_image_view_anonymous_throttling(self, mock_task):
        """Test that anonymous users are throttled to 5 requests per minute."""
        # Mock celery task return value
        mock_task.return_value = None
        
        # We need a dummy word ID
        word_id = uuid.uuid4()
        url = reverse('get_word_image', kwargs={'lang': 'zh', 'word_id': word_id})
        
        # First 5 requests should not be throttled
        for _ in range(5):
            cache.delete(f"generating:img:zh:{word_id}")
            cache.delete(f"img:zh:{word_id}")
            response = self.client.get(url)
            self.assertNotEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
            
        # The 6th request should return 429 Too Many Requests
        cache.delete(f"generating:img:zh:{word_id}")
        cache.delete(f"img:zh:{word_id}")
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    @patch('apps.media.views.generate_word_image_task.apply_async')
    def test_get_word_image_view_user_throttling(self, mock_task):
        """Test that authenticated users are throttled to 15 requests per minute."""
        mock_task.return_value = None
        self.client.force_authenticate(user=self.user)
        
        word_id = uuid.uuid4()
        url = reverse('get_word_image', kwargs={'lang': 'zh', 'word_id': word_id})
        
        # First 15 requests should not be throttled
        for _ in range(15):
            cache.delete(f"generating:img:zh:{word_id}")
            cache.delete(f"img:zh:{word_id}")
            response = self.client.get(url)
            self.assertNotEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
            
        # The 16th request should return 429 Too Many Requests
        cache.delete(f"generating:img:zh:{word_id}")
        cache.delete(f"img:zh:{word_id}")
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    @patch('apps.media.tts_views.generate_tts_audio_task.apply_async')
    def test_trigger_tts_view_english_word_limit(self, mock_task):
        """Test English word limits (max 200 words) in TriggerTTSView."""
        url = reverse('trigger_tts_generation')
        
        # 1. Under limit (150 words)
        short_text = "word " * 150
        response = self.client.get(f"{url}?text={short_text}&voice=en-US-AriaNeural")
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        
        # 2. Over limit (250 words)
        long_text = "word " * 250
        response = self.client.get(f"{url}?text={long_text}&voice=en-US-AriaNeural")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("vượt quá 200 từ", response.data['error'])

    @patch('apps.media.tts_views.generate_tts_audio_task.apply_async')
    def test_trigger_tts_view_chinese_character_limit(self, mock_task):
        """Test Chinese character limits (max 200 characters) in TriggerTTSView."""
        url = reverse('trigger_tts_generation')
        
        # 1. Under limit (150 Chinese characters)
        short_text = "学" * 150
        response = self.client.get(f"{url}?text={short_text}&voice=zh-CN-XiaoxiaoNeural")
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        
        # 2. Over limit (250 Chinese characters)
        long_text = "学" * 250
        response = self.client.get(f"{url}?text={long_text}&voice=zh-CN-XiaoxiaoNeural")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("vượt quá 200 ký tự", response.data['error'])

    @patch('apps.media.tts_views.generate_tts_audio_task.apply_async')
    def test_tts_dedup_returns_same_task_id(self, mock_task):
        url = reverse('trigger_tts_generation')
        # First request -> PENDING + new task_id
        r1 = self.client.get(f"{url}?text=你好&voice=zh-CN-XiaoxiaoNeural")
        self.assertEqual(r1.status_code, status.HTTP_202_ACCEPTED)
        task_id_1 = r1.data['task_id']
        
        # Second request (same text+voice, within 30s) -> PENDING + same task_id
        r2 = self.client.get(f"{url}?text=你好&voice=zh-CN-XiaoxiaoNeural")
        self.assertEqual(r2.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(r2.data['task_id'], task_id_1)
        
        # Celery task should only be called once
        self.assertEqual(mock_task.call_count, 1)

    def test_batch_tts_status_with_mixed_cache(self):
        url = reverse('batch_tts_status')
        # Pre-populate cache for one word
        text_hash = hashlib.md5("你好:zh-CN-XiaoxiaoNeural".encode('utf-8')).hexdigest()
        cache.set(f"tts:audio:{text_hash}", "https://storage.example.com/tts/abc.mp3", timeout=60)
        
        response = self.client.post(url, data={
            "items": [
                {"text": "你好", "voice": "zh-CN-XiaoxiaoNeural"},
                {"text": "再见", "voice": "zh-CN-XiaoxiaoNeural"}
            ]
        }, format='json')
        
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        results = response.data['results']
        self.assertEqual(len(results), 2)
        
        # We need to handle list ordering (MGET results order matches key list order)
        # item 1: cached
        self.assertEqual(results[0]['text'], '你好')
        self.assertEqual(results[0]['status'], 'cached')
        self.assertEqual(results[0]['audio_url'], "https://storage.example.com/tts/abc.mp3")
        
        # item 2: missing
        self.assertEqual(results[1]['text'], '再见')
        self.assertEqual(results[1]['status'], 'missing')

    def test_batch_tts_status_exceeds_limit(self):
        url = reverse('batch_tts_status')
        items = [{"text": f"word{i}", "voice": "en-US-AriaNeural"} for i in range(51)]
        response = self.client.post(url, data={"items": items}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    @patch('apps.media.tts_views.generate_tts_audio_task.apply_async')
    def test_batch_trigger_tts(self, mock_task):
        url = reverse('batch_tts_trigger')
        
        # 1. Pre-populate cache for "hello"
        hello_hash = hashlib.md5("hello:en-US-AriaNeural".encode('utf-8')).hexdigest()
        cache.set(f"tts:audio:{hello_hash}", "https://storage.example.com/hello.mp3", timeout=60)
        
        # 2. Pre-populate pending for "world"
        world_hash = hashlib.md5("world:en-US-AriaNeural".encode('utf-8')).hexdigest()
        existing_task_id = "existing-task-123"
        cache.set(f"tts:pending:{world_hash}", existing_task_id, timeout=30)
        
        # 3. Call batch-trigger with:
        # - hello (cached)
        # - world (pending)
        # - test (new/missing)
        response = self.client.post(url, data={
            "items": [
                {"text": "hello", "voice": "en-US-AriaNeural"},
                {"text": "world", "voice": "en-US-AriaNeural"},
                {"text": "test", "voice": "en-US-AriaNeural"}
            ]
        }, format='json')
        
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        results = response.data['results']
        self.assertEqual(len(results), 3)
        
        # Check "hello" (cached)
        self.assertEqual(results[0]['text'], 'hello')
        self.assertEqual(results[0]['status'], 'cached')
        self.assertEqual(results[0]['audio_url'], 'https://storage.example.com/hello.mp3')
        
        # Check "world" (pending)
        self.assertEqual(results[1]['text'], 'world')
        self.assertEqual(results[1]['status'], 'pending')
        self.assertEqual(results[1]['task_id'], existing_task_id)
        
        # Check "test" (new/missing)
        self.assertEqual(results[2]['text'], 'test')
        self.assertEqual(results[2]['status'], 'pending')
        self.assertIsNotNone(results[2]['task_id'])
        
        # Only one async Celery task should have been enqueued (for "test")
        self.assertEqual(mock_task.call_count, 1)

    def test_batch_trigger_tts_exceeds_limit(self):
        url = reverse('batch_tts_trigger')
        items = [{"text": f"word{i}", "voice": "en-US-AriaNeural"} for i in range(51)]
        response = self.client.post(url, data={"items": items}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

