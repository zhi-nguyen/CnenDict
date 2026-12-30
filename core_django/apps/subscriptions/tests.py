import json
from unittest.mock import patch, MagicMock
from django.test import TestCase, RequestFactory
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from apps.subscriptions.models import UserSubscription, VolumeLimitConfig, PaymentOrder
from apps.subscriptions.middleware import VolumeLimitMiddleware, refund_volume_limit
from apps.assessments.models import AssessmentTask
from apps.assessments.tasks import process_audio_task
from celery.exceptions import MaxRetriesExceededError
from core_project.ws_utils import get_redis_client

User = get_user_model()

class VolumeLimitTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.middleware = VolumeLimitMiddleware(get_response=lambda r: None)
        self.redis_client = get_redis_client()
        
        # Clean any existing config or usage keys in Redis for testing
        self.redis_client.delete("config:volume:FREE")
        self.redis_client.delete("config:volume:PREMIUM")

        # Create test user
        self.user = User.objects.create_user(
            username="testuser",
            email="testuser@example.com",
            password="testpassword"
        )

    def tearDown(self):
        # Clean up config keys
        self.redis_client.delete("config:volume:FREE")
        self.redis_client.delete("config:volume:PREMIUM")
        # Clean up usage keys
        self.redis_client.delete(f"vol:user:{self.user.id}:min")
        self.redis_client.delete(f"vol:user:{self.user.id}:hr")
        self.redis_client.delete(f"vol:user:{self.user.id}:day")

    def test_volume_limit_config_sync_to_redis(self):
        """Test that saving VolumeLimitConfig syncs correct byte limits to Redis."""
        config = VolumeLimitConfig.objects.create(
            tier="Premium",
            mb_per_minute=1,
            mb_per_hour=10,
            mb_per_day=50
        )
        
        limits = self.redis_client.hgetall("config:volume:PREMIUM")
        # Decode and verify
        limits_decoded = {k.decode('utf-8'): int(v) for k, v in limits.items()}
        
        self.assertEqual(limits_decoded["min"], 1 * 1024 * 1024)
        self.assertEqual(limits_decoded["hr"], 10 * 1024 * 1024)
        self.assertEqual(limits_decoded["day"], 50 * 1024 * 1024)

    def test_middleware_missing_content_length(self):
        """Test that requests to submit API without Content-Length fail with 411."""
        request = self.factory.post('/api/v1/assessments/submit/')
        request.user = self.user
        
        # Explicitly remove CONTENT_LENGTH if Django RequestFactory populated it
        if 'CONTENT_LENGTH' in request.META:
            del request.META['CONTENT_LENGTH']
            
        response = self.middleware.process_request(request)
        self.assertIsNotNone(response)
        self.assertEqual(response.status_code, 411)
        
        data = json.loads(response.content)
        self.assertIn("Length Required", data["error"])

    def test_middleware_invalid_content_length(self):
        """Test that requests to submit API with non-integer Content-Length fail with 400."""
        request = self.factory.post('/api/v1/assessments/submit/')
        request.user = self.user
        request.META['CONTENT_LENGTH'] = "invalid-length"
            
        response = self.middleware.process_request(request)
        self.assertIsNotNone(response)
        self.assertEqual(response.status_code, 400)
        
        data = json.loads(response.content)
        self.assertIn("Invalid Content-Length", data["error"])

    def test_middleware_rate_limiting_exceeded(self):
        """Test that exceeding the rate limit via large file size yields 429."""
        # Create Free tier limit of 1 MB per min, 2 MB per hr, 5 MB per day
        VolumeLimitConfig.objects.create(
            tier="Free",
            mb_per_minute=1,
            mb_per_hour=2,
            mb_per_day=5
        )

        # Set user subscription to Free (should be default)
        sub, _ = UserSubscription.objects.get_or_create(user=self.user)
        sub.tier = "Free"
        sub.save()

        # 1. First send a request with a valid content size (e.g., 500 KB)
        request1 = self.factory.post('/api/v1/assessments/submit/')
        request1.user = self.user
        request1.META['CONTENT_LENGTH'] = str(500 * 1024)
        
        response1 = self.middleware.process_request(request1)
        # Should pass middleware and return None (letting Django continue)
        self.assertIsNone(response1)

        # 2. Now send another request exceeding the remaining limit (e.g., another 600 KB, total 1.1 MB which is > 1 MB/min)
        request2 = self.factory.post('/api/v1/assessments/submit/')
        request2.user = self.user
        request2.META['CONTENT_LENGTH'] = str(600 * 1024)
        
        response2 = self.middleware.process_request(request2)
        self.assertIsNotNone(response2)
        self.assertEqual(response2.status_code, 429)
        
        data = json.loads(response2.content)
        self.assertEqual(data["error"], "Too Many Requests")
        self.assertIn("vượt quá giới hạn dung lượng", data["message"])
        self.assertEqual(data["limit_type"], "minute")
        self.assertTrue(int(response2["Retry-After"]) > 0)

    def test_subscription_usage_view(self):
        """Test the usage retrieval endpoint returns correct usage stats."""
        # Setup limits
        VolumeLimitConfig.objects.create(
            tier="Free",
            mb_per_minute=2,
            mb_per_hour=20,
            mb_per_day=100
        )

        sub = self.user.subscription
        sub.tier = "Free"
        sub.save()

        user_id = f"user:{self.user.id}"
        # Seed some usage in Redis
        self.redis_client.set(f"vol:{user_id}:min", 1024 * 1024) # 1MB
        self.redis_client.set(f"vol:{user_id}:hr", 5 * 1024 * 1024) # 5MB
        self.redis_client.set(f"vol:{user_id}:day", 15 * 1024 * 1024) # 15MB

        # Create REST client for viewing usage API
        from rest_framework.test import APIClient
        client = APIClient()
        client.force_authenticate(user=self.user)
        
        url = reverse("subscription-usage")
        response = client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        
        data = response.json()
        self.assertEqual(data["tier"], "FREE")
        self.assertEqual(data["limit_min"], 2 * 1024 * 1024)
        self.assertEqual(data["used_min"], 1 * 1024 * 1024)
        self.assertEqual(data["used_hr"], 5 * 1024 * 1024)
        self.assertEqual(data["used_day"], 15 * 1024 * 1024)


