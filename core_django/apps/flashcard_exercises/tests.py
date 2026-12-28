from django.test import TestCase
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient
from unittest.mock import patch
from apps.subscriptions.models import UserSubscription

User = get_user_model()

class CheckWritingViewTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username="testuser",
            email="testuser@example.com",
            password="testpassword"
        )
        self.client.force_authenticate(user=self.user)

        # Seed CoinConfigs for test runs
        from apps.gamification.models import CoinConfig
        CoinConfig.objects.get_or_create(
            tier="Free",
            defaults={
                "writing_base_cost_zh": 1,
                "writing_increment_cost_zh": 1,
            }
        )
        CoinConfig.objects.get_or_create(
            tier="Pro",
            defaults={
                "writing_base_cost_zh": 0,
                "writing_increment_cost_zh": 0,
            }
        )
        CoinConfig.objects.get_or_create(
            tier="Premium",
            defaults={
                "writing_base_cost_zh": 0,
                "writing_increment_cost_zh": 0,
            }
        )

    def test_check_writing_view_blocks_free_user_with_no_coins(self):
        """Verify that CheckWritingView returns 402 Payment Required for Free tier users with no Linh Thạch."""
        url = reverse("check_writing")
        data = {
            "sentence": "我想学习中文。",
            "target_word": "学习",
            "lang": "zh"
        }
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_402_PAYMENT_REQUIRED)
        self.assertIn("Không đủ Linh Thạch", response.data["error"])

    @patch('apps.flashcard_exercises.views.check_writing_task.apply_async')
    def test_check_writing_view_allows_free_user_with_coins(self, mock_task):
        """Verify that CheckWritingView allows Free tier users if they have enough Linh Thạch."""
        from apps.gamification.models import CoinWallet
        wallet, _ = CoinWallet.objects.get_or_create(user=self.user, lang="zh")
        wallet.free_balance = 10
        wallet.save()

        class MockTaskResult:
            id = "mock-task-uuid"
        mock_task.return_value = MockTaskResult()

        url = reverse("check_writing")
        data = {
            "sentence": "我想学习中文。",
            "target_word": "学习",
            "lang": "zh"
        }
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        
        wallet.refresh_from_db()
        self.assertEqual(wallet.free_balance, 9)

    @patch('apps.flashcard_exercises.views.check_writing_task.apply_async')
    def test_check_writing_view_allows_vip_user(self, mock_task):
        """Verify that CheckWritingView allows VIP/Premium tier users and triggers tasks."""
        sub, created = UserSubscription.objects.get_or_create(user=self.user)
        sub.tier = "Pro"
        sub.is_active = True
        sub.save()

        # Refresh user from database to clear cached subscription relation
        self.user.refresh_from_db()

        # Mock celery task return value
        class MockTaskResult:
            id = "mock-task-uuid"
        mock_task.return_value = MockTaskResult()

        url = reverse("check_writing")
        data = {
            "sentence": "我想学习中文。",
            "target_word": "学习",
            "lang": "zh"
        }
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(response.data["status"], "PENDING")
        self.assertTrue(len(response.data["task_id"]) > 0)
        mock_task.assert_called_once()

    @patch('apps.media.services.tts_service.synthesize_tts_bytes', return_value=b'fake-mp3-bytes')
    @patch('apps.media.services.tts_service.resolve_voice', return_value='zh-CN-XiaoxiaoNeural')
    @patch('apps.flashcard_exercises.tasks.default_storage.exists')
    @patch('apps.flashcard_exercises.tasks.default_storage.save')
    @patch('apps.flashcard_exercises.tasks.default_storage.url')
    @patch('apps.core_shared.ai_client.get_genai_client')
    def test_generate_exercises_task_triggers_tts(
        self, mock_get_genai, mock_url, mock_save, mock_exists, mock_resolve_voice, mock_synthesize
    ):
        """Verify that generate_exercises_task triggers Vertex AI and TTS generation for the listening sentence."""
        import json
        from unittest.mock import MagicMock
        from apps.flashcard_exercises.tasks import generate_exercises_task

        # Mock Gemini response
        mock_client = MagicMock()
        mock_get_genai.return_value = mock_client
        
        mock_response = MagicMock()
        mock_response.text = json.dumps({
            "reading": {
                "question": "他想学习中文。",
                "choices": [
                    {"text": "Học", "is_correct": True},
                    {"text": "Ăn", "is_correct": False}
                ],
                "explanation": "Đúng"
            },
            "listening": {
                "sentence": "今天学习中文。",
                "pinyin": "jīntiān xuéxí zhōngwén.",
                "choices": [
                    {"text": "Hôm nay học tiếng Trung", "is_correct": True},
                    {"text": "Ăn", "is_correct": False}
                ]
            }
        })
        mock_client.models.generate_content.return_value = mock_response

        # Mock TTS storage and service calls
        mock_exists.return_value = False
        mock_save.return_value = "flashcard_audio/fake_hash.mp3"
        mock_url.return_value = "/media/flashcard_audio/fake_hash.mp3"

        # Execute task
        result = generate_exercises_task("学习", "zh", user_id=None)

        # Assertions
        self.assertIn("reading", result)
        self.assertIn("listening", result)
        
        # Verify listening exercise has correct audio_url
        self.assertEqual(result["listening"]["audio_url"], "/media/flashcard_audio/fake_hash.mp3")
        
        # Verify database model has it saved too
        from apps.flashcard_exercises.models import FlashcardExercise
        db_listening = FlashcardExercise.objects.get(id=result["listening"]["id"])
        self.assertEqual(db_listening.audio_url, "/media/flashcard_audio/fake_hash.mp3")
        
        # Verify in-process TTS was called for the listening sentence
        mock_resolve_voice.assert_called_once_with(lang="zh")
        mock_synthesize.assert_called_once_with(
            text="今天学习中文。",
            lang="zh",
            voice="zh-CN-XiaoxiaoNeural",
        )

    def test_check_writing_view_rejects_non_zh_lang(self):
        """Verify that CheckWritingView returns 400 Bad Request when lang is not 'zh'."""
        sub, created = UserSubscription.objects.get_or_create(user=self.user)
        sub.tier = "Pro"
        sub.is_active = True
        sub.save()
        self.user.refresh_from_db()

        url = reverse("check_writing")
        data = {
            "sentence": "我想学习中文。",
            "target_word": "学习",
            "lang": "en"
        }
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Chỉ hỗ trợ luyện viết tiếng Trung", response.data["error"])

    def test_check_writing_view_blocks_long_sentence_zh(self):
        """Verify that CheckWritingView returns 400 Bad Request if sentence exceeds 30 characters in Chinese."""
        sub, created = UserSubscription.objects.get_or_create(user=self.user)
        sub.tier = "Pro"
        sub.is_active = True
        sub.save()
        self.user.refresh_from_db()

        url = reverse("check_writing")
        # 31 characters
        data = {
            "sentence": "字" * 31,
            "target_word": "字",
            "lang": "zh"
        }
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("không được vượt quá 30 chữ", response.data["error"])

    @patch('apps.flashcard_exercises.views.check_general_writing_task.apply_async')
    def test_check_general_writing_view(self, mock_task):
        """Verify that CheckGeneralWritingView validates wallet and triggers tasks asynchronously."""
        # 1. Blocks Free users with 0 coins with 402
        url = reverse("check_general_writing")
        data = {
            "sentence": "我想学习中文。",
            "lang": "zh"
        }
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_402_PAYMENT_REQUIRED)

        # 2. Allows VIP users and triggers celery task
        sub, created = UserSubscription.objects.get_or_create(user=self.user)
        sub.tier = "Premium"
        sub.is_active = True
        sub.save()
        self.user.refresh_from_db()

        # Mock celery task return value
        class MockTaskResult:
            id = "mock-general-task-uuid"
        mock_task.return_value = MockTaskResult()

        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(response.data["status"], "PENDING")
        self.assertTrue(len(response.data["task_id"]) > 0)
        mock_task.assert_called_once()

    def test_check_writing_view_blocks_invalid_language_zh(self):
        """Verify that CheckWritingView returns 400 Bad Request if sentence lacks Chinese characters or contains Latin words when lang is zh."""
        sub, created = UserSubscription.objects.get_or_create(user=self.user)
        sub.tier = "Pro"
        sub.is_active = True
        sub.save()
        self.user.refresh_from_db()

        url = reverse("check_writing")
        
        # 1. No Chinese characters
        data = {
            "sentence": "English sentence",
            "target_word": "学习",
            "lang": "zh"
        }
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("viết câu bằng tiếng Trung", response.data["error"])

        # 2. Contains Latin letters
        data = {
            "sentence": "我想学习 English",
            "target_word": "学习",
            "lang": "zh"
        }
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("không được chứa các từ không phải tiếng Trung", response.data["error"])

    def test_check_general_writing_view_blocks_invalid_language_zh(self):
        """Verify that CheckGeneralWritingView returns 400 Bad Request if sentence lacks Chinese characters or contains Latin when lang is zh."""
        sub, created = UserSubscription.objects.get_or_create(user=self.user)
        sub.tier = "Pro"
        sub.is_active = True
        sub.save()
        self.user.refresh_from_db()

        url = reverse("check_general_writing")
        
        # 1. No Chinese characters
        data = {
            "sentence": "English text here.",
            "lang": "zh"
        }
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("viết đoạn văn bằng tiếng Trung", response.data["error"])

        # 2. Contains Latin letters
        data = {
            "sentence": "中文 essay english",
            "lang": "zh"
        }
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("không được chứa các từ không phải tiếng Trung", response.data["error"])


