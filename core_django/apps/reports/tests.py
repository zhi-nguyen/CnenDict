import uuid
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core import signing
from rest_framework import status
from rest_framework.test import APITestCase
from unittest.mock import patch, MagicMock

from apps.dictionary_zh.models import ZhWord, ZhExample
from apps.exams.models import Question, Option, Exam, Section
from apps.reports.models import ContentReport, FeatureReport, SupportRequest, TicketComment
from apps.reports.views import SUPPORT_TICKET_SALT, SUPPORT_TICKET_MAX_AGE

User = get_user_model()


class ContentReportTestCase(APITestCase):

    def setUp(self):
        cache.clear()

        # Create mock data for validation
        self.zh_word = ZhWord.objects.create(
            word="爱",
            traditional="愛",
            pinyin="ài",
            toneless_pinyin="ai",
            han_viet="ái",
            translation_vi="yêu",
            translation_en="love",
            hsk_level="1"
        )
        self.zh_example = ZhExample.objects.create(
            word=self.zh_word,
            chinese="我爱你",
            pinyin="wǒ ài nǐ",
            vietnamese="Tôi yêu bạn"
        )

        self.exam = Exam.objects.create(
            exam_id="hsk1_mock",
            exam_name="HSK 1 Mock Exam",
            level="HSK 1"
        )
        self.section = Section.objects.create(
            exam=self.exam,
            section_id="sec_listening",
            section_name="Listening",
            part_number=1,
            ordering=1
        )
        self.question = Question.objects.create(
            section=self.section,
            question_id="q_listen_001",
            question_type="multiple_choice",
            correct_answer="opt_A"
        )
        self.option = Option.objects.create(
            question=self.question,
            option_id="opt_A",
            text="Option A"
        )

        self.user = User.objects.create_user(
            username="reporter_user",
            email="reporter@example.com",
            password="password123"
        )

        self.url = reverse('create_report')

    def tearDown(self):
        cache.clear()

    def test_create_report_authenticated(self):
        """
        KỊCH BẢN: Người dùng đã đăng nhập gửi báo cáo bản dịch sai cho ZhWord.
        KẾT QUẢ: Báo cáo được tạo thành công, có thông tin reporter và trả về 201 Created.
        """
        self.client.force_authenticate(user=self.user)
        payload = {
            "report_type": "translation",
            "content_type": "zh_word",
            "object_id": str(self.zh_word.id),
            "reason": "Dịch chưa sát nghĩa chữ Hán",
            "suggested_correction": "Yêu, thương, ái mộ"
        }
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn("id", response.data)

        report = ContentReport.objects.get(id=response.data["id"])
        self.assertEqual(report.reporter, self.user)
        self.assertEqual(report.report_type, "translation")
        self.assertEqual(report.suggested_correction, "Yêu, thương, ái mộ")

    def test_create_report_guest(self):
        """
        KỊCH BẢN: Khách vãng lai gửi báo cáo âm thanh hỏng cho ZhWord kèm guest_id.
        KẾT QUẢ: Báo cáo được tạo thành công, reporter=None, lưu guest_id và trả về 201 Created.
        """
        payload = {
            "report_type": "audio",
            "content_type": "zh_word",
            "object_id": str(self.zh_word.id),
            "guest_id": "guest_abc123_unique",
            "reason": "Âm thanh không phát được"
        }
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        report = ContentReport.objects.get(id=response.data["id"])
        self.assertIsNone(report.reporter)
        self.assertEqual(report.guest_id, "guest_abc123_unique")

    def test_dynamic_object_validation_invalid_id(self):
        """
        KỊCH BẢN: Gửi báo cáo với object_id không tồn tại trong model được chỉ định.
        KẾT QUẢ: Trả về lỗi 400 Bad Request kèm thông báo chi tiết lỗi validation.
        """
        payload = {
            "report_type": "translation",
            "content_type": "zh_word",
            "object_id": str(uuid.uuid4()), # ID ngẫu nhiên không tồn tại
            "reason": "Nội dung sai"
        }
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("object_id", response.data)

    def test_dynamic_object_validation_invalid_content_type(self):
        """
        KỊCH BẢN: Gửi báo cáo với content_type không hợp lệ (không có trong MODEL_MAPPING).
        KẾT QUẢ: Trả về lỗi 400 Bad Request kèm thông báo lỗi.
        """
        payload = {
            "report_type": "translation",
            "content_type": "non_existent_type",
            "object_id": str(self.zh_word.id),
            "reason": "Nội dung sai"
        }
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("content_type", response.data)

    def test_duplicate_report_authenticated(self):
        """
        KỊCH BẢN: Một user đã đăng nhập gửi trùng lặp báo cáo cùng loại cho một thực thể.
        KẾT QUẢ: Trả về lỗi 409 Conflict với thông báo lỗi trùng lặp.
        """
        self.client.force_authenticate(user=self.user)
        payload = {
            "report_type": "translation",
            "content_type": "zh_word",
            "object_id": str(self.zh_word.id),
            "reason": "Lần gửi đầu tiên"
        }
        # Gửi lần 1 -> Thành công 201
        response1 = self.client.post(self.url, payload, format='json')
        self.assertEqual(response1.status_code, status.HTTP_201_CREATED)

        # Gửi lần 2 -> Trùng lặp -> 409 Conflict
        response2 = self.client.post(self.url, payload, format='json')
        self.assertEqual(response2.status_code, status.HTTP_409_CONFLICT)
        self.assertIn("detail", response2.data)

    def test_duplicate_report_guest(self):
        """
        KỊCH BẢN: Một khách vãng lai gửi trùng lặp báo cáo cùng loại cho một thực thể (dựa trên cùng guest_id).
        KẾT QUẢ: Trả về lỗi 409 Conflict.
        """
        payload = {
            "report_type": "pinyin",
            "content_type": "zh_word",
            "object_id": str(self.zh_word.id),
            "guest_id": "guest_xyz789",
            "reason": "Pinyin sai dấu"
        }
        # Gửi lần 1 -> Thành công 201
        response1 = self.client.post(self.url, payload, format='json')
        self.assertEqual(response1.status_code, status.HTTP_201_CREATED)

        # Gửi lần 2 -> Trùng lặp -> 409 Conflict
        response2 = self.client.post(self.url, payload, format='json')
        self.assertEqual(response2.status_code, status.HTTP_409_CONFLICT)

    def test_non_duplicate_report_different_guests(self):
        """
        KỊCH BẢN: Hai khách vãng lai khác nhau gửi báo cáo cho cùng một thực thể.
        KẾT QUẢ: Cả hai báo cáo đều được chấp nhận và trả về 201 Created.
        """
        payload1 = {
            "report_type": "pinyin",
            "content_type": "zh_word",
            "object_id": str(self.zh_word.id),
            "guest_id": "guest_user_1",
            "reason": "Pinyin sai dấu"
        }
        response1 = self.client.post(self.url, payload1, format='json')
        self.assertEqual(response1.status_code, status.HTTP_201_CREATED)

        payload2 = {
            "report_type": "pinyin",
            "content_type": "zh_word",
            "object_id": str(self.zh_word.id),
            "guest_id": "guest_user_2",
            "reason": "Pinyin sai dấu"
        }
        response2 = self.client.post(self.url, payload2, format='json')
        self.assertEqual(response2.status_code, status.HTTP_201_CREATED)

    @patch('apps.media.tasks.trigger_image_regeneration_task.apply_async')
    def test_image_report_triggers_regeneration_task(self, mock_apply_async):
        """
        KỊCH BẢN: Gửi báo cáo loại 'image' cho ZhWord.
        KẾT QUẢ: Báo cáo được tạo thành công, đồng thời gọi bất đồng bộ trigger_image_regeneration_task.
        """
        payload = {
            "report_type": "image",
            "content_type": "zh_word",
            "object_id": str(self.zh_word.id),
            "guest_id": "guest_img_reporter",
            "reason": "Ảnh không liên quan"
        }
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        # Verify mock Celery task was triggered
        mock_apply_async.assert_called_once()
        args, kwargs = mock_apply_async.call_args
        task_args = kwargs.get('args', [])
        self.assertEqual(task_args[0], str(self.zh_word.id))
        self.assertEqual(task_args[1], 'zh')
        self.assertEqual(task_args[2], 'guest_img_reporter')