class VolumeLimitRefundTests(TestCase):
    def setUp(self):
        self.redis_client = get_redis_client()
        self.user = User.objects.create_user(
            username="refunduser",
            email="refunduser@example.com",
            password="testpassword"
        )
        self.user_id = f"user:{self.user.id}"
        # Clean up Redis keys before each test
        self.redis_client.delete(f"vol:{self.user_id}:min")
        self.redis_client.delete(f"vol:{self.user_id}:hr")
        self.redis_client.delete(f"vol:{self.user_id}:day")

    def tearDown(self):
        self.redis_client.delete(f"vol:{self.user_id}:min")
        self.redis_client.delete(f"vol:{self.user_id}:hr")
        self.redis_client.delete(f"vol:{self.user_id}:day")

    def test_refund_volume_limit_success(self):
        """Test that refund_volume_limit correctly decrements Redis keys and keeps TTL."""
        # Seed keys with TTL
        self.redis_client.setex(f"vol:{self.user_id}:min", 60, 1000)
        self.redis_client.setex(f"vol:{self.user_id}:hr", 3600, 5000)
        # Day key exists without TTL (for boundary test)
        self.redis_client.set(f"vol:{self.user_id}:day", 10000)
        # One key does NOT exist
        # f"vol:{self.user_id}:not_exist" -> We won't pass it, but we test that if we delete f"vol:{self.user_id}:min"
        # it is not recreated. Let's delete the min key to test this.
        self.redis_client.delete(f"vol:{self.user_id}:min")

        # Perform refund
        refund_volume_limit(self.user_id, 2000)

        # Check values
        # min key: should still not exist (must not be recreated)
        self.assertIsNone(self.redis_client.get(f"vol:{self.user_id}:min"))

        # hr key: 5000 - 2000 = 3000. TTL should be > 0 and <= 3600
        hr_val = self.redis_client.get(f"vol:{self.user_id}:hr")
        self.assertEqual(int(hr_val), 3000)
        self.assertTrue(0 < self.redis_client.ttl(f"vol:{self.user_id}:hr") <= 3600)

        # day key: 10000 - 2000 = 8000
        day_val = self.redis_client.get(f"vol:{self.user_id}:day")
        self.assertEqual(int(day_val), 8000)

    def test_refund_volume_limit_clamp_to_zero(self):
        """Test that refund does not result in negative values."""
        self.redis_client.setex(f"vol:{self.user_id}:min", 60, 1000)
        refund_volume_limit(self.user_id, 1500)
        min_val = self.redis_client.get(f"vol:{self.user_id}:min")
        self.assertEqual(int(min_val), 0)

    @patch('apps.assessments.tasks.subprocess.run')
    @patch('apps.assessments.tasks.requests.post')
    @patch('apps.assessments.tasks.convert_audio_to_16k')
    @patch('apps.assessments.tasks.os.path.exists')
    @patch('apps.assessments.tasks.os.path.getsize')
    @patch('apps.assessments.tasks.open', create=True)
    def test_celery_task_refunds_on_timeout(self, mock_open, mock_getsize, mock_exists, mock_convert, mock_post, mock_run):
        """Verify process_audio_task refunds on connection timeout system error."""
        # Setup mocks
        mock_process = MagicMock()
        mock_process.returncode = 0
        mock_process.stdout = "10.0\n"
        mock_run.return_value = mock_process

        mock_exists.return_value = True
        mock_getsize.return_value = 500
        mock_convert.return_value = "/path/to/audio_16k.wav"
        
        # requests.post raises Timeout
        import requests
        mock_post.side_effect = requests.exceptions.Timeout("Timeout occurred")

        # Create assessment task
        from django.core.files.base import ContentFile
        task = AssessmentTask.objects.create(
            user=self.user,
            audio_file=ContentFile(b"dummy audio content", name="test.wav"),
            status='PENDING'
        )

        # Seed rate limit usage in Redis
        self.redis_client.setex(f"vol:{self.user_id}:min", 60, 1000)
        self.redis_client.setex(f"vol:{self.user_id}:hr", 3600, 1000)
        self.redis_client.setex(f"vol:{self.user_id}:day", 86400, 1000)

        # Run task synchronously by patching the retry method on the task instance
        with patch('apps.assessments.tasks.process_audio_task.retry') as mock_retry:
            mock_retry.side_effect = MaxRetriesExceededError("Max retries exceeded")
            
            result = process_audio_task(
                str(task.id),
                task.audio_file.path,
                rate_limit_user_id=self.user_id
            )
            self.assertEqual(result.get("reason"), "system_max_retries_exhausted")

        # Verify refund occurred: 1000 - 500 = 500
        min_val = self.redis_client.get(f"vol:{self.user_id}:min")
        self.assertEqual(int(min_val), 500)

    @patch('apps.assessments.tasks.subprocess.run')
    @patch('apps.assessments.tasks.requests.post')
    @patch('apps.assessments.tasks.convert_audio_to_16k')
    @patch('apps.assessments.tasks.os.path.exists')
    @patch('apps.assessments.tasks.os.path.getsize')
    @patch('apps.assessments.tasks.open', create=True)
    def test_celery_task_no_refund_on_client_error(self, mock_open, mock_getsize, mock_exists, mock_convert, mock_post, mock_run):
        """Verify process_audio_task does NOT refund on HTTP 400 client error."""
        # Setup mocks
        mock_process = MagicMock()
        mock_process.returncode = 0
        mock_process.stdout = "10.0\n"
        mock_run.return_value = mock_process

        mock_exists.return_value = True
        mock_getsize.return_value = 500
        mock_convert.return_value = "/path/to/audio_16k.wav"
        
        # requests.post returns 400
        mock_response = MagicMock()
        mock_response.status_code = 400
        mock_response.json.return_value = {"detail": "No speech detected"}
        mock_post.return_value = mock_response

        # Create assessment task
        from django.core.files.base import ContentFile
        task = AssessmentTask.objects.create(
            user=self.user,
            audio_file=ContentFile(b"dummy audio content", name="test.wav"),
            status='PENDING'
        )

        # Seed rate limit usage in Redis
        self.redis_client.setex(f"vol:{self.user_id}:min", 60, 1000)

        # Run task synchronously
        result = process_audio_task(
            str(task.id),
            task.audio_file.path,
            rate_limit_user_id=self.user_id
        )
        self.assertEqual(result.get("reason"), "client_error")

        # Verify no refund occurred: remains 1000
        min_val = self.redis_client.get(f"vol:{self.user_id}:min")
        self.assertEqual(int(min_val), 1000)