class WritingDecisionEvaluationTests(TestCase):
    def test_all_criteria_pass_returns_fast_path_score(self):
        from apps.flashcard_exercises.decision_client import score_decision_answers

        result = score_decision_answers({
            "correct_word_usage": {"noul": 0.96},
            "no_typo": {"noul": 0.92},
            "valid_grammar": {"noul": 0.90},
            "is_meaningful": {"noul": 0.85},
        })

        self.assertTrue(result.is_correct)
        self.assertFalse(result.result_data["needs_explanation"])
        self.assertEqual(result.weak_criteria, [])
        self.assertEqual(result.score, round(30 * 0.96 + 30 * 0.92 + 20 * 0.90 + 20 * 0.85))
        self.assertEqual(result.result_data["suggestion"], "")
        self.assertTrue(result.result_data["feedback"])

    def test_weak_criteria_returns_score_and_requests_on_demand_explanation(self):
        from apps.flashcard_exercises.decision_client import score_decision_answers

        result = score_decision_answers({
            "correct_word_usage": {"noul": 0.95},
            "no_typo": {"noul": 0.15},
            "valid_grammar": {"noul": 0.05},
            "is_meaningful": {"noul": 0.80},
        })

        self.assertFalse(result.is_correct)
        self.assertTrue(result.result_data["needs_explanation"])
        self.assertFalse(result.result_data["explanation_loaded"])
        self.assertEqual(result.weak_criteria, ["no_typo", "valid_grammar"])
        self.assertTrue(result.result_data["feedback"])

    def test_missing_target_word_caps_score(self):
        from apps.flashcard_exercises.decision_client import (
            MAX_SCORE_MISSING_TARGET,
            score_decision_answers,
        )

        result = score_decision_answers({
            "correct_word_usage": {"noul": 0.10},
            "no_typo": {"noul": 0.99},
            "valid_grammar": {"noul": 0.99},
            "is_meaningful": {"noul": 0.99},
        })

        self.assertFalse(result.is_correct)
        self.assertTrue(result.result_data["needs_explanation"])
        self.assertLessEqual(result.score, MAX_SCORE_MISSING_TARGET)

    @patch("apps.flashcard_exercises.decision_client.time.sleep")
    @patch("apps.flashcard_exercises.decision_client.evaluate_writing_with_decision_api")
    def test_evaluate_writing_retries_before_raising(self, mock_api, mock_sleep):
        import os
        from apps.flashcard_exercises.decision_client import (
            DecisionAPIError,
            MAX_DECISION_ATTEMPTS,
            evaluate_writing_with_retries,
        )

        mock_api.side_effect = DecisionAPIError("HTTP 429")
        with patch.dict(os.environ, {"GEMINI_DECISION_LOCATION": "eu,us,global", "GOOGLE_CLOUD_PROJECT": "proj"}):
            with self.assertRaises(DecisionAPIError):
                evaluate_writing_with_retries("我明天去学校。", "去", max_attempts=MAX_DECISION_ATTEMPTS)

        called_locations = [call.kwargs["location"] for call in mock_api.call_args_list]
        self.assertEqual(called_locations, ["eu", "us", "global"])
        self.assertEqual(mock_sleep.call_count, 0)

    @patch("apps.flashcard_exercises.decision_client.time.sleep")
    @patch("apps.flashcard_exercises.decision_client.evaluate_writing_with_decision_api")
    def test_evaluate_writing_sleeps_when_single_location_retries(self, mock_api, mock_sleep):
        import os
        from apps.flashcard_exercises.decision_client import (
            DecisionAPIError,
            MAX_DECISION_ATTEMPTS,
            evaluate_writing_with_retries,
        )

        mock_api.side_effect = DecisionAPIError("HTTP 429")
        with patch.dict(os.environ, {"GEMINI_DECISION_LOCATION": "global", "GOOGLE_CLOUD_PROJECT": "proj"}):
            with self.assertRaises(DecisionAPIError):
                evaluate_writing_with_retries("我明天去学校。", "去", max_attempts=MAX_DECISION_ATTEMPTS)

        called_locations = [call.kwargs["location"] for call in mock_api.call_args_list]
        self.assertEqual(called_locations, ["global", "global", "global"])
        self.assertEqual(mock_sleep.call_count, 2)

    @patch("apps.core_shared.ai_client.get_genai_client")
    @patch("apps.flashcard_exercises.decision_client.evaluate_writing_with_retries")
    def test_check_writing_task_keeps_bad_decision_score_without_genai(self, mock_decision, mock_get_genai):
        from apps.flashcard_exercises.decision_client import score_decision_answers
        from apps.flashcard_exercises.tasks import check_writing_task

        mock_decision.return_value = score_decision_answers({
            "correct_word_usage": {"noul": 0.85},
            "no_typo": {"noul": 0.15},
            "valid_grammar": {"noul": 0.05},
            "is_meaningful": {"noul": 0.25},
        })

        result = check_writing_task("我明天在去学校看书。", "去", "zh", user_id=None)

        self.assertFalse(result["is_correct"])
        self.assertTrue(result["needs_explanation"])
        self.assertEqual(result["score"], round(30 * 0.85 + 30 * 0.15 + 20 * 0.05 + 20 * 0.25))
        mock_get_genai.assert_not_called()

    @patch("apps.core_shared.ai_client.get_gemini_model_name", return_value="gemini-2.5-flash")
    @patch("apps.core_shared.ai_client.get_genai_client")
    @patch("apps.flashcard_exercises.decision_client.evaluate_writing_with_retries")
    def test_check_writing_task_falls_back_after_three_failures(
        self, mock_decision, mock_get_genai, mock_model_name
    ):
        import json
        from unittest.mock import MagicMock
        from apps.flashcard_exercises.decision_client import DecisionAPIError, FALLBACK_SOURCE
        from apps.flashcard_exercises.tasks import check_writing_task

        mock_decision.side_effect = DecisionAPIError("HTTP 429")
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = MagicMock(
            text=json.dumps({
                "score": 80,
                "is_correct": True,
                "feedback": "Ổn.",
                "suggestion": "",
            })
        )
        mock_get_genai.return_value = mock_client

        result = check_writing_task("我很喜欢吃牛肉面。", "牛肉面", "zh", user_id=None)

        self.assertEqual(result["score"], 80)
        self.assertEqual(result["evaluation_source"], FALLBACK_SOURCE)
        self.assertTrue(result["explanation_loaded"])
        self.assertFalse(result["needs_explanation"])
        mock_client.models.generate_content.assert_called_once()

    @patch("apps.flashcard_exercises.services.generate_writing_explanation")
    def test_explain_writing_view_returns_explanation_without_task_id(self, mock_explain):
        user = User.objects.create_user(
            username="explain_user",
            email="explain@example.com",
            password="testpassword",
        )
        client = APIClient()
        client.force_authenticate(user=user)
        mock_explain.return_value = {
            "feedback": "Dùng nhầm 在 thay vì 再.",
            "suggestion": "我明天再去学校看书。",
        }
        url = reverse("explain_writing")
        response = client.post(
            url,
            {"sentence": "我明天在去学校看书。", "target_word": "去", "lang": "zh"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["explanation_loaded"])
        self.assertFalse(response.data["needs_explanation"])
        self.assertEqual(response.data["suggestion"], "我明天再去学校看书。")