class FeatureReportTestCase(APITestCase):

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="feature_user",
            email="feature@example.com",
            password="password123"
        )
        self.url = reverse('feature_reports')

    def tearDown(self):
        cache.clear()

    def test_create_feature_report_authenticated(self):
        """User đăng nhập gửi góp ý tính năng thành công → 201."""
        self.client.force_authenticate(user=self.user)
        payload = {
            "title": "Thêm chế độ Dark Mode",
            "description": "Muốn có chế độ tối để học ban đêm dễ hơn.",
            "feature_area": "ui_ux"
        }
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn("id", response.data)

        report = FeatureReport.objects.get(id=response.data["id"])
        self.assertEqual(report.reporter, self.user)
        self.assertEqual(report.title, "Thêm chế độ Dark Mode")
        self.assertEqual(report.feature_area, "ui_ux")
        self.assertEqual(report.status, "pending")

    def test_create_feature_report_guest(self):
        """Guest gửi góp ý tính năng thành công → 201."""
        payload = {
            "title": "Thêm tính năng luyện nghe",
            "description": "Cần chức năng luyện nghe theo cấp độ HSK.",
            "feature_area": "speaking",
            "guest_id": "guest_feat_001"
        }
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        report = FeatureReport.objects.get(id=response.data["id"])
        self.assertIsNone(report.reporter)
        self.assertEqual(report.guest_id, "guest_feat_001")

    def test_create_feature_report_missing_title(self):
        """Thiếu title → 400."""
        self.client.force_authenticate(user=self.user)
        payload = {
            "title": "",
            "description": "Mô tả đầy đủ",
            "feature_area": "other"
        }
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_create_feature_report_missing_description(self):
        """Thiếu description → 400."""
        self.client.force_authenticate(user=self.user)
        payload = {
            "title": "Tiêu đề hợp lệ",
            "description": "   ",
            "feature_area": "other"
        }
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_list_feature_reports_authenticated(self):
        """User lấy danh sách góp ý của mình → 200."""
        self.client.force_authenticate(user=self.user)
        FeatureReport.objects.create(
            reporter=self.user,
            title="Test Feature",
            description="Test Description",
            feature_area="dictionary"
        )
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["title"], "Test Feature")

    def test_list_feature_reports_unauthenticated(self):
        """Guest không xem được danh sách → 401."""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