from decimal import Decimal
from apps.subscriptions.models import SubscriptionPlan

class PricingAndGuestTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="pricinguser",
            email="pricinguser@example.com",
            password="testpassword"
        )
        # Clean up database configurations
        SubscriptionPlan.objects.all().delete()
        VolumeLimitConfig.objects.all().delete()

    def test_subscription_plan_total_price(self):
        """Verify total_price Decimal precision calculations on SubscriptionPlan."""
        plan = SubscriptionPlan.objects.create(
            tier="Pro",
            price=Decimal("99.90"),
            vat=Decimal("10.00")
        )
        # 99.90 * 1.10 = 109.89
        self.assertEqual(plan.total_price, Decimal("109.89"))
        self.assertIsInstance(plan.total_price, Decimal)

    def test_user_subscription_auto_populate_from_plan(self):
        """Verify that UserSubscription inherits price and vat from SubscriptionPlan when saved."""
        plan = SubscriptionPlan.objects.create(
            tier="Plus",
            price=Decimal("49.95"),
            vat=Decimal("8.00")
        )
        
        # Update the existing subscription automatically created by post_save signal
        sub = self.user.subscription
        sub.tier = "Plus"
        sub.save()
        
        # Assert they are auto-populated from the plan
        self.assertEqual(sub.price, Decimal("49.95"))
        self.assertEqual(sub.vat, Decimal("8.00"))
        # 49.95 * 1.08 = 53.946 -> quantized to 53.95
        self.assertEqual(sub.total_price, Decimal("53.95"))

    def test_user_subscription_keeps_custom_pricing_history(self):
        """Verify UserSubscription keeps custom pricing and is not overwritten by SubscriptionPlan."""
        plan = SubscriptionPlan.objects.create(
            tier="Plus",
            price=Decimal("49.95"),
            vat=Decimal("8.00")
        )
        
        # Update the existing subscription automatically created by post_save signal
        sub = self.user.subscription
        sub.tier = "Plus"
        sub.price = Decimal("30.00")
        sub.vat = Decimal("10.00")
        sub.save()
        
        # Assert custom values were preserved and not overwritten by the plan
        self.assertEqual(sub.price, Decimal("30.00"))
        self.assertEqual(sub.vat, Decimal("10.00"))
        self.assertEqual(sub.total_price, Decimal("33.00"))

    def test_volume_limit_config_guest_support(self):
        """Verify VolumeLimitConfig supports Guest tier."""
        config = VolumeLimitConfig.objects.create(
            tier="Guest",
            mb_per_minute=5,
            mb_per_hour=50,
            mb_per_day=250
        )
        self.assertEqual(config.tier, "Guest")
        self.assertEqual(config.mb_per_minute, 5)

    @patch('apps.subscriptions.tasks.send_welcome_pro_gift_notification.apply_async')
    def test_new_user_gets_pro_trial(self, mock_task_apply_async):
        """Test that registering a new user grants 3 days of Pro package and triggers notification task."""
        from apps.users.serializers import UserRegistrationSerializer
        
        serializer = UserRegistrationSerializer(data={
            "username": "newregistereduser",
            "email": "newregistered@example.com",
            "password": "testpassword123",
            "first_name": "Test",
            "last_name": "User"
        })
        self.assertTrue(serializer.is_valid())
        
        with self.captureOnCommitCallbacks(execute=True):
            test_user = serializer.save()
        
        # Verify the subscription is set to Pro for 3 days
        test_user.refresh_from_db()
        sub = test_user.subscription
        self.assertEqual(sub.tier, "Pro")
        self.assertTrue(sub.is_active)
        self.assertIsNotNone(sub.end_date)
        
        from django.utils import timezone
        now = timezone.now()
        diff = sub.end_date - now
        self.assertTrue(2.9 <= diff.days + diff.seconds / 86400.0 <= 3.1)
        
        mock_task_apply_async.assert_called_once_with(args=[str(test_user.id)], countdown=10)

    @patch('core_project.ws_utils.get_redis_client')
    def test_send_welcome_pro_gift_notification_task(self, mock_get_redis):
        """Test that send_welcome_pro_gift_notification task creates a Notification in DB and publishes to WS."""
        mock_redis = MagicMock()
        mock_get_redis.return_value = mock_redis
        
        test_user = User.objects.create_user(
            username="giftnotificationuser",
            email="giftnotificationuser@example.com",
            password="testpassword"
        )
        
        from apps.subscriptions.tasks import send_welcome_pro_gift_notification
        send_welcome_pro_gift_notification(str(test_user.id))
        
        from apps.notifications.models import Notification
        notification = Notification.objects.filter(user=test_user).first()
        self.assertIsNotNone(notification)
        self.assertEqual(notification.notification_type, "subscription_change")
        self.assertIn("3 ngày trải nghiệm miễn phí", notification.title)
        
        self.assertTrue(mock_redis.publish.called)


class RefundLogicTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="refundtestuser",
            email="refundtestuser@example.com",
            password="testpassword"
        )
        self.user_id = f"user:{self.user.id}"
        self.redis_client = get_redis_client()
        self.redis_client.delete(f"vol:{self.user_id}:min")
        self.redis_client.delete(f"vol:{self.user_id}:hr")
        self.redis_client.delete(f"vol:{self.user_id}:day")

    def test_execute_task_refund_atomic_and_single_execution(self):
        """Verify execute_task_refund acquires atomic lock and runs exactly once."""
        from apps.assessments.tasks import execute_task_refund
        from django.core.files.base import ContentFile

        task = AssessmentTask.objects.create(
            user=self.user,
            audio_file=ContentFile(b"dummy audio content", name="test_refund.wav"),
            status='PENDING',
            refund_status='NOT_REFUNDED'
        )
        
        # Seed rate limit usage in Redis
        self.redis_client.setex(f"vol:{self.user_id}:min", 60, 1000)

        # 1. Run first execution - should succeed and execute refund
        success1 = execute_task_refund(str(task.id), self.user_id)
        self.assertTrue(success1)
        
        task.refresh_from_db()
        self.assertEqual(task.refund_status, 'SUCCESS')
        # Usage should be reduced by task file size (19 bytes in ContentFile dummy)
        # 1000 - 19 = 981
        min_val = self.redis_client.get(f"vol:{self.user_id}:min")
        self.assertEqual(int(min_val), 981)

        # 2. Run second execution - should fail lock and NOT execute refund again
        success2 = execute_task_refund(str(task.id), self.user_id)
        self.assertFalse(success2)
        
        # Redis key remains same, not subtracted again
        min_val_after = self.redis_client.get(f"vol:{self.user_id}:min")
        self.assertEqual(int(min_val_after), 981)

    @patch('apps.assessments.tasks.execute_task_refund')
    def test_process_refund_task_marks_timeout(self, mock_execute_refund):
        """Verify process_refund_task updates DB to failed timeout and calls helper."""
        from apps.assessments.tasks import process_refund_task
        from django.core.files.base import ContentFile

        task = AssessmentTask.objects.create(
            user=self.user,
            audio_file=ContentFile(b"dummy audio content", name="test_refund.wav"),
            status='PENDING'
        )

        mock_execute_refund.return_value = True

        res = process_refund_task(str(task.id), self.user_id)
        self.assertTrue(res)

        task.refresh_from_db()
        self.assertEqual(task.status, 'FAILED')
        self.assertEqual(task.error_message, 'Timeout')
        mock_execute_refund.assert_called_once_with(str(task.id), self.user_id)

    @patch('apps.assessments.views.process_refund_task.delay')
    def test_refund_view_early_rejection_and_async_trigger(self, mock_refund_delay):
        """Verify RefundAssessmentView checks status and calls Celery task."""
        from django.core.files.base import ContentFile
        from rest_framework.test import APIClient

        task = AssessmentTask.objects.create(
            user=self.user,
            audio_file=ContentFile(b"dummy audio content", name="test_refund.wav"),
            status='PENDING',
            refund_status='NOT_REFUNDED'
        )

        client = APIClient()
        client.force_authenticate(user=self.user)

        # 1. First request - should be accepted and trigger async task
        response1 = client.post('/api/v1/assessments/refund/', {'task_id': str(task.id)})
        self.assertEqual(response1.status_code, 202)
        mock_refund_delay.assert_called_once_with(str(task.id), self.user_id)

        # Mock that refund is now PENDING
        task.refund_status = 'PENDING'
        task.save()

        # 2. Second request - should reject early since it is already pending/success
        response2 = client.post('/api/v1/assessments/refund/', {'task_id': str(task.id)})
        self.assertEqual(response2.status_code, 200)
        self.assertEqual(response2.data['status'], 'already_failed')
        # delay should not be called again
        self.assertEqual(mock_refund_delay.call_count, 1)


