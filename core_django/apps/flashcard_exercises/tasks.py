import hashlib
import json
import logging
import random
import re
from typing import Any, Callable, Dict, Optional, Tuple
import unicodedata

from celery import shared_task
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction

from core_project.ws_utils import ws_notify

from .models import FlashcardExercise, UserFlashcardHistory, WritingTask
from .prompts import (
    get_exercise_prompt,
    get_exercise_system_prompt,
    get_writing_check_system_prompt,
    get_writing_prompt,
)

logger = logging.getLogger(__name__)

AI_QUEUE_NAME = "queue_ai"
DEFAULT_TASK_MAX_RETRIES = 3
DEFAULT_RETRY_DELAY_SECONDS = 10
BASE_RETRY_DELAY_SECONDS = 5
MAX_RETRY_DELAY_SECONDS = 60
RETRY_JITTER_MIN_FACTOR = 0.8
RETRY_JITTER_MAX_FACTOR = 1.2
RATE_LIMIT_STATUS_CODE = 429

TASK_STATUS_SUCCESS = "SUCCESS"
TASK_STATUS_FAILED = "FAILED"

EXERCISE_CACHE_KEY_PREFIX = "flashcard_ex"
WRITING_EVAL_CACHE_PREFIX = "writing_eval"
WRITING_EVAL_LOCK_PREFIX = "writing_eval_lock"
WRITING_EVAL_CACHE_TTL_SECONDS = 3600
WRITING_EVAL_LOCK_TTL_SECONDS = 30
LOCK_RETRY_COUNTDOWN_SECONDS = 2

FALLBACK_REQUIRED_KEYS: Tuple[str, ...] = ("score", "is_correct", "feedback")

MSG_RATE_LIMITED = "Hệ thống AI đang quá tải. Vui lòng thử lại sau ít phút."
MSG_WRITING_CHECK_FAILED = "Không thể kiểm tra câu lúc này. Linh Thạch (nếu có) đã được hoàn lại."
MSG_GENERAL_WRITING_FAILED = "Không thể chấm điểm bài viết lúc này. Linh Thạch (nếu có) đã được hoàn lại."
MSG_GENERATE_EXERCISES_FAILED = "Không thể tạo bài tập lúc này. Vui lòng thử lại sau."


def _exercise_cache_key(word: str, lang: str) -> str:
    return f"{EXERCISE_CACHE_KEY_PREFIX}:{word}:{lang}"


def _clear_exercise_cache(word: str, lang: str) -> None:
    try:
        cache.delete(_exercise_cache_key(word, lang))
    except Exception as exc:
        logger.warning(f"Failed to delete exercise cache key for {word} ({lang}): {exc}")


def _normalize_writing_sentence(sentence: str) -> str:
    normalized = unicodedata.normalize("NFC", sentence).strip()
    return re.sub(r"\s+", " ", normalized)


def _writing_eval_digest(target_word: str, sentence: str, lang: str) -> str:
    normalized_sentence = _normalize_writing_sentence(sentence)
    raw_key = f"{lang}\0{target_word.strip()}\0{normalized_sentence}"
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _writing_eval_cache_key(digest: str) -> str:
    return f"{WRITING_EVAL_CACHE_PREFIX}:{digest}"


def _writing_eval_lock_key(digest: str) -> str:
    return f"{WRITING_EVAL_LOCK_PREFIX}:{digest}"


def _get_cached_writing_eval(digest: str) -> Optional[Dict[str, Any]]:
    try:
        cached = cache.get(_writing_eval_cache_key(digest))
        if isinstance(cached, dict):
            return dict(cached)
    except Exception as exc:
        logger.warning(f"Failed reading writing evaluation cache: {exc}")
    return None


def _set_cached_writing_eval(digest: str, result_data: Dict[str, Any]) -> None:
    try:
        cache.set(
            _writing_eval_cache_key(digest),
            dict(result_data),
            timeout=WRITING_EVAL_CACHE_TTL_SECONDS,
        )
    except Exception as exc:
        logger.warning(f"Failed writing evaluation cache: {exc}")


