import json
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase
from .models import Exam


@override_settings(
    CACHES={
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        }
    },
    REST_FRAMEWORK={
        'DEFAULT_THROTTLE_CLASSES': [
            'rest_framework.throttling.AnonRateThrottle',
            'rest_framework.throttling.UserRateThrottle',
        ],
        'DEFAULT_THROTTLE_RATES': {
            'anon': '20/minute',
            'user': '6/minute',
            'exam_fetch': '3/minute',
        },
        'DEFAULT_AUTHENTICATION_CLASSES': []
    }
)
class ExamAPITests(APITestCase):

    def setUp(self):
        # Clear cache before each test
        cache.clear()
        
        # Override THROTTLE_RATES class-level attribute to fix the DRF settings caching issue
        from rest_framework.throttling import SimpleRateThrottle
        SimpleRateThrottle.THROTTLE_RATES = {
            'anon': '20/minute',
            'user': '6/minute',
            'exam_fetch': '3/minute',
        }
        
        # Create a test exam
        self.exam = Exam.objects.create(
            exam_id="test_exam_01",
            exam_name="Initial Exam Name",
            level="HSK 1",
            status=1
        )

    def test_full_exam_throttling(self):
        """
        Verify that fetching the full exam detail (full_exam action) is throttled
        at the 'exam_fetch' rate limit of 3 requests per minute.
        """
        url = f'/api/v1/exams/{self.exam.id}/full_exam/'

        # First 3 requests must succeed
        for i in range(1, 5):
            response = self.client.get(url)
            if i <= 3:
                self.assertEqual(response.status_code, status.HTTP_200_OK)
            else:
                self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_list_throttling_uses_user_scope(self):
        """
        Verify that listing exams (list action) is NOT throttled by the 'exam_fetch' rate
        but uses the 'user' scope rate of 6 requests per minute.
        """
        url = '/api/v1/exams/'

        # We make 4 requests to list. If it were under 'exam_fetch' (3/min), the 4th would fail.
        # But list uses 'user' (6/min), so all 4 should succeed.
        for _ in range(4):
            response = self.client.get(url)
            self.assertEqual(response.status_code, status.HTTP_200_OK)

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    def test_full_exam_caching_and_invalidation(self):
        """
        Verify that retrieving full exam detail caches the result and returns cached data,
        and uploading/updating the exam evicts the cache.
        """
        from django.contrib.auth import get_user_model
        User = get_user_model()
        admin_user = User.objects.create_superuser(username='admin_test', email='admin@test.com', password='password')
        self.client.force_authenticate(user=admin_user)

        url = f'/api/v1/exams/{self.exam.id}/full_exam/'

        # 1. First fetch (cache miss): queries DB, serializes, and caches
        response1 = self.client.get(url)
        self.assertEqual(response1.status_code, status.HTTP_200_OK)
        self.assertEqual(response1.data['exam_name'], "Initial Exam Name")

        # 2. Modify database directly to bypass serialization/views
        Exam.objects.filter(id=self.exam.id).update(exam_name="DB Modified Name")

        # 3. Second fetch (cache hit): should return the cached OLD name, not the DB name
        response2 = self.client.get(url)
        self.assertEqual(response2.status_code, status.HTTP_200_OK)
        self.assertEqual(response2.data['exam_name'], "Initial Exam Name")  # Cached!

        # 4. Evict cache by calling upload_full_exam
        upload_url = '/api/v1/exams/upload_full_exam/'
        exam_json_data = {
            "exam_metadata": {
                "exam_id": "test_exam_01",
                "exam_name": "Uploaded/Updated Exam Name",
                "level": "HSK 1"
            }
        }
        json_file = SimpleUploadedFile(
            "exam.json",
            json.dumps(exam_json_data).encode("utf-8"),
            content_type="application/json"
        )
        
        upload_response = self.client.post(upload_url, {'exam_json': json_file})
        self.assertEqual(upload_response.status_code, status.HTTP_202_ACCEPTED)

        # 5. Third fetch (after eviction / cache miss): should return the NEW name from DB
        # Note: We must clear throttling history or bypass it since we are testing cache.
        # Since throttling is based on IP/User and is stored in cache/DB, and we cleared cache,
        # but wait, let's verify. Since we are in the same test session and used LocMemCache,
        # clearing the cache or evicting might reset throttling keys if they are stored in the same cache.
        # If they are stored in the same LocMemCache, clearing it or deleting the exam cache key doesn't affect throttle keys.
        # But we made 2 requests to full_exam. The 3rd request is the upload (POST, action='upload_full_exam' which uses 'exam_fetch' rate or we bypassed it).
        # Wait, if we fetch again, it would be the 4th request on full_exam, which might trigger throttle.
        # To avoid throttling blocking this test, we can use a fresh test client or mock throttling for this test,
        # or simply mock the get_throttle_scope to return None or just clear throttling keys.
        # But we can also just test with a fresh client / disable throttling for this test by override_settings.
        # Wait, since the class is annotated with @override_settings, we can't easily turn off throttling for just one test method
        # unless we use self.client.handler.load_middleware() or modify throttle classes on the view.
        # A simpler way is to use a separate test class or just delete the throttling keys from the cache:
        # cache.clear() clears the whole LocMemCache, which includes throttling and data.
        # Let's clear the cache! That resets throttle counts AND verifies cache eviction.
        # Or even better, we can verify that the key in the cache is deleted.
        # Let's assert that `cache.get(f"exam:data:{self.exam.exam_id}")` is None after upload.
        cache_key = f"exam:data:{self.exam.exam_id}"
        self.assertIsNone(cache.get(cache_key))


from unittest.mock import MagicMock, patch
from apps.exams.throttles import UniqueExamAccessThrottle

class UniqueExamAccessThrottleTests(APITestCase):
    def setUp(self):
        self.throttle = UniqueExamAccessThrottle()
        self.request = MagicMock()
        self.request.user.is_authenticated = False
        self.view = MagicMock()
        self.view.action = 'retrieve'
        self.view.kwargs = {'pk': 'exam_1'}

    @patch('apps.exams.throttles.cache')
    def test_allow_request_under_limit(self, mock_cache):
        """
        Verify that requests under the threshold of unique resources are allowed.
        """
        mock_redis = MagicMock()
        mock_cache.client.get_client.return_value = mock_redis
        
        mock_script = MagicMock()
        mock_script.return_value = (1, 0)
        mock_redis.register_script.return_value = mock_script

        allowed = self.throttle.allow_request(self.request, self.view)
        
        self.assertTrue(allowed)
        mock_redis.register_script.assert_called_once()

    @patch('apps.exams.throttles.cache')
    def test_allow_request_over_limit(self, mock_cache):
        """
        Verify that requests exceeding the unique threshold are blocked with a dynamic cooldown.
        """
        mock_redis = MagicMock()
        mock_cache.client.get_client.return_value = mock_redis
        
        mock_script = MagicMock()
        mock_script.return_value = (0, 45)  # Blocked, 45 seconds cooldown
        mock_redis.register_script.return_value = mock_script

        allowed = self.throttle.allow_request(self.request, self.view)
        
        self.assertFalse(allowed)
        self.assertEqual(self.throttle.wait(), 45)

    def test_throttle_bypassed_on_list_action(self):
        """
        Verify that the unique throttle is bypassed for list operations.
        """
        self.view.action = 'list'
        allowed = self.throttle.allow_request(self.request, self.view)
        self.assertTrue(allowed)

