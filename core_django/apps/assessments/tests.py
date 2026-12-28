from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase
from .models import AssessmentTask
from unittest.mock import patch, MagicMock
import subprocess
from django.core.files.uploadedfile import SimpleUploadedFile
from core_project.ws_utils import get_redis_client
from apps.subscriptions.models import VolumeLimitConfig, UserSubscription

User = get_user_model()


class AssessmentSecurityTests(APITestCase):
    def setUp(self):
        # Create users
        self.user_a = User.objects.create_user(username='user_a', password='password123')
        self.user_b = User.objects.create_user(username='user_b', password='password123')

        # Create tasks
        self.task_a = AssessmentTask.objects.create(
            user=self.user_a,
            audio_file='audio_temp/test_a.wav',
            target_text='你好',
            language='zh',
            status='PENDING'
        )
        self.task_b = AssessmentTask.objects.create(
            user=self.user_b,
            audio_file='audio_temp/test_b.wav',
            target_text='谢谢',
            language='zh',
            status='PENDING'
        )
        self.task_anonymous = AssessmentTask.objects.create(
            user=None,
            audio_file='audio_temp/test_anon.wav',
            target_text='测试',
            language='zh',
            status='PENDING'
        )

    def test_owner_can_access_own_task(self):
        self.client.force_authenticate(user=self.user_a)
        url = reverse('assessment_status', kwargs={'task_id': str(self.task_a.id)})
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['id'], str(self.task_a.id))

    def test_other_user_cannot_access_task_forbidden(self):
        self.client.force_authenticate(user=self.user_b)
        url = reverse('assessment_status', kwargs={'task_id': str(self.task_a.id)})
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_anonymous_user_cannot_access_user_task_forbidden(self):
        url = reverse('assessment_status', kwargs={'task_id': str(self.task_a.id)})
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_anonymous_user_can_access_anonymous_task(self):
        url = reverse('assessment_status', kwargs={'task_id': str(self.task_anonymous.id)})
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['id'], str(self.task_anonymous.id))


