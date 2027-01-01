from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.parsers import MultiPartParser, FormParser
from .models import AssessmentTask
from .serializers import AssessmentTaskSerializer
from .tasks import process_audio_task, process_refund_task
from rest_framework.permissions import AllowAny
import subprocess
import os
import logging
from apps.subscriptions.middleware import refund_volume_limit
from .utils import is_service_available

from rest_framework.throttling import AnonRateThrottle, UserRateThrottle

logger = logging.getLogger(__name__)


class SubmitAssessmentAnonThrottle(AnonRateThrottle):
    rate = '5/minute'


class SubmitAssessmentUserThrottle(UserRateThrottle):
    rate = '20/minute'


class SubmitAssessmentView(APIView):
    """
    POST /api/v1/assessments/submit/
    Accepts audio + optional target_text + language (zh).
    Saves audio to disk, enqueues a Celery task, returns task_id immediately.
    """
    parser_classes = (MultiPartParser, FormParser)
    throttle_classes = (SubmitAssessmentAnonThrottle, SubmitAssessmentUserThrottle)

    def post(self, request, *args, **kwargs):
        if not is_service_available():
            return Response(
                {
                    'error': 'Service Unavailable',
                    'message': 'Dịch vụ chấm điểm hiện đang bảo trì hoặc tạm ngưng hoạt động. Vui lòng quay lại sau.'
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE
            )

        audio_file = request.FILES.get('audio')
        if not audio_file:
            return Response(
                {'error': 'No audio file provided.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if request.user and request.user.is_authenticated:
            user_tier = getattr(request.user.subscription, 'tier', 'Free') if hasattr(request.user, 'subscription') else 'Free'
        else:
            user_tier = 'Guest'

        tier_duration_limits = {
            'Guest': 15,
            'Free': 30,
            'Plus': 60,
            'Pro': 120,
            'Premium': 120
        }
        tier_size_limits = {
            'Guest': 250 * 1024,
            'Free': 500 * 1024,
            'Plus': 1024 * 1024,
            'Pro': 2 * 1024 * 1024,
            'Premium': 2 * 1024 * 1024
        }

        duration_limit = tier_duration_limits.get(user_tier, 30)
        size_limit = tier_size_limits.get(user_tier, 500 * 1024)

        if audio_file.size > size_limit:
            guest_id = request.data.get('guest_id')
            rate_limit_user_id = getattr(request, 'rate_limit_user_id', None)
            if not rate_limit_user_id:
                if request.user and request.user.is_authenticated:
                    rate_limit_user_id = f"user:{request.user.id}"
                else:
                    identifier = guest_id if guest_id else request.META.get('REMOTE_ADDR', 'anonymous')
                    rate_limit_user_id = f"guest:{identifier}"
            
            refund_volume_limit(rate_limit_user_id, audio_file.size)
            limit_display = f"{size_limit / (1024 * 1024):.2f}MB" if size_limit >= 1024 * 1024 else f"{size_limit / 1024:.0f}KB"
            return Response(
                {'error': f'Dung lượng tệp ghi âm vượt quá giới hạn tối đa cho phép cho gói của bạn ({limit_display}).'},
                status=status.HTTP_400_BAD_REQUEST
            )

        target_text = request.data.get('target_text', '')
        language = request.data.get('language', 'zh')

        if language != 'zh':
            return Response(
                {'error': f'Unsupported language: {language}. Only "zh" is supported.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if user_tier in ('Plus', 'Premium', 'Pro'):
            target_queue = 'queue_paid'
        elif user_tier == 'Free':
            target_queue = 'queue_free'
        else:
            target_queue = 'queue_guest'

        task = AssessmentTask.objects.create(
            user=request.user if request.user.is_authenticated else None,
            audio_file=audio_file,
            target_text=target_text,
            language=language,
            status='PENDING',
            queue_name=target_queue,
        )

        guest_id = request.data.get('guest_id')
        user_id = str(request.user.id) if request.user.is_authenticated else guest_id

        # Lấy rate_limit_user_id từ middleware hoặc tự sinh làm phương án dự phòng
        rate_limit_user_id = getattr(request, 'rate_limit_user_id', None)
        if not rate_limit_user_id:
            if request.user and request.user.is_authenticated:
                rate_limit_user_id = f"user:{request.user.id}"
            else:
                identifier = guest_id if guest_id else request.META.get('REMOTE_ADDR', 'anonymous')
                rate_limit_user_id = f"guest:{identifier}"

        # Duration limits are validated asynchronously on the worker node
        process_audio_task.apply_async(
            args=[
                str(task.id),
                task.audio_file.path,
                target_text,
                language,
                user_id,
            ],
            kwargs={
                'rate_limit_user_id': rate_limit_user_id,
                'duration_limit': duration_limit,
            }
        )


        # Return initial queue position relative to its specific physical queue
        pending_ahead = AssessmentTask.objects.filter(
            status__in=['PENDING', 'PROCESSING'],
            queue_name=target_queue,
            created_at__lt=task.created_at,
        ).count()
        queue_position = pending_ahead + 1

        # Calculate estimated wait time based on normalized EWT formula:
        # EWT = ceil(queue_position / concurrency) * processing_time_per_task
        import math
        concurrency = 2 if target_queue == 'queue_paid' else 1
        processing_time_per_task = 7  # seconds
        estimated_wait_seconds = math.ceil(queue_position / concurrency) * processing_time_per_task

        # Store guest_id mapping in Redis for guest tasks (IDOR protection)
        if not request.user.is_authenticated and guest_id:
            from django.core.cache import cache
            cache.set(f"task_guest:{task.id}", str(guest_id), timeout=86400)  # 24 hours

        return Response(
            {
                'task_id': str(task.id),
                'queue_position': queue_position,
                'estimated_wait_seconds': estimated_wait_seconds,
            },
            status=status.HTTP_202_ACCEPTED,
        )


class AssessmentStatusView(APIView):
    """
    GET /api/v1/assessments/status/<task_id>/
    Returns current status, queue position, and result data when completed.
    """
    throttle_classes = []

    def get(self, request, task_id, *args, **kwargs):
        try:
            task = AssessmentTask.objects.get(id=task_id)
        except AssessmentTask.DoesNotExist:
            return Response(
                {'error': 'Task not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        # IDOR Protection
        if task.user is not None:
            if not request.user.is_authenticated or task.user != request.user:
                return Response(
                    {'error': 'Permission denied. This task belongs to another user.'},
                    status=status.HTTP_403_FORBIDDEN,
                )
        else:
            # Guest task protection
            from django.core.cache import cache
            cached_guest_id = cache.get(f"task_guest:{task.id}")
            if cached_guest_id:
                request_guest_id = request.data.get('guest_id') or request.query_params.get('guest_id') or request.headers.get('X-Guest-ID')
                if request_guest_id != cached_guest_id:
                    return Response(
                        {'error': 'Permission denied. This task belongs to another guest.'},
                        status=status.HTTP_403_FORBIDDEN,
                    )

        serializer = AssessmentTaskSerializer(task)
        return Response(serializer.data, status=status.HTTP_200_OK)


class RefundAssessmentView(APIView):
    """
    POST /api/v1/assessments/refund/
    Allows the client to request a rate limit refund if a task times out (e.g. after 60s).
    """
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        task_id = request.data.get('task_id')
        if not task_id:
            return Response(
                {'error': 'Missing task_id parameter.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            task = AssessmentTask.objects.get(id=task_id)
        except (AssessmentTask.DoesNotExist, ValueError):
            return Response(
                {'error': 'Task not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        # IDOR Protection
        if task.user is not None:
            if not request.user.is_authenticated or task.user != request.user:
                return Response(
                    {'error': 'Permission denied.'},
                    status=status.HTTP_403_FORBIDDEN,
                )
        else:
            # Guest task protection
            from django.core.cache import cache
            cached_guest_id = cache.get(f"task_guest:{task.id}")
            if cached_guest_id:
                request_guest_id = request.data.get('guest_id') or request.query_params.get('guest_id') or request.headers.get('X-Guest-ID')
                if request_guest_id != cached_guest_id:
                    return Response(
                        {'error': 'Permission denied.'},
                        status=status.HTTP_403_FORBIDDEN,
                    )

        if task.status == 'COMPLETED':
            return Response(
                {'error': 'Cannot refund a completed task.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if task.refund_status in ('PENDING', 'SUCCESS'):
            return Response(
                {'status': 'already_failed', 'message': 'Task already timed out and refunded.'},
                status=status.HTTP_200_OK,
            )

        guest_id = request.data.get('guest_id') or request.headers.get('X-Guest-ID')
        if task.user:
            rate_limit_user_id = f"user:{task.user.id}"
        else:
            identifier = guest_id if guest_id else request.META.get('REMOTE_ADDR', 'anonymous')
            rate_limit_user_id = f"guest:{identifier}"

        file_size = task.audio_file.size if task.audio_file else 0

        # Acquire short Redis dispatch lock to avoid enqueuing duplicate refund tasks.
        from django.core.cache import cache
        dispatch_lock_key = f"refund_dispatch_lock:{task.id}"
        if not cache.add(dispatch_lock_key, True, timeout=60):
            return Response(
                {'status': 'already_pending', 'message': 'Refund request is already being processed.'},
                status=status.HTTP_202_ACCEPTED,
            )

        process_refund_task.delay(str(task.id), rate_limit_user_id)
        logger.info(f"Triggered asynchronous refund task for task {task_id}.")

        return Response(
            {
                'status': 'refunded',
                'task_id': str(task.id),
                'refunded_bytes': file_size,
                'message': 'Refund request accepted and is processing asynchronously.',
            },
            status=status.HTTP_202_ACCEPTED,
        )