def _acquire_writing_eval_lock(digest: str) -> bool:
    try:
        return bool(cache.add(_writing_eval_lock_key(digest), "1", timeout=WRITING_EVAL_LOCK_TTL_SECONDS))
    except Exception as exc:
        logger.warning(f"Failed acquiring writing evaluation lock: {exc}")
        return True


def _release_writing_eval_lock(digest: str) -> None:
    try:
        cache.delete(_writing_eval_lock_key(digest))
    except Exception as exc:
        logger.warning(f"Failed releasing writing evaluation lock: {exc}")


def _is_genai_api_error(exc: Exception) -> bool:
    try:
        from google.genai import errors
        return isinstance(exc, errors.APIError)
    except ImportError:
        return False


def _is_rate_limit_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    if code is None:
        code = getattr(exc, "status_code", None)
    if code == RATE_LIMIT_STATUS_CODE or str(code) == str(RATE_LIMIT_STATUS_CODE):
        return True
    text = str(exc)
    return str(RATE_LIMIT_STATUS_CODE) in text or "ResourceExhausted" in text


def _extract_retry_after_seconds(exc: Exception) -> Optional[float]:
    retry_after = getattr(exc, "retry_after", None)
    if isinstance(retry_after, (int, float)) and retry_after > 0:
        return float(retry_after)
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers and hasattr(headers, "get"):
        raw = headers.get("Retry-After")
        if raw:
            try:
                return max(0.0, float(str(raw).strip()))
            except ValueError:
                return None
    return None


def _compute_retry_countdown(retry_index: int, retry_after: Optional[float] = None) -> int:
    base_delay = min(BASE_RETRY_DELAY_SECONDS * (2 ** retry_index), MAX_RETRY_DELAY_SECONDS)
    jittered_delay = base_delay * random.uniform(RETRY_JITTER_MIN_FACTOR, RETRY_JITTER_MAX_FACTOR)
    if retry_after is not None and retry_after > 0:
        jittered_delay = max(jittered_delay, min(retry_after, MAX_RETRY_DELAY_SECONDS))
    return max(1, round(jittered_delay))


def _sanitize_error_message(exc: Exception, default_message: str) -> str:
    if _is_rate_limit_error(exc):
        return MSG_RATE_LIMITED
    return default_message


def _retry_or_fail_task(
    task: Any,
    exc: Exception,
    *,
    is_retryable: bool,
    on_final_failure: Callable[[], None],
    retry_kwargs: Optional[Dict[str, Any]] = None,
) -> None:
    if is_retryable and task.request.retries < task.max_retries:
        retry_after = _extract_retry_after_seconds(exc)
        countdown = _compute_retry_countdown(task.request.retries, retry_after=retry_after)
        logger.warning(
            f"Retrying task {task.name} (attempt {task.request.retries + 1}/{task.max_retries}) "
            f"in {countdown}s due to: {exc}"
        )
        if retry_kwargs is not None:
            raise task.retry(exc=exc, countdown=countdown, kwargs=retry_kwargs)
        raise task.retry(exc=exc, countdown=countdown)

    on_final_failure()
    raise exc