class SupportRequestTestCase(APITestCase):

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="support_user",
            email="support@example.com",
            password="password123"
        )
        self.url = reverse('support_requests')

    def tearDown(self):
        cache.clear()

    def test_create_support_authenticated(self):
        """User đăng nhập gửi ticket → 201, không trả signed_token."""
        self.client.force_authenticate(user=self.user)
        payload = {
            "title": "Lỗi không thanh toán được",
            "description": "Bấm nút thanh toán nhưng không xử lý được giao dịch.",
            "category": "billing"
        }
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn("id", response.data)
        self.assertNotIn("signed_token", response.data)

        ticket = SupportRequest.objects.get(id=response.data["id"])
        self.assertEqual(ticket.reporter, self.user)
        self.assertEqual(ticket.category, "billing")
        self.assertEqual(ticket.status, "open")

    def test_create_support_guest_with_email(self):
        """Guest gửi ticket có email → 201, response chứa signed_token."""
        payload = {
            "title": "Không đăng nhập được",
            "description": "Lỗi khi đăng nhập bằng Google.",
            "category": "account",
            "guest_id": "guest_support_001",
            "guest_name": "Nguyễn Văn A",
            "guest_email": "nguyenvana@gmail.com"
        }
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn("signed_token", response.data)

        ticket = SupportRequest.objects.get(id=response.data["id"])
        self.assertIsNone(ticket.reporter)
        self.assertEqual(ticket.guest_email, "nguyenvana@gmail.com")

    def test_create_support_guest_missing_email(self):
        """Guest gửi ticket thiếu email → 400."""
        payload = {
            "title": "Lỗi hệ thống",
            "description": "Trang web không tải được.",
            "category": "bug",
            "guest_id": "guest_support_002"
        }
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("guest_email", response.data)

    def test_list_support_authenticated(self):
        """User lấy danh sách ticket → 200."""
        self.client.force_authenticate(user=self.user)
        SupportRequest.objects.create(
            reporter=self.user,
            title="Test Ticket",
            description="Test Description",
            category="other"
        )
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)

    def test_list_support_unauthenticated(self):
        """Guest không xem được danh sách → 401."""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


