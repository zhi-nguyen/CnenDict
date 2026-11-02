from django.urls import reverse
from rest_framework.test import APITestCase
from rest_framework import status
from django.core.cache import cache
from unittest.mock import patch, MagicMock
from django.contrib.auth import get_user_model
from apps.subscriptions.models import UserSubscription
from apps.dictionary_zh.models import ZhWord, ZhExample

User = get_user_model()

class AIFallbackGatewayTestCase(APITestCase):

    def setUp(self):
        # Dọn sạch cache trước mỗi test case
        cache.clear()
        
        # Mock redis client get_client to raise Exception, forcing local memory cache usage in tests
        # so that throttle counters are properly isolated and cleared.
        if hasattr(cache, 'client') and hasattr(cache.client, 'get_client'):
            self.patcher = patch.object(cache.client, 'get_client', side_effect=Exception("Force local cache"))
            self.patcher.start()
        
        # Tạo dữ liệu từ điển mẫu
        self.word_hsk = ZhWord.objects.create(
            word="爱",
            traditional="愛",
            pinyin="ài",
            toneless_pinyin="ai",
            han_viet="ái",
            translation_vi="yêu",
            translation_en="love",
            hsk_level="1"
        )
        self.example_hsk = ZhExample.objects.create(
            word=self.word_hsk,
            chinese="我爱你",
            pinyin="wǒ ài nǐ",
            vietnamese="Tôi yêu bạn"
        )

        # Tạo các người dùng khác nhau (UserSubscription tự động tạo do post_save signal)
        self.free_user = User.objects.create_user(username="free_user", email="free@example.com", password="password123")
        self.free_user.subscription.tier = "Free"
        self.free_user.subscription.save()

        self.plus_user = User.objects.create_user(username="plus_user", email="plus@example.com", password="password123")
        self.plus_user.subscription.tier = "Plus"
        self.plus_user.subscription.save()

        self.pro_user = User.objects.create_user(username="pro_user", email="pro@example.com", password="password123")
        self.pro_user.subscription.tier = "Pro"
        self.pro_user.subscription.save()

        self.premium_user = User.objects.create_user(username="premium_user", email="premium@example.com", password="password123")
        self.premium_user.subscription.tier = "Premium"
        self.premium_user.subscription.save()

    def tearDown(self):
        cache.clear()
        if hasattr(self, 'patcher'):
            self.patcher.stop()

    def test_db_hit_no_throttling(self):
        """
        KỊCH BẢN: Tìm kiếm từ khóa tồn tại sẵn trong CSDL (DB Hit).
        KẾT QUẢ: Trả về kết quả tức thì từ DB, không kích hoạt cơ chế Throttling hay gọi AI.
        """
        url = reverse('zh_word_search') + "?q=爱"
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertGreater(len(response.data['results']), 0)
        self.assertEqual(response.data['results'][0]['word'], "爱")

    @patch('apps.dictionary_zh.tasks.translate_pure_text_task.apply_async')
    def test_db_miss_ai_cache_miss_creates_celery_task(self, mock_apply_async):
        """
        KỊCH BẢN: DB Miss & AI Cache Miss (Đối với tài khoản VIP).
        KẾT QUẢ: Kích hoạt Celery task, đặt cờ 'processing' vào cache và trả về 202 Accepted.
        """
        self.client.force_authenticate(user=self.plus_user)
        mock_task = MagicMock()
        mock_task.id = "mock-task-12345"
        mock_apply_async.return_value = mock_task

        url = reverse('zh_word_search') + "?q=TừMớiLạ"
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(response.data['task_id'], "mock-task-12345")
        mock_apply_async.assert_called_once_with(args=["TừMớiLạ"], kwargs={'user_id': str(self.plus_user.id), 'direction': 'vi_zh'})

        # Xác minh cờ 'processing' được lưu trong cache
        import hashlib
        hashed = hashlib.md5("TừMớiLạ".encode('utf-8')).hexdigest()
        cached_data = cache.get(f"ai_trans:vi_zh:{hashed}")
        self.assertIsNotNone(cached_data)
        self.assertEqual(cached_data['status'], 'processing')
        self.assertEqual(cached_data['task_id'], "mock-task-12345")

    @patch('apps.ai_gateway.AIFallbackGateway.call_gcp_translation_v3')
    def test_db_miss_guest_uses_google_translate_synchronously(self, mock_gcp_translate):
        """
        KỊCH BẢN: Guest / Free tìm kiếm bị DB Miss.
        KẾT QUẢ: Gọi Google Translate v3 đồng bộ và trả về kết quả 200 OK ngay lập tức.
        """
        mock_gcp_translate.return_value = "你好"

        # Pure Chinese query
        url = reverse('zh_word_search') + "?q=你好"
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['translatedText'], "你好")
        self.assertEqual(response.data['source'], "google_translate")
        mock_gcp_translate.assert_any_call("你好", "zh_vi")

        # Non-pure Chinese query
        url2 = reverse('zh_word_search') + "?q=xin chao"
        response2 = self.client.get(url2)
        self.assertEqual(response2.status_code, status.HTTP_200_OK)
        mock_gcp_translate.assert_any_call("xin chao", "vi_zh")

    @patch('apps.dictionary_zh.tasks.translate_pure_text_task.apply_async')
    def test_task_lock_prevents_cache_stampede(self, mock_apply_async):
        """
        KỊCH BẢN: Tác vụ dịch thuật đang được xử lý (trạng thái 'processing'). Người dùng gọi lại truy vấn đó.
        KẾT QUẢ: Trả về chính task_id cũ với mã 202, không tính phạt Rate Limit và không tạo task Celery mới.
        """
        mock_task = MagicMock()
        mock_task.id = "mock-task-12345"
        mock_apply_async.return_value = mock_task

        # Thiết lập sẵn trạng thái 'processing'
        import hashlib
        hashed = hashlib.md5("TừĐangDịch".encode('utf-8')).hexdigest()
        cache.set(f"ai_trans:vi_zh:{hashed}", {"status": "processing", "task_id": "mock-task-12345"}, timeout=300)

        url = reverse('zh_word_search') + "?q=TừĐangDịch"
        
        # Gọi liên tiếp 5 lần
        for _ in range(5):
            response = self.client.get(url)
            self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
            self.assertEqual(response.data['task_id'], "mock-task-12345")

        # Tác vụ Celery tuyệt đối không được gọi thêm lần nào nữa (0 calls vì đã được mock thiết lập sẵn từ đầu)
        mock_apply_async.assert_not_called()

    def test_cache_hit_returns_directly(self):
        """
        KỊCH BẢN: Tác vụ đã hoàn tất thành công và kết quả được lưu trong Redis Cache (trạng thái 'success').
        KẾT QUẢ: Trả về kết quả dịch từ cache ngay lập tức (200 OK), bỏ qua gọi Celery/LLM.
        """
        result_data = {
            'translatedText': 'Kết quả dịch từ AI',
            'source': 'ai_translation',
            'status': 'SUCCESS'
        }
        import hashlib
        hashed = hashlib.md5("TừĐãDịch".encode('utf-8')).hexdigest()
        cache.set(f"ai_trans:vi_zh:{hashed}", {"status": "success", "result": result_data}, timeout=3600)

        url = reverse('zh_word_search') + "?q=TừĐãDịch"
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['translatedText'], 'Kết quả dịch từ AI')
        self.assertEqual(response.data['source'], 'ai_translation')

    @patch('apps.dictionary_zh.tasks.translate_pure_text_task.apply_async')
    def test_conditional_rate_limiting(self, mock_apply_async):
        """
        KỊCH BẢN: Gửi liên tục các yêu cầu DB Miss khác nhau từ cùng một client.
        KẾT QUẢ: Cho phép tối đa 15 yêu cầu/phút. Đến yêu cầu thứ 16 sẽ bị chặn bằng 429 Too Many Requests.
        """
        mock_task = MagicMock()
        mock_task.id = "mock-task-id"
        mock_apply_async.return_value = mock_task

        with patch('apps.ai_gateway.AIFallbackGateway.call_gcp_translation_v3') as mock_gcp:
            mock_gcp.return_value = "你好"
            for i in range(1, 16):
                url = reverse('zh_word_search') + f"?q=TừMớiKhácNhau_{i}"
                response = self.client.get(url)
                self.assertEqual(response.status_code, status.HTTP_200_OK)

            url = reverse('zh_word_search') + "?q=TừMớiKhácNhau_16"
            response = self.client.get(url)
            self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
            self.assertIn("vượt định mức", response.data['detail'])

    def test_search_input_guardrail(self):
        """
        KỊCH BẢN: Người dùng tìm kiếm từ khóa dài hơn 100 ký tự tại API /search/.
        KẾT QUẢ: Lập tức trả về 400 Bad Request mà không cần thực thi DB hay gọi AI.
        """
        long_query = "爱" * 101
        url = reverse('zh_word_search') + f"?q={long_query}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("vượt quá độ dài", response.data['detail'])

    def test_translate_tier_limits(self):
        """
        KỊCH BẢN: Người dùng gửi văn bản dịch có độ dài khác nhau tại API /translate/.
        KẾT QUẢ: Hệ thống kiểm soát chính xác hạn mức ký tự dựa theo phân khúc tài khoản:
                 - Guest: 150 ký tự
                 - Free: 500 ký tự
                 - Plus: 1000 ký tự
                 - Pro: 2000 ký tự
                 - Premium: 3000 ký tự
        """
        url = reverse('zh_translate')

        # 1. Tài khoản khách (Guest/Unauthenticated) - Giới hạn 150
        response = self.client.post(url, {"text": "a" * 151})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("vượt quá hạn mức", response.data['detail'])

        # 2. Tài khoản Miễn phí (Free) - Giới hạn 500
        self.client.force_authenticate(user=self.free_user)
        response = self.client.post(url, {"text": "a" * 501})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        
        with patch('apps.ai_gateway.AIFallbackGateway.call_gcp_translation_v3') as mock_gcp_translate:
            mock_gcp_translate.return_value = "Dịch giả lập"
            response = self.client.post(url, {"text": "a" * 500})
            self.assertEqual(response.status_code, status.HTTP_200_OK)

        # 3. Tài khoản Plus - Giới hạn 1000
        self.client.force_authenticate(user=self.plus_user)
        response = self.client.post(url, {"text": "a" * 1001})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        
        with patch('apps.dictionary_zh.tasks.translate_pure_text_task.apply_async') as mock_apply:
            mock_task = MagicMock()
            mock_task.id = "mock-task-translate"
            mock_apply.return_value = mock_task
            response = self.client.post(url, {"text": "a" * 1000})
            self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)

        # 4. Tài khoản Pro - Giới hạn 2000
        self.client.force_authenticate(user=self.pro_user)
        response = self.client.post(url, {"text": "a" * 2001})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        
        with patch('apps.dictionary_zh.tasks.translate_pure_text_task.apply_async') as mock_apply:
            mock_task = MagicMock()
            mock_task.id = "mock-task-translate"
            mock_apply.return_value = mock_task
            response = self.client.post(url, {"text": "a" * 2000})
            self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)

        # 5. Tài khoản Premium - Giới hạn 3000
        self.client.force_authenticate(user=self.premium_user)
        response = self.client.post(url, {"text": "a" * 3001})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        
        with patch('apps.dictionary_zh.tasks.translate_pure_text_task.apply_async') as mock_apply:
            mock_task = MagicMock()
            mock_task.id = "mock-task-translate"
            mock_apply.return_value = mock_task
            response = self.client.post(url, {"text": "a" * 3000})
            self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)

    def test_search_query_punctuation_cleaning(self):
        """
        KỊCH BẢN: Tìm kiếm từ khóa kèm theo dấu câu (như "爱." hoặc "爱。").
        KẾT QUẢ: Hệ thống làm sạch dấu câu bằng Python trước khi thực hiện truy vấn cơ sở dữ liệu,
                 cho phép tìm ra kết quả khớp chính xác ("爱").
        """
        url = reverse('zh_word_search') + "?q=爱."
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertGreater(len(response.data['results']), 0)
        self.assertEqual(response.data['results'][0]['word'], "爱")

    def test_search_vietnamese_exact_example_match(self):
        """
        KỊCH BẢN: Tìm kiếm bằng câu dịch Tiếng Việt (như "Tôi yêu bạn").
        KẾT QUẢ: Hệ thống khớp chính xác và trả về thông tin câu ví dụ gốc ("我爱你"),
                 đồng thời tìm ra từ "爱" liên quan đến câu ví dụ đó.
        """
        url = reverse('zh_word_search') + "?q=Tôi yêu bạn"
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNotNone(response.data.get('exact_example_match'))
        self.assertEqual(response.data['exact_example_match']['chinese'], "我爱你")
        
        # Kiểm tra xem từ "爱" có được trả về trong danh sách kết quả không
        words = [w['word'] for w in response.data['results']]
        self.assertIn("爱", words)

    def test_translate_existing_dictionary_word_no_ai(self):
        """
        KỊCH BẢN: Dịch một từ tồn tại sẵn trong từ điển ZhWord (VD: "爱").
        KẾT QUẢ: Trả về kết quả dịch chuẩn từ hệ thống ngay lập tức mà không gọi AI hay chạy Celery.
        """
        url = reverse('zh_translate')
        response = self.client.post(url, {"text": "爱"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['translatedText'], "yêu")
        self.assertEqual(response.data['source'], "database")
        self.assertEqual(response.data['status'], "SUCCESS")

    def test_search_short_chinese_query(self):
        """
        KỊCH BẢN: Tìm kiếm từ khóa tiếng Trung ngắn (độ dài <= 2 ký tự, VD: "爱").
        KẾT QUẢ: Không báo lỗi UnboundLocalError và trả về kết quả thành công.
        """
        url = reverse('zh_word_search') + "?q=爱"
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertGreater(len(response.data['results']), 0)


class RadicalSearchViewTestCase(APITestCase):

    def setUp(self):
        cache.clear()
        
        # Tạo dữ liệu test
        self.word1 = ZhWord.objects.create(
            word="想",
            pinyin="xiǎng",
            toneless_pinyin="xiang",
            radical=["心"],
            stroke_number=[13],
            components=[["木", "目", "心"]],
            translation_vi="nghĩ, nhớ"
        )
        self.word2 = ZhWord.objects.create(
            word="思",
            pinyin="sī",
            toneless_pinyin="si",
            radical=["心"],
            stroke_number=[9],
            components=[["田", "心"]],
            translation_vi="tư, suy nghĩ"
        )
        self.word3 = ZhWord.objects.create(
            word="江",
            pinyin="jiāng",
            toneless_pinyin="jiang",
            radical=["氵"],
            stroke_number=[6],
            components=[["氵", "工"]],
            translation_vi="sông"
        )

    def tearDown(self):
        cache.clear()

    def test_radical_search_success(self):
        """
        KỊCH BẢN: Tìm kiếm bộ thủ tồn tại (VD: '心').
        KẾT QUẢ: Trả về danh sách chữ Hán chứa bộ thủ đó, sắp xếp theo popularity_rank/id.
        """
        url = reverse('zh_radical_search') + "?radical=心"
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data['results']), 2)
        words = [w['word'] for w in response.data['results']]
        self.assertIn("想", words)
        self.assertIn("思", words)
        self.assertNotIn("江", words)

    def test_radical_search_empty_param(self):
        """
        KỊCH BẢN: Không truyền query param 'radical'.
        KẾT QUẢ: Trả về danh sách trống.
        """
        url = reverse('zh_radical_search')
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data['results']), 0)

    def test_radical_search_no_match(self):
        """
        KỊCH BẢN: Tìm kiếm bộ thủ không tồn tại trong DB (VD: '木').
        KẾT QUẢ: Trả về danh sách trống.
        """
        url = reverse('zh_radical_search') + "?radical=木"
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data['results']), 0)

    def test_radical_search_cache(self):
        """
        KỊCH BẢN: Tìm kiếm hai lần với cùng một bộ thủ.
        KẾT QUẢ: Lần hai sử dụng dữ liệu từ cache.
        """
        url = reverse('zh_radical_search') + "?radical=心"
        
        # Hit 1
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        
        # Kiểm tra xem dữ liệu đã nằm trong cache chưa
        cached_val = cache.get("zh:radical:心")
        self.assertIsNotNone(cached_val)
        self.assertEqual(len(cached_val), 2)

        # Xóa bản ghi trong DB để chắc chắn lần sau chỉ lấy từ cache
        ZhWord.objects.all().delete()
        
        # Hit 2
        response2 = self.client.get(url)
        self.assertEqual(response2.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response2.data['results']), 2)



