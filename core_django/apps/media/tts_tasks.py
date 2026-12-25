import hashlib
import logging
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.core.files.base import ContentFile
from celery import shared_task
from core_project.ws_utils import ws_notify
from .services.tts_service import synthesize_tts_bytes

logger = logging.getLogger(__name__)

@shared_task(
    bind=True,
    max_retries=3,
    retry_backoff=True,
    retry_backoff_max=60,
    retry_jitter=True
)
def generate_tts_audio_task(self, task_id, user_id, text, voice, cache_key, **kwargs):
    logger.info(f"Starting async TTS task {task_id} for user {user_id}. Text: {text[:20]}...")

    text_hash = hashlib.md5(f"{text}:{voice}".encode('utf-8')).hexdigest()
    pending_key = f"tts:pending:{text_hash}"

    try:
        audio_bytes = synthesize_tts_bytes(text=text, voice=voice)

        filename = f"tts/{text_hash}.mp3"

        saved_path = default_storage.save(filename, ContentFile(audio_bytes))
        audio_url = default_storage.url(saved_path)

        cache.set(cache_key, audio_url, timeout=60 * 60 * 24 * 7)

        logger.info(f"TTS audio generated successfully for task {task_id}. URL: {audio_url}")

        ws_notify(
            user_id=user_id,
            event_type='tts_complete',
            title='Đã sinh giọng nói thành công',
            payload={
                'task_id': task_id,
                'audio_url': audio_url,
                'text': text
            },
            persist=False,
        )
        return {"status": "success", "audio_url": audio_url}

    except Exception as exc:
        logger.error(f"Error generating TTS for task {task_id}: {exc}")
        ws_notify(
            user_id=user_id,
            event_type='tts_failed',
            title='Lỗi sinh giọng nói',
            payload={
                'task_id': task_id,
                'error': str(exc)
            },
            persist=False,
        )
        raise self.retry(exc=exc)

    finally:
        # Always clear pending key to unblock future requests for the same text+voice,
        # regardless of success, failure, or max retries exhausted.
        cache.delete(pending_key)

