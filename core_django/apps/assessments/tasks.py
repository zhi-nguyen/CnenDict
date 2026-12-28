import os
import subprocess
import logging
import requests
import shutil
import json
from django.conf import settings
from celery import shared_task
from celery.exceptions import Retry, MaxRetriesExceededError
from requests.exceptions import RequestException
from google.cloud import storage
from .models import AssessmentTask
from core_project.ws_utils import ws_notify
from apps.core_shared.errors import log_and_mask
from apps.subscriptions.middleware import refund_volume_limit

logger = logging.getLogger(__name__)

MSG_AUDIO_INVALID = "Tệp âm thanh không hợp lệ hoặc không thể phân tích."
MSG_AUDIO_PARSE_FAILED = "Không thể phân tích tệp âm thanh. Vui lòng thử lại với tệp khác."
MSG_AUDIO_MISSING = "Không tìm thấy tệp âm thanh để xử lý. Vui lòng ghi âm và gửi lại."
MSG_AUDIO_DURATION_TIMEOUT = "Quá thời gian phân tích thời lượng tệp ghi âm (Metadata Timeout)."
MSG_SCORING_FAILED = "Chấm điểm thất bại do sự cố hệ thống. Vui lòng thử lại sau."
MSG_SCORING_RETRYING = "Hệ thống đang thử xử lý lại bản ghi âm của bạn."
MSG_SCORING_OVERLOADED = "Hệ thống chấm điểm đang quá tải. Vui lòng thử lại sau ít phút."

AI_ERROR_CODE_MESSAGES = {
    "oom_error": MSG_SCORING_OVERLOADED,
    "model_error": MSG_SCORING_FAILED,
    "no_speech": "Không phát hiện được giọng nói trong bản ghi âm.",
    "invalid_audio": MSG_AUDIO_INVALID,
    "empty_target": "Văn bản mục tiêu không được để trống.",
    "file_missing": MSG_AUDIO_MISSING,
    "internal_error": MSG_SCORING_FAILED,
}


def _map_ai_service_error(response, default_message: str) -> tuple[str, str]:
    """Extract only safe error_code from AI service response and map to a fixed Vietnamese message."""
    raw_detail = ""
    error_code = ""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            error_code = str(payload.get("error_code") or "").strip()
            raw_detail = str(payload.get("detail") or payload.get("error") or "")
    except ValueError:
        raw_detail = ""
    return AI_ERROR_CODE_MESSAGES.get(error_code, default_message), f"{error_code}:{raw_detail}"

AI_SERVICE_URLS = {
    'zh': os.environ.get('AI_SERVICE_ZH_URL') or getattr(settings, 'AI_SERVICE_ZH_URL', ''),
}

TARGET_SAMPLE_RATE = 16000
TARGET_CHANNELS = 1


def convert_audio_to_16k(input_path: str) -> str:
    """
    Convert any audio file to 16 kHz, mono, 16-bit PCM WAV using ffmpeg.

    Returns the path to the converted file (suffix ``_16k.wav``).
    If the conversion fails, the original path is returned so inference
    can still be attempted.
    """
    base, _ = os.path.splitext(input_path)
    output_path = f"{base}_16k.wav"

    cmd = [
        "ffmpeg", "-y",
        "-i", input_path,
        "-ar", str(TARGET_SAMPLE_RATE),
        "-ac", str(TARGET_CHANNELS),
        "-sample_fmt", "s16",
        "-f", "wav",
        output_path,
    ]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0 and os.path.exists(output_path):
            size_kb = os.path.getsize(output_path) / 1024
            logger.info(
                f"🔊 Audio converted → 16 kHz mono WAV: "
                f"{os.path.basename(output_path)} ({size_kb:.1f} KB)"
            )
            return output_path
        else:
            logger.warning(
                f"⚠️ ffmpeg exited {result.returncode}, using original. "
                f"stderr: {result.stderr[:300]}"
            )
            return input_path

    except FileNotFoundError:
        logger.warning("⚠️ ffmpeg not found — skipping conversion, using original file")
        return input_path
    except subprocess.TimeoutExpired:
        logger.warning("⚠️ ffmpeg timed out — using original file")
        return input_path
    except Exception as exc:
        logger.warning(f"⚠️ Audio conversion error: {exc} — using original file")
        return input_path


def cleanup_audio_files(*paths):
    """Delete temporary audio files from disk."""
    for path in paths:
        if path and os.path.exists(path):
            try:
                os.remove(path)
                logger.info(f"🗑️ Cleaned up: {os.path.basename(path)}")
            except OSError as exc:
                logger.warning(f"⚠️ Failed to delete {path}: {exc}")