class AssessmentValidationTests(APITestCase):
    def setUp(self):
        self.redis_client = get_redis_client()
        self.user = User.objects.create_user(username='test_val_user', password='password123')
        
        # Setup limits (5MB / min, 50MB / hr, 250MB / day)
        VolumeLimitConfig.objects.all().delete()
        VolumeLimitConfig.objects.create(
            tier="Free",
            mb_per_minute=5,
            mb_per_hour=50,
            mb_per_day=250
        )
        sub, _ = UserSubscription.objects.get_or_create(user=self.user)
        sub.tier = "Free"
        sub.save()
        
        self.user_id = f"user:{self.user.id}"
        # Clear redis keys
        self.redis_client.delete(f"vol:{self.user_id}:min")
        self.redis_client.delete(f"vol:{self.user_id}:hr")
        self.redis_client.delete(f"vol:{self.user_id}:day")
        self.redis_client.delete("config:service_available")

    def tearDown(self):
        self.redis_client.delete(f"vol:{self.user_id}:min")
        self.redis_client.delete(f"vol:{self.user_id}:hr")
        self.redis_client.delete(f"vol:{self.user_id}:day")
        self.redis_client.delete("config:service_available")

    @patch('apps.assessments.views.is_service_available')
    def test_submit_service_unavailable(self, mock_service_available):
        mock_service_available.return_value = False
        self.client.force_authenticate(user=self.user)
        url = reverse('submit_assessment')
        
        audio = SimpleUploadedFile("audio.wav", b"fake audio data", content_type="audio/wav")
        response = self.client.post(url, {'audio': audio, 'language': 'zh', 'target_text': '你好'})
        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertIn("bảo trì", response.data['message'])

    def test_submit_file_too_large(self):
        # Setup Pro volume limit config so the middleware allows it (view will reject)
        VolumeLimitConfig.objects.create(
            tier="Pro",
            mb_per_minute=10,
            mb_per_hour=100,
            mb_per_day=500
        )

        # Set user tier to Pro to check 2MB limit
        sub = self.user.subscription
        sub.tier = "Pro"
        sub.save()

        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')
        url = reverse('submit_assessment')
        
        # 2MB + 10 bytes file
        large_content = b"x" * (2 * 1024 * 1024 + 10)
        audio = SimpleUploadedFile("audio.wav", large_content, content_type="audio/wav")
        
        # Seed some usage in Redis to check refund
        self.redis_client.setex(f"vol:{self.user_id}:min", 60, 5000)
        
        response = self.client.post(url, {'audio': audio, 'language': 'zh', 'target_text': '你好'})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("vượt quá giới hạn tối đa cho phép cho gói của bạn (2.00MB)", response.data['error'])
        
        # Check that quota was refunded back close to original seeded value (allowing boundary/metadata overhead)
        min_val = self.redis_client.get(f"vol:{self.user_id}:min")
        self.assertAlmostEqual(int(min_val), 5000, delta=500)

    @patch('apps.assessments.views.process_audio_task.apply_async')
    def test_submit_file_too_long(self, mock_apply_async):
        self.client.force_authenticate(user=self.user)
        url = reverse('submit_assessment')
        
        audio = SimpleUploadedFile("audio.wav", b"fake audio data", content_type="audio/wav")
        
        # Seed usage
        self.redis_client.setex(f"vol:{self.user_id}:min", 60, 5000)
        
        response = self.client.post(url, {'audio': audio, 'language': 'zh', 'target_text': '你好'})
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        
        # Check task was queued with duration_limit=30 (Free limit)
        mock_apply_async.assert_called_once()
        self.assertEqual(mock_apply_async.call_args[1]['kwargs']['duration_limit'], 30)

    def test_submit_ffprobe_validation_inside_task(self):
        # We test the background task itself directly!
        from apps.assessments.tasks import process_audio_task
        from apps.assessments.models import AssessmentTask
        import subprocess
        
        # Create a pending task
        task = AssessmentTask.objects.create(
            user=self.user,
            audio_file=SimpleUploadedFile("audio.wav", b"fake audio data", content_type="audio/wav"),
            target_text='hello',
            language='en',
            status='PENDING',
            queue_name='queue_free'
        )
        
        self.redis_client.setex(f"vol:{self.user_id}:min", 60, 5000)
        original_file_path = task.audio_file.path
        
        # Mock subprocess to simulate ffprobe returning 40.0 seconds
        with patch('apps.assessments.tasks.subprocess.run') as mock_run, \
             patch('apps.assessments.tasks.os.path.exists') as mock_exists:
            mock_exists.return_value = True
            mock_process = MagicMock()
            mock_process.returncode = 0
            mock_process.stdout = "40.0\n"
            mock_run.return_value = mock_process
            
            result = process_audio_task.__wrapped__(assessment_id=str(task.id), file_path=original_file_path, target_text='hello', language='en', user_id=self.user.id, rate_limit_user_id=self.user_id, duration_limit=30)
            
            task.refresh_from_db()
            self.assertEqual(task.status, 'FAILED')
            self.assertIn("vượt quá giới hạn tối đa cho phép", task.error_message)
            
        # Mock subprocess to simulate ffprobe timeout
        task.status = 'PENDING'
        task.audio_file.name = "audio.wav"
        task.save()
        with patch('apps.assessments.tasks.subprocess.run') as mock_run, \
             patch('apps.assessments.tasks.os.path.exists') as mock_exists:
            mock_exists.return_value = True
            mock_run.side_effect = subprocess.TimeoutExpired(cmd=['ffprobe'], timeout=5)
            
            result = process_audio_task.__wrapped__(assessment_id=str(task.id), file_path=original_file_path, target_text='hello', language='en', user_id=self.user.id, rate_limit_user_id=self.user_id, duration_limit=30)
            
            task.refresh_from_db()
            self.assertEqual(task.status, 'FAILED')
            self.assertIn("Quá thời gian phân tích thời lượng", task.error_message)