from decimal import Decimal
from apps.subscriptions.services import MockPaymentService, SubscriptionManager
from apps.subscriptions.tasks import process_expired_subscriptions

class SubscriptionManagerAndTaskTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="mgruser",
            email="mgruser@example.com",
            password="testpassword"
        )
        self.sub, _ = UserSubscription.objects.get_or_create(user=self.user)
        self.sub.tier = "Free"
        self.sub.save()
        
        # Clean & seed database plans
        SubscriptionPlan.objects.all().delete()
        self.plan_plus = SubscriptionPlan.objects.create(
            tier="Plus", price=Decimal("49000.00"), vat=Decimal("10.00"), description="Plus"
        )
        self.plan_pro = SubscriptionPlan.objects.create(
            tier="Pro", price=Decimal("99000.00"), vat=Decimal("10.00"), description="Pro"
        )
        self.plan_prem = SubscriptionPlan.objects.create(
            tier="Premium", price=Decimal("499000.00"), vat=Decimal("10.00"), description="Premium"
        )
        
        self.manager = SubscriptionManager(MockPaymentService())

    def test_upgrade_to_premium_sets_lifetime(self):
        """Nâng cấp lên gói Premium phải thiết lập end_date = None (Lifetime)."""
        result = self.manager.upgrade_tier(self.user, "Premium")
        self.assertEqual(result['status'], 'upgraded')
        self.assertEqual(result['new_tier'], 'Premium')
        self.assertIsNone(result['end_date'])
        
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.tier, "Premium")
        self.assertIsNone(self.sub.end_date)

    def test_upgrade_to_plus_sets_30_days(self):
        """Nâng cấp lên gói bình thường (Plus) phải gia hạn 30 ngày."""
        result = self.manager.upgrade_tier(self.user, "Plus")
        self.assertEqual(result['status'], 'upgraded')
        self.assertEqual(result['new_tier'], 'Plus')
        self.assertIsNotNone(result['end_date'])
        
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.tier, "Plus")
        self.assertIsNotNone(self.sub.end_date)
        
    def test_expired_subscription_always_downgrades_to_free(self):
        """Celery task quét hết hạn phải luôn hạ cấp gói hết hạn về Free."""
        self.manager.upgrade_tier(self.user, "Pro")
        
        # Đưa end_date về quá khứ để giả lập hết hạn
        from django.utils import timezone
        self.sub.refresh_from_db()
        self.sub.end_date = timezone.now() - timezone.timedelta(minutes=5)
        self.sub.save()
        
        # Trigger Celery task
        msg = process_expired_subscriptions()
        self.assertIn("Processed 1 expired subscriptions", msg)
        
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.tier, "Free")
        self.assertFalse(self.sub.is_active)
        self.assertIsNone(self.sub.end_date)


class SePayIntegrationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="paymentuser",
            email="paymentuser@example.com",
            password="testpassword"
        )
        self.sub, _ = UserSubscription.objects.get_or_create(user=self.user)
        self.sub.tier = "Free"
        self.sub.save()

        # Seed plans
        SubscriptionPlan.objects.all().delete()
        self.plan_plus = SubscriptionPlan.objects.create(
            tier="Plus", price=Decimal("49000.00"), vat=Decimal("10.00"), description="Plus"
        )
        self.plan_pro = SubscriptionPlan.objects.create(
            tier="Pro", price=Decimal("99000.00"), vat=Decimal("10.00"), description="Pro"
        )

        # Setup config settings for testing
        self.webhook_secret = "whsec_test_secret_key"
        self.bank_code = "MBBank"
        self.account_number = "0000000000"
        self.account_name = "TEST ACCOUNT HOLDER"
        self.order_prefix = "CNEN"

        # Mock settings
        self.patcher1 = patch('django.conf.settings.SEPAY_WEBHOOK_SECRET', self.webhook_secret)
        self.patcher2 = patch('django.conf.settings.SEPAY_BANK_CODE', self.bank_code)
        self.patcher3 = patch('django.conf.settings.SEPAY_ACCOUNT_NUMBER', self.account_number)
        self.patcher4 = patch('django.conf.settings.SEPAY_ACCOUNT_NAME', self.account_name)
        self.patcher5 = patch('django.conf.settings.SEPAY_ORDER_PREFIX', self.order_prefix)
        self.patcher6 = patch('django.conf.settings.SEPAY_PAYMENT_TIMEOUT_MINUTES', 15)

        self.patcher1.start()
        self.patcher2.start()
        self.patcher3.start()
        self.patcher4.start()
        self.patcher5.start()
        self.patcher6.start()

        from rest_framework.test import APIClient
        self.client = APIClient()
        self.manager = SubscriptionManager()

    def tearDown(self):
        self.patcher1.stop()
        self.patcher2.stop()
        self.patcher3.stop()
        self.patcher4.stop()
        self.patcher5.stop()
        self.patcher6.stop()

    def test_initiate_upgrade_creates_payment_order(self):
        """initiate_upgrade must create a PENDING PaymentOrder and return QR information."""
        result = self.manager.initiate_upgrade(self.user, "Plus")
        self.assertEqual(result['status'], 'payment_pending')
        self.assertIn('payment', result)
        
        payment_info = result['payment']
        self.assertEqual(payment_info['bank_code'], self.bank_code)
        self.assertEqual(payment_info['account_number'], self.account_number)
        self.assertEqual(payment_info['amount'], int(self.plan_plus.total_price))
        self.assertTrue(payment_info['transfer_content'].startswith(f"{self.order_prefix} ORD"))

        # Verify PaymentOrder is in the database
        order = PaymentOrder.objects.get(order_code=payment_info['order_code'])
        self.assertEqual(order.user, self.user)
        self.assertEqual(order.target_tier, "Plus")
        self.assertEqual(order.status, 'PENDING')

    def test_sepay_webhook_signature_validation(self):
        """Webhook should fail with 401 if signature is missing or incorrect, and succeed when valid."""
        # Create an order first
        result = self.manager.initiate_upgrade(self.user, "Plus")
        order_code = result['payment']['order_code']
        amount = result['payment']['amount']

        webhook_url = reverse('sepay-webhook')
        payload = {
            "id": 9999,
            "gateway": "MBBank",
            "transactionDate": "2026-06-29 12:00:00",
            "accountNumber": self.account_number,
            "transferType": "in",
            "transferAmount": amount,
            "accumulated": 100000,
            "subAccount": None,
            "referenceCode": "REF12345",
            "content": f"{self.order_prefix} {order_code}",
            "description": "Payment test"
        }
        payload_bytes = json.dumps(payload, separators=(',', ':')).encode('utf-8')

        # Test case 1: No Authorization header
        response = self.client.post(webhook_url, payload, content_type='application/json')
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

        # Test case 2: Invalid signature
        response = self.client.post(
            webhook_url, payload, content_type='application/json',
            HTTP_AUTHORIZATION="Hmac wrongsignature"
        )
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

        # Test case 3: Valid signature
        import hmac
        import hashlib
        expected_sig = hmac.new(
            self.webhook_secret.encode('utf-8'),
            payload_bytes,
            hashlib.sha256
        ).hexdigest()

        response = self.client.post(
            webhook_url, payload_bytes, content_type='application/json',
            HTTP_AUTHORIZATION=f"Hmac {expected_sig}"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.json()['success'])

        # Verify user is upgraded
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.tier, "Plus")
        self.assertTrue(self.sub.is_active)

        # Verify PaymentOrder is PAID
        order = PaymentOrder.objects.get(order_code=order_code)
        self.assertEqual(order.status, 'PAID')
        self.assertEqual(order.sepay_transaction_id, "9999")
        self.assertEqual(order.bank_reference, "REF12345")

        # Test case 4: Valid signature with X-SePay-Timestamp header
        # Reset subscription and order to pending
        self.sub.tier = "Free"
        self.sub.is_active = False
        self.sub.save()
        order.status = 'PENDING'
        order.save()

        timestamp_val = "1782714154"
        expected_sig_with_ts = hmac.new(
            self.webhook_secret.encode('utf-8'),
            f"{timestamp_val}.".encode('utf-8') + payload_bytes,
            hashlib.sha256
        ).hexdigest()

        response = self.client.post(
            webhook_url, payload_bytes, content_type='application/json',
            HTTP_X_SEPAY_SIGNATURE=f"sha256={expected_sig_with_ts}",
            HTTP_X_SEPAY_TIMESTAMP=timestamp_val
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.json()['success'])

        # Verify user is upgraded
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.tier, "Plus")
        self.assertTrue(self.sub.is_active)

        # Verify PaymentOrder is PAID
        order.refresh_from_db()
        self.assertEqual(order.status, 'PAID')

    def test_payment_status_polling(self):
        """PaymentStatusView should correctly report PENDING then PAID status."""
        result = self.manager.initiate_upgrade(self.user, "Plus")
        order_id = result['payment']['order_id']
        order_code = result['payment']['order_code']

        # Log in user
        self.client.force_authenticate(user=self.user)

        # Check status (should be PENDING)
        status_url = reverse('payment-status', kwargs={'order_id': order_id})
        response = self.client.get(status_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()['status'], 'PENDING')

        # Simulate webhook payment confirmation
        order = PaymentOrder.objects.get(id=order_id)
        order.status = 'PAID'
        order.save()

        # Check status again (should be PAID)
        response = self.client.get(status_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()['status'], 'PAID')

    def test_expire_pending_payment_orders_task(self):
        """Celery task must mark expired pending payment orders as EXPIRED."""
        result = self.manager.initiate_upgrade(self.user, "Plus")
        order_code = result['payment']['order_code']

        # Set order creation / expiry time to the past
        from django.utils import timezone
        order = PaymentOrder.objects.get(order_code=order_code)
        order.expires_at = timezone.now() - timezone.timedelta(seconds=1)
        order.save()

        # Run task
        from .tasks import expire_pending_payment_orders
        msg = expire_pending_payment_orders()
        self.assertIn("Expired 1 pending payment orders", msg)

        order.refresh_from_db()
        self.assertEqual(order.status, 'EXPIRED')

    def test_downgrade_request_returns_bad_request(self):
        """Verify that attempting to register/downgrade to a lower tier returns 400 Bad Request."""
        self.sub.tier = "Pro"
        self.sub.is_active = True
        self.sub.save()
        self.user.subscription = self.sub
        
        self.client.force_authenticate(user=self.user)
        
        url = reverse('subscription-register')
        response = self.client.post(url, {'tier': 'Plus'})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.json()['error'], 'Không hỗ trợ hạ cấp gói dịch vụ.')