def _validate_writing_result(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("AI writing evaluation response must be a JSON object")
    missing_keys = [key for key in FALLBACK_REQUIRED_KEYS if key not in data]
    if missing_keys:
        raise ValueError(f"AI writing evaluation response missing keys: {missing_keys}")
    return data


def _mark_writing_task_success(writing_task_id: Optional[str], result_data: Dict[str, Any]) -> None:
    if not writing_task_id:
        return
    try:
        task_obj = WritingTask.objects.get(id=writing_task_id)
        task_obj.status = TASK_STATUS_SUCCESS
        task_obj.result_data = result_data
        task_obj.save(update_fields=["status", "result_data"])
    except WritingTask.DoesNotExist:
        pass


def handle_task_failure(
    writing_task_id: Optional[str],
    user_id: Optional[str],
    lang: str,
    cost: int,
    error_msg: str,
    user_error_msg: Optional[str] = None,
) -> None:
    from apps.gamification.coin_service import CoinService
    from django.contrib.auth import get_user_model

    logger.error(f"Writing task failed (task_id={writing_task_id}, user_id={user_id}): {error_msg}")
    public_error = user_error_msg or MSG_WRITING_CHECK_FAILED
    should_refund = bool(cost > 0 and user_id)

    if writing_task_id:
        try:
            with transaction.atomic():
                task_obj = WritingTask.objects.select_for_update().get(id=writing_task_id)
                if task_obj.status == TASK_STATUS_FAILED:
                    should_refund = False
                else:
                    task_obj.status = TASK_STATUS_FAILED
                    task_obj.error_message = public_error
                    task_obj.save(update_fields=["status", "error_message"])
        except WritingTask.DoesNotExist:
            pass

    if should_refund and user_id:
        User = get_user_model()
        try:
            user = User.objects.get(id=user_id)
            CoinService.refund_coins(
                user=user,
                lang=lang,
                amount=cost,
                reference_id=str(writing_task_id) if writing_task_id else "",
                note="Refund for writing task failure",
            )
        except Exception as ex:
            logger.error(f"Failed to refund coins for user {user_id}: {ex}")


def clean_json_string(raw_text: str) -> str:
    """Strip markdown code block wrappers if any."""
    text = raw_text.strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


def call_tts_service(text: str, lang: str) -> str:
    """Sinh audio TTS in-process qua module dùng chung và lưu vào Django Storage."""
    from apps.media.services.tts_service import resolve_voice, synthesize_tts_bytes

    voice = resolve_voice(lang=lang)
    try:
        text_hash = hashlib.md5(f"{text}:{voice}".encode("utf-8")).hexdigest()
        filename = f"flashcard_audio/{text_hash}.mp3"

        if default_storage.exists(filename):
            return default_storage.url(filename)

        audio_bytes = synthesize_tts_bytes(text=text, lang=lang, voice=voice)
        saved_path = default_storage.save(filename, ContentFile(audio_bytes))
        return default_storage.url(saved_path)
    except Exception as e:
        logger.error(f"Failed to generate TTS audio: {e}")
        return ""


@shared_task(
    bind=True,
    max_retries=DEFAULT_TASK_MAX_RETRIES,
    default_retry_delay=DEFAULT_RETRY_DELAY_SECONDS,
    queue=AI_QUEUE_NAME,
)
def generate_exercises_task(self, word, lang, user_id=None, **kwargs):
    logger.info(f"Starting exercise generation task for: {word} ({lang})")

    exercises = FlashcardExercise.objects.filter(word=word, lang=lang)

    if user_id:
        completed_ids = list(
            UserFlashcardHistory.objects.filter(
                user_id=user_id, word=word, lang=lang
            ).values_list("exercise_id", flat=True)
        )

        unused_reading = [ex for ex in exercises if ex.exercise_type == "reading" and ex.id not in completed_ids]
        unused_listening = [ex for ex in exercises if ex.exercise_type == "listening" and ex.id not in completed_ids]

        if unused_reading and unused_listening:
            logger.info("Found unused exercises in DB cache for user.")
            reading_ex = unused_reading[0]
            listening_ex = unused_listening[0]

            result_data = {
                "reading": {
                    "id": str(reading_ex.id),
                    "content": reading_ex.content,
                    "audio_url": reading_ex.audio_url,
                },
                "listening": {
                    "id": str(listening_ex.id),
                    "content": listening_ex.content,
                    "audio_url": listening_ex.audio_url,
                },
            }
            ws_notify(
                user_id=user_id,
                event_type="flashcard_exercises_ready",
                title="Bài tập đã sẵn sàng",
                payload={"status": TASK_STATUS_SUCCESS, "word": word, "lang": lang, "exercises": result_data},
                persist=False,
            )
            return result_data

        reading_history_count = UserFlashcardHistory.objects.filter(
            user_id=user_id, word=word, lang=lang, exercise_type="reading"
        ).count()
        listening_history_count = UserFlashcardHistory.objects.filter(
            user_id=user_id, word=word, lang=lang, exercise_type="listening"
        ).count()

        if reading_history_count >= 10 or listening_history_count >= 10:
            logger.info(f"User reached 10 exercises limit for word: {word}. Resetting history.")
            UserFlashcardHistory.objects.filter(user_id=user_id, word=word, lang=lang).delete()
            reading_ex = exercises.filter(exercise_type="reading").first()
            listening_ex = exercises.filter(exercise_type="listening").first()
            if reading_ex and listening_ex:
                result_data = {
                    "reading": {
                        "id": str(reading_ex.id),
                        "content": reading_ex.content,
                        "audio_url": reading_ex.audio_url,
                    },
                    "listening": {
                        "id": str(listening_ex.id),
                        "content": listening_ex.content,
                        "audio_url": listening_ex.audio_url,
                    },
                }
                ws_notify(
                    user_id=user_id,
                    event_type="flashcard_exercises_ready",
                    title="Bài tập đã sẵn sàng",
                    payload={"status": TASK_STATUS_SUCCESS, "word": word, "lang": lang, "exercises": result_data},
                    persist=False,
                )
                return result_data

    try:
        from apps.core_shared.ai_client import get_genai_client, get_gemini_model_name

        client = get_genai_client()

        exclude_reading = [ex.content.get("question") for ex in exercises if ex.exercise_type == "reading"]
        exclude_listening = [ex.content.get("sentence") for ex in exercises if ex.exercise_type == "listening"]

        prompt = get_exercise_prompt(
            word, lang, exclude_reading=exclude_reading, exclude_listening=exclude_listening
        )

        logger.info(f"Sending prompt to Gemini: {prompt}")
        response = client.models.generate_content(
            model=get_gemini_model_name(),
            contents=prompt,
            config={
                "system_instruction": get_exercise_system_prompt(lang),
                "response_mime_type": "application/json",
            },
        )

        raw_text = response.text
        cleaned_text = clean_json_string(raw_text)
        logger.info(f"Received raw AI output: {cleaned_text}")

        parsed = json.loads(cleaned_text)

        created_exercises = {}
        for ex_type in ["reading", "listening"]:
            if ex_type in parsed:
                content = parsed[ex_type]
                audio_url = ""
                if ex_type == "listening":
                    sentence = content.get("sentence", "")
                    if sentence:
                        audio_url = call_tts_service(sentence, lang)

                exercise = FlashcardExercise.objects.create(
                    word=word,
                    lang=lang,
                    exercise_type=ex_type,
                    content=content,
                    audio_url=audio_url,
                )

                created_exercises[ex_type] = {
                    "id": str(exercise.id),
                    "content": content,
                    "audio_url": audio_url,
                }

        _clear_exercise_cache(word, lang)

        if user_id:
            ws_notify(
                user_id=user_id,
                event_type="flashcard_exercises_ready",
                title="Bài tập đã sẵn sàng",
                payload={"status": TASK_STATUS_SUCCESS, "word": word, "lang": lang, "exercises": created_exercises},
                persist=False,
            )

        return created_exercises

    except Exception as e:
        is_api_error = _is_genai_api_error(e)
        is_retryable = _is_rate_limit_error(e) if is_api_error else True
        public_error = _sanitize_error_message(e, MSG_GENERATE_EXERCISES_FAILED)
        logger.error(f"Error in generate_exercises_task: {e}")

        def _on_final_failure() -> None:
            _clear_exercise_cache(word, lang)
            if user_id:
                ws_notify(
                    user_id=user_id,
                    event_type="flashcard_exercises_failed",
                    title="Không thể tạo bài tập",
                    payload={"status": TASK_STATUS_FAILED, "word": word, "lang": lang, "error": public_error},
                    persist=False,
                )

        _retry_or_fail_task(
            self,
            e,
            is_retryable=is_retryable,
            on_final_failure=_on_final_failure,
        )


@shared_task(
    bind=True,
    max_retries=DEFAULT_TASK_MAX_RETRIES,
    default_retry_delay=DEFAULT_RETRY_DELAY_SECONDS,
    queue=AI_QUEUE_NAME,
)
def check_writing_task(
    self,
    sentence,
    target_word,
    lang,
    user_id=None,
    cost=0,
    writing_task_id=None,
    skip_decision=False,
    **kwargs,
):
    logger.info(
        f"Starting writing grammar check task for word: {target_word}, "
        f"task_id: {writing_task_id}, skip_decision: {skip_decision}"
    )

    eval_digest = _writing_eval_digest(target_word=target_word, sentence=sentence, lang=lang)
    cached_result = _get_cached_writing_eval(eval_digest)
    if cached_result is not None:
        logger.info(f"Writing evaluation cache hit for task_id={writing_task_id}")
        _mark_writing_task_success(writing_task_id, cached_result)
        if user_id:
            ws_notify(
                user_id=user_id,
                event_type="writing_check_complete",
                title="Đã kiểm tra ngữ pháp",
                payload={
                    "status": TASK_STATUS_SUCCESS,
                    "result": cached_result,
                    "sentence": sentence,
                    "target_word": target_word,
                    "task_id": str(writing_task_id) if writing_task_id else "",
                },
                persist=False,
            )
        return cached_result

    lock_acquired = _acquire_writing_eval_lock(eval_digest)
    if not lock_acquired and self.request.retries < self.max_retries:
        retry_kwargs = dict(kwargs)
        retry_kwargs.update(
            {
                "user_id": user_id,
                "cost": cost,
                "writing_task_id": writing_task_id,
                "skip_decision": skip_decision,
            }
        )
        raise self.retry(countdown=LOCK_RETRY_COUNTDOWN_SECONDS, kwargs=retry_kwargs)

    decision_failed = bool(skip_decision)
    try:
        from apps.core_shared.ai_client import get_genai_client, get_gemini_model_name
        from .decision_client import (
            FALLBACK_SOURCE,
            MAX_DECISION_ATTEMPTS,
            evaluate_writing_with_retries,
        )

        decision_eval = None
        if not skip_decision:
            try:
                decision_eval = evaluate_writing_with_retries(
                    sentence=sentence,
                    target_word=target_word,
                    max_attempts=MAX_DECISION_ATTEMPTS,
                )
                logger.info(
                    f"Decision evaluation for task_id={writing_task_id}: "
                    f"location={decision_eval.location}, latency_ms={decision_eval.latency_ms}, "
                    f"score={decision_eval.score}, weak={decision_eval.weak_criteria}"
                )
            except Exception as decision_err:
                decision_failed = True
                logger.warning(
                    f"gemini-decision-2 failed for task_id={writing_task_id}, "
                    f"falling back to generative model: {decision_err}"
                )

        if decision_eval is not None:
            result_data = decision_eval.result_data
        else:
            client = get_genai_client()
            prompt = get_writing_prompt(sentence, target_word, lang)

            response = client.models.generate_content(
                model=get_gemini_model_name(),
                contents=prompt,
                config={
                    "system_instruction": get_writing_check_system_prompt(lang),
                    "response_mime_type": "application/json",
                },
            )

            raw_text = response.text
            cleaned_text = clean_json_string(raw_text)
            logger.info(f"Writing check result: {cleaned_text}")

            result_data = _validate_writing_result(json.loads(cleaned_text))
            result_data["needs_explanation"] = False
            result_data["explanation_loaded"] = True
            result_data["evaluation_source"] = FALLBACK_SOURCE

        _set_cached_writing_eval(eval_digest, result_data)
        _mark_writing_task_success(writing_task_id, result_data)

        if user_id:
            ws_notify(
                user_id=user_id,
                event_type="writing_check_complete",
                title="Đã kiểm tra ngữ pháp",
                payload={
                    "status": TASK_STATUS_SUCCESS,
                    "result": result_data,
                    "sentence": sentence,
                    "target_word": target_word,
                    "task_id": str(writing_task_id) if writing_task_id else "",
                },
                persist=False,
            )
        return result_data

    except Exception as e:
        is_api_error = _is_genai_api_error(e)
        is_retryable = _is_rate_limit_error(e) if is_api_error else True
        error_detail = str(e)
        public_error = _sanitize_error_message(e, MSG_WRITING_CHECK_FAILED)
        logger.error(f"Error in check_writing_task: {error_detail}")

        retry_kwargs = dict(kwargs)
        retry_kwargs.update(
            {
                "user_id": user_id,
                "cost": cost,
                "writing_task_id": writing_task_id,
                "skip_decision": decision_failed,
            }
        )

        def _on_final_failure() -> None:
            handle_task_failure(
                writing_task_id,
                user_id,
                lang,
                cost,
                error_detail,
                user_error_msg=public_error,
            )
            if user_id:
                ws_notify(
                    user_id=user_id,
                    event_type="writing_check_failed",
                    title="Lỗi kiểm tra câu",
                    payload={
                        "status": TASK_STATUS_FAILED,
                        "error": public_error,
                        "task_id": str(writing_task_id) if writing_task_id else "",
                    },
                    persist=False,
                )

        _retry_or_fail_task(
            self,
            e,
            is_retryable=is_retryable,
            on_final_failure=_on_final_failure,
            retry_kwargs=retry_kwargs,
        )
    finally:
        if lock_acquired:
            _release_writing_eval_lock(eval_digest)


@shared_task(
    bind=True,
    max_retries=DEFAULT_TASK_MAX_RETRIES,
    default_retry_delay=DEFAULT_RETRY_DELAY_SECONDS,
    queue=AI_QUEUE_NAME,
)
def check_general_writing_task(self, sentence, lang, user_id=None, cost=0, writing_task_id=None, **kwargs):
    logger.info(f"Starting general writing check task for user: {user_id}, task_id: {writing_task_id}")

    try:
        from apps.core_shared.ai_client import get_genai_client, get_gemini_model_name

        client = get_genai_client()
        lang_name = "tiếng Trung"
        system_instruction = f"""Bạn là một trợ lý AI giáo dục chấm bài viết của học sinh bằng {lang_name}.
Nhiệm vụ của bạn là kiểm tra xem đoạn văn/câu do học sinh tự viết có viết đúng ngữ pháp hay không, đánh giá từ vựng, ngữ pháp và sự mạch lạc.
Bạn phải trả về một đối tượng JSON hợp lệ duy nhất có cấu trúc sau, không kèm bất kỳ giải thích nào khác ngoài JSON:

{{
  "score": 85, // Điểm số từ 0 đến 100
  "is_correct": true, // true nếu đúng ngữ pháp hoàn toàn hoặc chỉ có lỗi cực nhỏ, false nếu sai ngữ pháp nghiêm trọng
  "feedback": "Nhận xét chi tiết bằng tiếng Việt về đoạn văn viết của học sinh, chỉ ra các lỗi sai ngữ pháp, từ vựng hoặc cách diễn đạt nếu có.",
  "suggestion": "Đoạn văn gợi ý viết lại chuẩn xác và tự nhiên hơn."
}}
"""
        prompt = f"Ngôn ngữ: '{lang_name}'. Bài viết của học sinh: '{sentence}'."

        response = client.models.generate_content(
            model=get_gemini_model_name(),
            contents=prompt,
            config={
                "system_instruction": system_instruction,
                "response_mime_type": "application/json",
            },
        )

        raw_text = response.text
        cleaned_text = clean_json_string(raw_text)
        logger.info(f"General writing check result: {cleaned_text}")

        result_data = _validate_writing_result(json.loads(cleaned_text))
        _mark_writing_task_success(writing_task_id, result_data)

        if user_id:
            ws_notify(
                user_id=user_id,
                event_type="general_writing_check_complete",
                title="Đã chấm điểm bài viết",
                payload={
                    "status": TASK_STATUS_SUCCESS,
                    "result": result_data,
                    "sentence": sentence,
                    "task_id": str(writing_task_id) if writing_task_id else "",
                },
                persist=False,
            )
        return result_data

    except Exception as e:
        is_api_error = _is_genai_api_error(e)
        is_retryable = _is_rate_limit_error(e) if is_api_error else True
        error_detail = str(e)
        public_error = _sanitize_error_message(e, MSG_GENERAL_WRITING_FAILED)
        logger.error(f"Error in check_general_writing_task: {error_detail}")

        def _on_final_failure() -> None:
            handle_task_failure(
                writing_task_id,
                user_id,
                lang,
                cost,
                error_detail,
                user_error_msg=public_error,
            )
            if user_id:
                ws_notify(
                    user_id=user_id,
                    event_type="general_writing_check_failed",
                    title="Lỗi chấm điểm bài viết",
                    payload={
                        "status": TASK_STATUS_FAILED,
                        "error": public_error,
                        "task_id": str(writing_task_id) if writing_task_id else "",
                    },
                    persist=False,
                )

        _retry_or_fail_task(
            self,
            e,
            is_retryable=is_retryable,
            on_final_failure=_on_final_failure,
        )