def upload_to_gcs(local_path: str, target_blob_name: str, bucket_name: str) -> str:
    """
    Upload a local file to a GCS bucket.
    Uses the service account credentials pointed to by GOOGLE_APPLICATION_CREDENTIALS.
    """
    try:
        client = storage.Client()
        bucket = client.bucket(bucket_name)
        blob = bucket.blob(target_blob_name)
        blob.upload_from_filename(local_path)
        logger.info(f"☁️ Uploaded successfully: gs://{bucket_name}/{target_blob_name}")
        return blob.public_url
    except Exception as e:
        logger.error(f"❌ Failed to upload {local_path} to GCS: {e}")
        raise e

def execute_task_refund(task_id, rate_limit_user_id) -> bool:
    """
    Core business logic for executing a refund on an AssessmentTask.
    1. Acquire atomic lock (update refund_status from NOT_REFUNDED to PENDING)
    2. Execute refund_volume_limit
    3. Update final refund_status (SUCCESS / FAILED)
    Returns True if refund was successfully executed, False otherwise.
    """
    try:
        updated = AssessmentTask.objects.filter(
            id=task_id,
            refund_status='NOT_REFUNDED'
        ).update(refund_status='PENDING')
        
        if not updated:
            logger.info(f"Refund lock not acquired for task {task_id} (already pending or completed).")
            return False
            
        task = AssessmentTask.objects.get(id=task_id)
        file_size = 0
        try:
            if task.audio_file and os.path.exists(task.audio_file.path):
                file_size = os.path.getsize(task.audio_file.path)
            elif task.audio_file:
                file_size = task.audio_file.size
        except Exception as e:
            logger.warning(f"Could not determine file size for refund: {e}")

        if file_size > 0 and rate_limit_user_id:
            refund_volume_limit(rate_limit_user_id, file_size)
            logger.info(f"Successfully refunded {file_size} bytes to user {rate_limit_user_id} for task {task_id}.")
            
        task.refund_status = 'SUCCESS'
        task.save(update_fields=['refund_status'])
        return True
    except Exception as e:
        logger.error(f"Error executing refund for task {task_id}: {e}")
        AssessmentTask.objects.filter(id=task_id).update(refund_status='FAILED')
        return False


@shared_task(max_retries=1, default_retry_delay=5)
def process_refund_task(task_id, rate_limit_user_id):
    """
    Asynchronous task to process refund for a timed-out AssessmentTask.
    """
    logger.info(f"Starting async refund process for task {task_id}...")
    try:
        task = AssessmentTask.objects.get(id=task_id)
        task.status = 'FAILED'
        task.error_message = 'Timeout'
        task.save(update_fields=['status', 'error_message'])
    except AssessmentTask.DoesNotExist:
        logger.error(f"Task {task_id} not found during refund.")
        return False
        
    return execute_task_refund(task_id, rate_limit_user_id)


