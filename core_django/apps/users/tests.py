from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from unittest.mock import patch, MagicMock
from django.core.files.storage import default_storage
from apps.users.tasks import sync_firebase_avatar_task
from rest_framework.test import APITestCase
from rest_framework.views import APIView
from core_project.exceptions import custom_exception_handler
import os

User = get_user_model()

class UsersCeleryTasksTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='testuser',
            email='test@example.com',
            password='password123',
            firebase_uid='test_firebase_uid_123'
        )

    def tearDown(self):
        self.user.refresh_from_db()
        if self.user.avatar and default_storage.exists(self.user.avatar.name):
            default_storage.delete(self.user.avatar.name)

    @patch('core_project.ws_utils.ws_notify')
    @patch('apps.users.tasks.socket.gethostbyname')
    @patch('apps.users.tasks.requests.get')
    def test_sync_firebase_avatar_task_success(self, mock_get, mock_gethostbyname, mock_ws_notify):
        """Kiểm tra task đồng bộ avatar thành công khi URL hợp lệ."""
        mock_gethostbyname.return_value = '8.8.8.8'
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.content = b'fake_image_binary_data'
        mock_get.return_value = mock_response

        # Chạy task đồng bộ trực tiếp
        sync_firebase_avatar_task(self.user.id, 'https://lh3.googleusercontent.com/a/mock_avatar')

        self.user.refresh_from_db()
        self.assertIn('avatar_test_firebase_uid_123', self.user.avatar.name)
        self.assertEqual(self.user.avatar.file.read(), b'fake_image_binary_data')
        
        # Xác thực ws_notify được gọi
        mock_ws_notify.assert_called_once_with(
            user_id=self.user.id,
            event_type="avatar_complete",
            title="Đồng bộ ảnh đại diện thành công",
            payload={"avatar_url": self.user.avatar.url},
            persist=False
        )

    @patch('apps.users.tasks.requests.get')
    def test_sync_firebase_avatar_task_untrusted_domain(self, mock_get):
        """Kiểm tra task chặn không tải khi URL không nằm trong whitelist."""
        sync_firebase_avatar_task(self.user.id, 'https://malicious-domain.com/avatar.jpg')

        self.user.refresh_from_db()
        self.assertFalse(bool(self.user.avatar))
        mock_get.assert_not_called()

    @patch('apps.users.tasks.requests.get')
    def test_sync_firebase_avatar_task_private_ip_ssrf(self, mock_get):
        """Kiểm tra task chặn SSRF chống tải từ IP private."""
        sync_firebase_avatar_task(self.user.id, 'http://127.0.0.1/avatar.jpg')
        sync_firebase_avatar_task(self.user.id, 'http://192.168.1.1/avatar.jpg')

        self.user.refresh_from_db()
        self.assertFalse(bool(self.user.avatar))
        mock_get.assert_not_called()

    @patch('apps.users.tasks.requests.get')
    def test_sync_firebase_avatar_task_non_existent_user(self, mock_get):
        """Kiểm tra task xử lý êm thấm khi không tìm thấy user_id trong DB."""
        sync_firebase_avatar_task(999999, 'https://lh3.googleusercontent.com/a/mock_avatar')
        mock_get.assert_not_called()


@patch('apps.users.views.firebase_auth.verify_id_token')
@patch('apps.users.tasks.sync_firebase_avatar_task.apply_async')
class FirebaseLoginAsyncIntegrationTestCase(TestCase):
    def test_firebase_login_triggers_celery_task_async(self, mock_apply_async, mock_verify_token):
        """Kiểm tra FirebaseLoginView gọi Celery task bất đồng bộ sau khi commit transaction."""
        mock_verify_token.return_value = {
            'uid': 'firebase_mock_uid_987',
            'email': 'mockasyncuser@example.com',
            'name': 'Mock Async User',
            'picture': 'https://lh3.googleusercontent.com/a/mock_avatar',
            'email_verified': True
        }

        # Sử dụng captureOnCommitCallbacks để kích hoạt callback của on_commit
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post('/api/v1/users/firebase-login/', {
                'id_token': 'fake_firebase_token'
            }, format='json')

        self.assertEqual(response.status_code, 200)

        # Lấy user vừa tạo để so sánh id
        User = get_user_model()
        user = User.objects.get(firebase_uid='firebase_mock_uid_987')

        # Xác thực Celery task được trigger bất đồng bộ với đúng tham số
        mock_apply_async.assert_called_once_with(args=[str(user.id), 'https://lh3.googleusercontent.com/a/mock_avatar'])

    def test_firebase_login_fails_when_email_not_verified(self, mock_apply_async, mock_verify_token):
        """Kiểm tra FirebaseLoginView trả về 403 khi email chưa được xác minh."""
        mock_verify_token.return_value = {
            'uid': 'firebase_mock_uid_111',
            'email': 'unverified@example.com',
            'name': 'Unverified User',
            'email_verified': False
        }

        response = self.client.post('/api/v1/users/firebase-login/', {
            'id_token': 'fake_firebase_token'
        }, format='json')

        self.assertEqual(response.status_code, 403)
        self.assertIn("Email chưa được xác nhận", response.data['detail'])


class ExceptionHandlerTestCase(APITestCase):
    def test_database_error_returns_json_503(self):
        from django.db import OperationalError
        exc = OperationalError("FATAL: connection lost")
        context = {
            'view': APIView(),
            'request': None
        }
        response = custom_exception_handler(exc, context)
        self.assertIsNotNone(response)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data['error'], 'DatabaseUnavailable')
        self.assertIn('kết nối cơ sở dữ liệu', response.data['message'])

    def test_redis_error_returns_json_503(self):
        from redis.exceptions import ConnectionError
        exc = ConnectionError("Could not connect to Redis")
        context = {
            'view': APIView(),
            'request': None
        }
        response = custom_exception_handler(exc, context)
        self.assertIsNotNone(response)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data['error'], 'CacheServiceUnavailable')
        self.assertIn('bộ nhớ đệm', response.data['message'])

    def test_general_error_returns_json_500(self):
        exc = ValueError("Some weird value error")
        context = {
            'view': APIView(),
            'request': None
        }
        response = custom_exception_handler(exc, context)
        self.assertIsNotNone(response)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.data['error'], 'InternalServerError')
        self.assertIn('lỗi nội bộ', response.data['message'])