from django.test import override_settings
from apps.core_shared.billing import (
    BILLING_MODE_DISABLED,
    BILLING_MODE_ENABLE,
    ERROR_CODE_BILLING_DISABLED,
    normalize_billing_mode,
)
from apps.gamification.models import CoinPurchaseOrder


class BillingModeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="billinguser",
            email="billinguser@example.com",
            password="testpassword"
        )
        self.sub, _ = UserSubscription.objects.get_or_create(user=self.user)
        self.sub.tier = "Free"
        self.sub.save()

        SubscriptionPlan.objects.all().delete()
        SubscriptionPlan.objects.create(
            tier="Plus", price=Decimal("49000.00"), vat=Decimal("10.00"), description="Plus"
        )

        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_normalize_billing_mode(self):
        self.assertEqual(normalize_billing_mode('enable'), BILLING_MODE_ENABLE)
        self.assertEqual(normalize_billing_mode('ENABLED'), BILLING_MODE_ENABLE)
        self.assertEqual(normalize_billing_mode(' enable '), BILLING_MODE_ENABLE)
        self.assertEqual(normalize_billing_mode('disabled'), BILLING_MODE_DISABLED)
        self.assertEqual(normalize_billing_mode(''), BILLING_MODE_DISABLED)
        self.assertEqual(normalize_billing_mode(None), BILLING_MODE_DISABLED)
        self.assertEqual(normalize_billing_mode('invalid'), BILLING_MODE_DISABLED)

    @override_settings(BILLING_MODE='disabled')
    def test_billing_disabled_blocks_subscription_upgrade_and_coin_purchase(self):
        sub_response = self.client.post(reverse('subscription-register'), {'tier': 'Plus'})
        self.assertEqual(sub_response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(sub_response.json()['error'], ERROR_CODE_BILLING_DISABLED)
        self.assertIn('chưa hoạt động', sub_response.json()['message'])
        self.assertEqual(PaymentOrder.objects.filter(user=self.user).count(), 0)

        coin_response = self.client.post(
            reverse('initiate-coin-purchase'),
            {'lang': 'zh', 'coin_amount': 50},
            format='json',
        )
        self.assertEqual(coin_response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(coin_response.json()['error'], ERROR_CODE_BILLING_DISABLED)
        self.assertIn('Cảm ơn bạn đã sử dụng dịch vụ', coin_response.json()['message'])
        self.assertEqual(CoinPurchaseOrder.objects.filter(user=self.user).count(), 0)

        usage_response = self.client.get(reverse('subscription-usage'))
        self.assertEqual(usage_response.status_code, status.HTTP_200_OK)
        self.assertEqual(usage_response.json()['billing_mode'], BILLING_MODE_DISABLED)
        self.assertFalse(usage_response.json()['billing_enabled'])

    @override_settings(
        BILLING_MODE='enable',
        SEPAY_BANK_CODE='MBBank',
        SEPAY_ACCOUNT_NUMBER='0000000000',
        SEPAY_ACCOUNT_NAME='TEST ACCOUNT',
        SEPAY_ORDER_PREFIX='CNEN',
        SEPAY_PAYMENT_TIMEOUT_MINUTES=15,
        VIETQR_BASE_URL='https://img.vietqr.io/image/',
    )
    def test_billing_enable_allows_subscription_upgrade_and_coin_purchase(self):
        sub_response = self.client.post(reverse('subscription-register'), {'tier': 'Plus'})
        self.assertEqual(sub_response.status_code, status.HTTP_200_OK)
        self.assertEqual(sub_response.json()['status'], 'payment_pending')
        self.assertEqual(PaymentOrder.objects.filter(user=self.user).count(), 1)

        coin_response = self.client.post(
            reverse('initiate-coin-purchase'),
            {'lang': 'zh', 'coin_amount': 50},
            format='json',
        )
        self.assertEqual(coin_response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(coin_response.json()['status'], 'payment_pending')
        self.assertEqual(CoinPurchaseOrder.objects.filter(user=self.user).count(), 1)

        usage_response = self.client.get(reverse('subscription-usage'))
        self.assertEqual(usage_response.status_code, status.HTTP_200_OK)
        self.assertEqual(usage_response.json()['billing_mode'], BILLING_MODE_ENABLE)
        self.assertTrue(usage_response.json()['billing_enabled'])