@shared_task(bind=True, max_retries=2, default_retry_delay=5, queue='queue_ai')
def process_audio_task(self, assessment_id, file_path, target_text='', language='zh', user_id=None, rate_limit_user_id=None, duration_limit=30, **kwargs):
    """
    Convert audio to 16 kHz mono WAV, send it to ai-service-zh (FunASR Paraformer-zh),
    store the result, and clean up temporary audio files.
    """
    converted_path = None
    is_retrying = False

    try:
        task = AssessmentTask.objects.get(id=assessment_id)
    except AssessmentTask.DoesNotExist:
        logger.error(f"AssessmentTask {assessment_id} not found.")
        return {"error": "Task not found"}

    # Abort if the task was already cancelled by the user via refund timeout, or is already completed
    if task.status == 'FAILED' and task.error_message == 'Timeout':
        logger.info(f"Task {assessment_id} was cancelled by user timeout. Aborting execution.")
        return {"status": "aborted", "reason": "user_timeout"}

    if task.status == 'COMPLETED':
        logger.info(f"Task {assessment_id} is already COMPLETED. Aborting execution.")
        return {"status": "aborted", "reason": "already_completed"}

    # Reconstruct rate_limit_user_id if not provided
    if not rate_limit_user_id:
        if task.user:
            rate_limit_user_id = f"user:{task.user.id}"
        elif user_id:
            if str(user_id).startswith('user:') or str(user_id).startswith('guest:'):
                rate_limit_user_id = str(user_id)
            else:
                rate_limit_user_id = f"guest:{user_id}"
        else:
            rate_limit_user_id = "guest:anonymous"

    # Determine file size (rate_limit_bytes) for potential refund
    file_size = 0
    try:
        if os.path.exists(file_path):
            file_size = os.path.getsize(file_path)
        elif task.audio_file:
            file_size = task.audio_file.size
    except Exception as e:
        logger.warning(f"Could not determine file size for rate limit refund: {e}")

    task.status = 'PROCESSING'
    task.save(update_fields=['status'])

    try:
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"Audio file not found at {file_path}")

        import subprocess
        duration = 0
        has_error = False
        error_msg = ''
        try:
            cmd = [
                'ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                '-of', 'default=noprint_wrappers=1:nokey=1', file_path
            ]
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=5)
            if result.returncode == 0:
                duration = float(result.stdout.strip())
                if duration > duration_limit:
                    has_error = True
                    error_msg = f'Thời lượng tệp ghi âm vượt quá giới hạn tối đa cho phép cho gói của bạn ({duration_limit} giây).'
            else:
                has_error = True
                error_msg = MSG_AUDIO_INVALID
        except subprocess.TimeoutExpired:
            has_error = True
            error_msg = MSG_AUDIO_DURATION_TIMEOUT
        except Exception as e:
            log_and_mask(logger, e, f"ffprobe failed for assessment {assessment_id}")
            has_error = True
            error_msg = MSG_AUDIO_PARSE_FAILED

        if has_error:
            try:
                if task.audio_file and os.path.exists(task.audio_file.path):
                    task.audio_file.delete()
            except Exception:
                pass
            refund_volume_limit(rate_limit_user_id, file_size)
            
            task.status = 'FAILED'
            task.error_message = error_msg
            task.save(update_fields=['status', 'error_message'])
            
            ws_notify(
                user_id=user_id,
                event_type='score_failed',
                title='Chấm điểm thất bại',
                payload={
                    'task_id': str(assessment_id),
                    'error': error_msg,
                    'language': language,
                },
            )
            return {"error": error_msg, "status": "failed", "reason": "invalid_audio"}

        ai_service_url = AI_SERVICE_URLS.get(language)
        if not ai_service_url:
            raise ValueError(f"Unsupported language: {language}")

        converted_path = convert_audio_to_16k(file_path)
        send_path = converted_path

        with open(send_path, 'rb') as f:
            files = {'audio_file': (os.path.basename(send_path), f, 'audio/wav')}
            data = {}
            if target_text and target_text.strip():
                data['target_text'] = target_text

            response = requests.post(
                ai_service_url,
                files=files,
                data=data,
                timeout=60,  # accounts for tunnel latency + GPU inference time
            )

        # Client error (400): do not refund rate limit quota
        if response.status_code == 400:
            public_error, raw_error = _map_ai_service_error(response, MSG_AUDIO_INVALID)
            logger.warning(f"⚠️ AI service ({language}) returned 400: {raw_error}")
            task.status = 'FAILED'
            task.error_message = public_error
            task.save(update_fields=['status', 'error_message'])
            
            ws_notify(
                user_id=user_id,
                event_type='score_failed',
                title='Chấm điểm thất bại',
                payload={
                    'task_id': str(assessment_id),
                    'error': public_error,
                    'language': language,
                },
            )
            
            return {"error": public_error, "status": "failed", "reason": "client_error"}

        # Nếu AI Service phản hồi lỗi cấu trúc hệ thống (500, 502, 503, 504...)
        # Chủ động ném ngoại lệ để đi vào khối except xử lý retry hoặc hoàn tiền
        if response.status_code in [500, 502, 503, 504]:
            response.raise_for_status()

        response.raise_for_status()
        score_data = response.json()

        task.result_data = score_data

        if isinstance(score_data, dict):
            score = (
                score_data.get('overall_score')
                or score_data.get('fluency_score')
            )
            if score is not None:
                try:
                    task.score = float(score)
                except (ValueError, TypeError):
                    task.score = 0.0

        task.status = 'COMPLETED'
        task.save(update_fields=['status', 'score', 'result_data'])

        logger.warning(f"✅ Assessment {assessment_id} ({language}) - Score: {task.score}")

        try:
            raw_user_identifier = str(user_id).split(':')[-1] if user_id else "anonymous"
            user_folder = str(task.user.id) if task.user else raw_user_identifier
            
            bucket_name = os.environ.get('GS_BUCKET_NAME') or getattr(settings, 'GS_BUCKET_NAME', '')
            if not bucket_name:
                raise ValueError("GS_BUCKET_NAME environment variable must be set for GCS upload.")
            ext = os.path.splitext(file_path)[1] or '.wav'
            
            gcs_audio_blob = f"assessments/{user_folder}/{assessment_id}{ext}"
            gcs_json_blob = f"assessments/{user_folder}/{assessment_id}.json"
            
            upload_to_gcs(file_path, gcs_audio_blob, bucket_name)
            
            temp_json_path = f"{file_path}.json"
            json_data = {
                "id": str(task.id),
                "language": task.language,
                "score": task.score,
                "result_data": task.result_data,
                "created_at": task.created_at.isoformat()
            }
            with open(temp_json_path, 'w', encoding='utf-8') as f:
                json.dump(json_data, f, ensure_ascii=False, indent=4)
            
            upload_to_gcs(temp_json_path, gcs_json_blob, bucket_name)
            cleanup_audio_files(temp_json_path)
            
            logger.info(f"💾 Saved permanent files to GCS gs://{bucket_name}/assessments/{user_folder}/")
        except Exception as perm_err:
            logger.error(f"⚠️ Failed to save permanent files to GCS: {perm_err}")

        ws_notify(
            user_id=user_id,
            event_type='score_complete',
            title=f'Chấm điểm hoàn tất — {task.score:.0f} điểm' if task.score else 'Chấm điểm hoàn tất',
            payload={
                'task_id': str(assessment_id),
                'score': task.score,
                'language': language,
                'result_data': score_data,
                'target_text': target_text,
            },
        )

        return score_data

    except FileNotFoundError as exc:
        error_id = log_and_mask(logger, exc, f"Audio file not found for assessment {assessment_id}")
        task.status = 'FAILED'
        task.error_message = MSG_AUDIO_MISSING
        task.save(update_fields=['status', 'error_message'])
        
        execute_task_refund(str(assessment_id), rate_limit_user_id)
        
        try:
            ws_notify(
                user_id=user_id,
                event_type='score_failed',
                title='Chấm điểm thất bại (Không tìm thấy tệp âm thanh)',
                payload={
                    'task_id': str(assessment_id),
                    'error': MSG_AUDIO_MISSING,
                    'error_id': error_id,
                    'language': language,
                },
            )
        except Exception as ws_err:
            logger.error(f"⚠️ Failed to send WS notification for task {assessment_id}: {ws_err}")
            
        return {"status": "error", "reason": "file_not_found_on_disk", "error_id": error_id}

    except (RequestException, Exception) as exc:
        error_id = log_and_mask(logger, exc, f"Error processing assessment {assessment_id}")
        
        def finalize_failure(error_msg):
            task.status = 'FAILED'
            task.error_message = error_msg
            task.save(update_fields=['status', 'error_message'])
            
            execute_task_refund(str(assessment_id), rate_limit_user_id)
            
            try:
                ws_notify(
                    user_id=user_id,
                    event_type='score_failed',
                    title='Chấm điểm thất bại (Hết lượt thử lại)',
                    payload={
                        'task_id': str(assessment_id),
                        'error': task.error_message,
                        'error_id': error_id,
                        'language': language,
                    },
                )
            except Exception as ws_err:
                logger.error(f"⚠️ Failed to send WS notification for task {assessment_id}: {ws_err}")

        # Kiểm tra xem đã đạt đến số lần thử lại tối đa chưa
        if self.request.retries >= self.max_retries:
            logger.warning(f"⚠️ Max retries reached ({self.request.retries}/{self.max_retries}) for task {assessment_id}. Finalizing failure.")
            finalize_failure(MSG_SCORING_FAILED)
            return {"status": "error", "reason": "system_max_retries_exhausted", "error_id": error_id}
            
        else:
            countdown = 5
            # Nếu gặp lỗi 503 từ AI service, có thể chờ lâu hơn
            if hasattr(exc, 'response') and exc.response is not None and exc.response.status_code == 503:
                countdown = 10
                task.status = 'PENDING'
                public_error, raw_error = _map_ai_service_error(exc.response, MSG_SCORING_OVERLOADED)
                logger.warning(f"⚠️ AI service ({language}) returned 503: {raw_error}")
                task.error_message = public_error
                task.save(update_fields=['status', 'error_message'])
            else:
                # Giữ trạng thái là PROCESSING khi đang thử lại
                task.status = 'PROCESSING'
                task.error_message = MSG_SCORING_RETRYING
                task.save(update_fields=['status', 'error_message'])

            is_retrying = True
            try:
                raise self.retry(exc=exc, countdown=countdown)
            except MaxRetriesExceededError:
                logger.warning(f"⚠️ MaxRetriesExceededError raised by retry() for task {assessment_id}.")
                finalize_failure(MSG_SCORING_FAILED)
                return {"status": "error", "reason": "system_max_retries_exhausted", "error_id": error_id}

    finally:
        # Keep original file_path while retrying so subsequent runs can reuse it
        if is_retrying:
            cleanup_audio_files(converted_path)
        else:
            cleanup_audio_files(file_path, converted_path)