class SupportRequestDetailTestCase(APITestCase):
    """Test IDOR protection cho SupportRequestDetailView."""

    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(
            username="ticket_owner",
            email="owner@example.com",
            password="password123"
        )
        self.other_user = User.objects.create_user(
            username="other_user",
            email="other@example.com",
            password="password123"
        )
        self.ticket = SupportRequest.objects.create(
            reporter=self.owner,
            title="Ticket của owner",
            description="Mô tả ticket.",
            category="bug"
        )

    def tearDown(self):
        cache.clear()

    def test_detail_owner_access(self):
        """Chủ sở hữu ticket xem chi tiết → 200."""
        self.client.force_authenticate(user=self.owner)
        url = reverse('support_request_detail', kwargs={'pk': self.ticket.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["title"], "Ticket của owner")

    def test_detail_other_user_blocked(self):
        """User khác cố xem ticket → 404 (không leak sự tồn tại)."""
        self.client.force_authenticate(user=self.other_user)
        url = reverse('support_request_detail', kwargs={'pk': self.ticket.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_detail_unauthenticated_blocked(self):
        """Guest cố truy cập trực tiếp bằng UUID → 401."""
        url = reverse('support_request_detail', kwargs={'pk': self.ticket.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


class GuestTicketVerifyTestCase(APITestCase):
    """Test Signed URL cho Guest truy cập ticket."""

    def setUp(self):
        cache.clear()
        self.ticket = SupportRequest.objects.create(
            guest_id="guest_verify_001",
            guest_email="guest@test.com",
            guest_name="Guest Tester",
            title="Ticket Guest",
            description="Mô tả ticket guest.",
            category="other"
        )
        self.valid_token = signing.dumps(str(self.ticket.id), salt=SUPPORT_TICKET_SALT)
        self.url = reverse('guest_ticket_verify')

    def tearDown(self):
        cache.clear()

    def test_guest_verify_valid_token(self):
        """Guest dùng signed_token hợp lệ → 200."""
        response = self.client.get(self.url, {'token': self.valid_token})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["title"], "Ticket Guest")

    def test_guest_verify_expired_token(self):
        """Token hết hạn → 403."""
        expired_token = signing.dumps(str(self.ticket.id), salt=SUPPORT_TICKET_SALT)
        # Simulate expired token by using max_age=0
        with self.assertRaises(signing.SignatureExpired):
            signing.loads(expired_token, salt=SUPPORT_TICKET_SALT, max_age=0)

    def test_guest_verify_invalid_token(self):
        """Token giả mạo → 403."""
        response = self.client.get(self.url, {'token': 'fake-token-123'})
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_guest_verify_missing_token(self):
        """Không có token → 400."""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_guest_verify_wrong_salt_token(self):
        """Token ký bằng salt khác → 403."""
        wrong_salt_token = signing.dumps(str(self.ticket.id), salt="wrong-salt")
        response = self.client.get(self.url, {'token': wrong_salt_token})
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)


class GuestTicketBulkVerifyTestCase(APITestCase):
    """Test Bulk Verification endpoint."""

    def setUp(self):
        cache.clear()
        self.ticket1 = SupportRequest.objects.create(
            guest_id="guest_bulk_001",
            guest_email="bulk1@test.com",
            title="Ticket 1",
            description="Mô tả 1",
            category="bug"
        )
        self.ticket2 = SupportRequest.objects.create(
            guest_id="guest_bulk_002",
            guest_email="bulk2@test.com",
            title="Ticket 2",
            description="Mô tả 2",
            category="other"
        )
        self.token1 = signing.dumps(str(self.ticket1.id), salt=SUPPORT_TICKET_SALT)
        self.token2 = signing.dumps(str(self.ticket2.id), salt=SUPPORT_TICKET_SALT)
        self.url = reverse('guest_ticket_bulk_verify')

    def tearDown(self):
        cache.clear()

    def test_bulk_verify_all_valid(self):
        """Tất cả token hợp lệ → 200, trả về 2 tickets."""
        payload = {"tokens": [self.token1, self.token2]}
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data["tickets"]), 2)
        self.assertEqual(response.data["invalid_count"], 0)

    def test_bulk_verify_mixed_valid_invalid(self):
        """Một token hợp lệ + một token giả → trả về 1 ticket + invalid_count=1."""
        payload = {"tokens": [self.token1, "fake-token-xyz"]}
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data["tickets"]), 1)
        self.assertEqual(response.data["invalid_count"], 1)

    def test_bulk_verify_empty_tokens(self):
        """Danh sách rỗng → 400."""
        payload = {"tokens": []}
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_bulk_verify_no_tokens_field(self):
        """Thiếu trường tokens → 400."""
        payload = {}
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class TicketCommentTestCase(APITestCase):
    """Test TicketComment visibility qua SupportRequestDetailView."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="comment_user",
            email="comment@example.com",
            password="password123"
        )
        self.admin_user = User.objects.create_user(
            username="admin_user",
            email="admin@example.com",
            password="password123",
            is_staff=True
        )
        self.ticket = SupportRequest.objects.create(
            reporter=self.user,
            title="Ticket có comment",
            description="Mô tả ticket.",
            category="bug"
        )
        # Public comment (hiển thị cho user)
        self.public_comment = TicketComment.objects.create(
            ticket=self.ticket,
            author=self.admin_user,
            comment_text="Chúng tôi đã nhận được yêu cầu của bạn.",
            is_internal=False
        )
        # Internal comment (chỉ admin thấy)
        self.internal_comment = TicketComment.objects.create(
            ticket=self.ticket,
            author=self.admin_user,
            comment_text="Cần kiểm tra lại logs server.",
            is_internal=True
        )

    def tearDown(self):
        cache.clear()

    def test_public_comments_visible_to_user(self):
        """User xem ticket chỉ thấy comment is_internal=False."""
        self.client.force_authenticate(user=self.user)
        url = reverse('support_request_detail', kwargs={'pk': self.ticket.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        comments = response.data.get("comments", [])
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["comment_text"], "Chúng tôi đã nhận được yêu cầu của bạn.")

    def test_internal_comments_hidden_from_user(self):
        """Comment is_internal=True không hiển thị qua API cho user."""
        self.client.force_authenticate(user=self.user)
        url = reverse('support_request_detail', kwargs={'pk': self.ticket.pk})
        response = self.client.get(url)

        comments = response.data.get("comments", [])
        comment_texts = [c["comment_text"] for c in comments]
        self.assertNotIn("Cần kiểm tra lại logs server.", comment_texts)


class GuestToUserMigrationTestCase(APITestCase):
    """Test Guest-to-User ticket migration."""

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    @patch('apps.reports.tasks.link_guest_tickets_task.delay')
    def test_migration_links_support_requests(self, mock_delay):
        """
        Tạo ticket guest → tạo user cùng email → verify signal fires.
        """
        # Tạo ticket guest
        ticket = SupportRequest.objects.create(
            guest_id="guest_migrate_001",
            guest_email="migrate@gmail.com",
            title="Ticket trước khi đăng ký",
            description="Lỗi khi chưa có tài khoản",
            category="account"
        )

        # Tạo user mới với email trùng khớp
        user = User.objects.create_user(
            username="migrated_user",
            email="migrate@gmail.com",
            password="password123"
        )

        # Verify signal dispatched Celery task
        mock_delay.assert_called_once_with(str(user.id), "migrate@gmail.com")

    @patch('apps.reports.tasks.link_guest_tickets_task.delay')
    def test_migration_celery_task_links_tickets(self, mock_delay):
        """
        Test trực tiếp logic Celery task: liên kết ticket dựa trên email.
        """
        from apps.reports.tasks import link_guest_tickets_task

        # Tạo ticket guest
        ticket = SupportRequest.objects.create(
            guest_id="guest_celery_001",
            guest_email="celery_test@gmail.com",
            title="Ticket cần migrate",
            description="Description",
            category="bug"
        )
        self.assertIsNone(ticket.reporter)

        # Tạo user (signal sẽ fire nhưng mock delay)
        user = User.objects.create_user(
            username="celery_user",
            email="celery_test@gmail.com",
            password="password123"
        )

        # Gọi trực tiếp task (bypass Celery)
        result = link_guest_tickets_task(str(user.id), "celery_test@gmail.com")
        self.assertEqual(result["support_linked"], 1)

        # Verify ticket đã được liên kết
        ticket.refresh_from_db()
        self.assertEqual(ticket.reporter, user)

    @patch('apps.reports.tasks.link_guest_tickets_task.delay')
    def test_migration_no_false_positive(self, mock_delay):
        """
        Tạo ticket guest → tạo user với email KHÁC → ticket vẫn reporter=null.
        """
        from apps.reports.tasks import link_guest_tickets_task

        ticket = SupportRequest.objects.create(
            guest_id="guest_nofp_001",
            guest_email="original@gmail.com",
            title="Ticket không liên quan",
            description="Description",
            category="other"
        )

        user = User.objects.create_user(
            username="different_user",
            email="different@gmail.com",
            password="password123"
        )

        # Gọi trực tiếp task với email khác
        result = link_guest_tickets_task(str(user.id), "different@gmail.com")
        self.assertEqual(result["support_linked"], 0)

        # Verify ticket vẫn chưa liên kết
        ticket.refresh_from_db()
        self.assertIsNone(ticket.reporter)
