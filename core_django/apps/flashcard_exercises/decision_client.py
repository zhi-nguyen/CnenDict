"""Lightweight Vertex AI REST client for gemini-decision-2 writing evaluation.

Uses OAuth2 service account credentials (ADC / GOOGLE_APPLICATION_CREDENTIALS)
and a persistent, fork-safe httpx.Client so the project can call the global
Decisions API (with multi-region failover) without upgrading google-genai.
"""

import atexit
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import logging
import os
import random
import threading
import time
from typing import Any, Dict, List, Optional

import httpx

from .prompts import get_writing_decision_input, get_writing_decision_questions

logger = logging.getLogger(__name__)

CLOUD_PROJECT_ENV = "GOOGLE_CLOUD_PROJECT"
DECISION_MODEL_ENV = "GEMINI_DECISION_MODEL"
DECISION_LOCATION_ENV = "GEMINI_DECISION_LOCATION"
DECISION_API_VERSION_ENV = "GEMINI_DECISION_API_VERSION"
DECISION_BASE_HOST_ENV = "GEMINI_DECISION_BASE_HOST"

DEFAULT_DECISION_MODEL = "gemini-decision-2"
DEFAULT_DECISION_LOCATIONS = "global,us,eu"
DEFAULT_DECISION_API_VERSION = "v1beta1"
DEFAULT_DECISION_BASE_HOST = "aiplatform.googleapis.com"
CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

MULTI_REGION_HOST_MAP: Dict[str, str] = {
    "global": "aiplatform.googleapis.com",
    "us": "aiplatform.us.rep.googleapis.com",
    "eu": "aiplatform.eu.rep.googleapis.com",
}

REQUEST_TIMEOUT_SECONDS = 4.0
MAX_DECISION_ATTEMPTS = 3
DECISION_RETRY_DELAY_SECONDS = 0.5
MAX_DECISION_RETRY_SLEEP_SECONDS = 2.0
MAX_RETRY_AFTER_SECONDS = 60.0
JITTER_MIN_FACTOR = 0.8
JITTER_MAX_FACTOR = 1.2

HTTP_MAX_CONNECTIONS = 20
HTTP_MAX_KEEPALIVE_CONNECTIONS = 10

ERROR_BODY_LOG_LIMIT = 2000
RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
HTTP_STATUS_UNAUTHORIZED = 401
HTTP_STATUS_TOO_MANY_REQUESTS = 429

LOCATION_COOLDOWN_KEY_PREFIX = "decision_api:loc_cooldown"
RATE_LIMIT_LOCATION_COOLDOWN_SECONDS = 30
DEFAULT_LOCATION_COOLDOWN_SECONDS = 60

PASS_THRESHOLD = 0.75
FAIL_THRESHOLD = 0.30
MAX_SCORE_MISSING_TARGET = 40
TARGET_WORD_KEY = "correct_word_usage"

CRITERION_WEIGHTS: Dict[str, int] = {
    "correct_word_usage": 30,
    "no_typo": 30,
    "valid_grammar": 20,
    "is_meaningful": 20,
}

CRITERION_FAILURE_MESSAGES: Dict[str, str] = {
    "correct_word_usage": "Cách dùng từ mục tiêu chưa đúng hoặc chưa phù hợp ngữ cảnh.",
    "no_typo": "Có thể có lỗi chính tả hoặc nhầm chữ Hán (đồng âm/tự dạng gần).",
    "valid_grammar": "Cấu trúc ngữ pháp hoặc trật tự từ cần xem lại.",
    "is_meaningful": "Ý nghĩa câu chưa rõ ràng hoặc chưa tự nhiên.",
}

DEFAULT_PASS_FEEDBACK = "Câu viết chính xác, tự nhiên và sử dụng đúng từ mục tiêu!"
FALLBACK_SOURCE = "gemini-fallback"

_credentials = None
_credentials_lock = threading.Lock()

_http_client: Optional[httpx.Client] = None
_http_client_pid: Optional[int] = None
_http_client_lock = threading.Lock()


class DecisionAPIError(RuntimeError):
    """Raised when the gemini-decision-2 endpoint cannot be called or parsed."""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        retry_after: Optional[float] = None,
        location: Optional[str] = None,
        response_body: str = "",
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        self.location = location
        self.response_body = response_body
        self.retryable = retryable


@dataclass(frozen=True)
class WritingDecisionEvaluation:
    score: int
    is_correct: bool
    probabilities: Dict[str, float]
    weak_criteria: List[str]
    result_data: Dict[str, Any]
    location: str = ""
    latency_ms: float = 0.0


def _get_http_client() -> httpx.Client:
    """Return a fork-safe, persistent httpx.Client with connection pooling."""
    global _http_client, _http_client_pid
    current_pid = os.getpid()
    with _http_client_lock:
        if (
            _http_client is None
            or _http_client.is_closed
            or _http_client_pid != current_pid
        ):
            if _http_client is not None and not _http_client.is_closed and _http_client_pid == current_pid:
                _http_client.close()
            _http_client = httpx.Client(
                limits=httpx.Limits(
                    max_connections=HTTP_MAX_CONNECTIONS,
                    max_keepalive_connections=HTTP_MAX_KEEPALIVE_CONNECTIONS,
                ),
            )
            _http_client_pid = current_pid
        return _http_client


def close_http_client() -> None:
    """Close the shared httpx.Client if initialized in the current process."""
    global _http_client, _http_client_pid
    with _http_client_lock:
        if _http_client is not None and _http_client_pid == os.getpid():
            try:
                _http_client.close()
            except Exception as exc:
                logger.debug(f"Error closing Decisions API httpx.Client: {exc}")
        _http_client = None
        _http_client_pid = None


atexit.register(close_http_client)


def _get_django_cache():
    """Return Django cache backend lazily, or None if unavailable."""
    try:
        from django.core.cache import cache
        return cache
    except Exception:
        return None


def _location_cooldown_key(location: str) -> str:
    return f"{LOCATION_COOLDOWN_KEY_PREFIX}:{location}"


def _is_location_cooling_down(location: str) -> bool:
    cache = _get_django_cache()
    if cache is None:
        return False
    try:
        return bool(cache.get(_location_cooldown_key(location)))
    except Exception as exc:
        logger.debug(f"Failed reading decision location cooldown for {location}: {exc}")
        return False


def _mark_location_unhealthy(
    location: str,
    status_code: Optional[int],
    retry_after: Optional[float],
) -> None:
    cache = _get_django_cache()
    if cache is None:
        return
    if retry_after is not None and retry_after > 0:
        ttl_seconds = max(1, int(min(retry_after, MAX_RETRY_AFTER_SECONDS)))
    elif status_code == HTTP_STATUS_TOO_MANY_REQUESTS:
        ttl_seconds = RATE_LIMIT_LOCATION_COOLDOWN_SECONDS
    else:
        ttl_seconds = DEFAULT_LOCATION_COOLDOWN_SECONDS
    try:
        cache.set(_location_cooldown_key(location), True, timeout=ttl_seconds)
        logger.info(
            f"Marked decision location={location} unhealthy for {ttl_seconds}s "
            f"(status_code={status_code})"
        )
    except Exception as exc:
        logger.debug(f"Failed setting decision location cooldown for {location}: {exc}")


def _parse_retry_after(header_value: Optional[str]) -> Optional[float]:
    """Parse HTTP Retry-After header (delta-seconds or HTTP-date) into seconds."""
    if not header_value:
        return None
    raw = header_value.strip()
    if not raw:
        return None
    try:
        seconds = float(raw)
        return max(0.0, min(seconds, MAX_RETRY_AFTER_SECONDS))
    except ValueError:
        pass
    try:
        retry_dt = parsedate_to_datetime(raw)
        if retry_dt.tzinfo is None:
            retry_dt = retry_dt.replace(tzinfo=timezone.utc)
        delta = (retry_dt - datetime.now(timezone.utc)).total_seconds()
        return max(0.0, min(delta, MAX_RETRY_AFTER_SECONDS))
    except (TypeError, ValueError, OverflowError):
        return None


def _extract_error_summary(response_text: str) -> str:
    """Keep full JSON error details (e.g. quotaMetric) up to ERROR_BODY_LOG_LIMIT."""
    text = response_text.strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
        compact = json.dumps(parsed, ensure_ascii=False)
        return compact[:ERROR_BODY_LOG_LIMIT]
    except ValueError:
        return text[:ERROR_BODY_LOG_LIMIT]


def _parse_locations(raw_locations: str) -> List[str]:
    """Parse comma-separated locations while preserving order and deduplicating."""
    parsed: List[str] = []
    for item in raw_locations.split(","):
        loc = item.strip().lower()
        if loc and loc not in parsed:
            parsed.append(loc)
    return parsed or _parse_locations(DEFAULT_DECISION_LOCATIONS)


def _resolve_decision_host(location: str, configured_base_host: str) -> str:
    """Map global/multi-region location names to their Vertex AI Decisions endpoint host."""
    if location in MULTI_REGION_HOST_MAP:
        if location == "global" and configured_base_host:
            return configured_base_host
        return MULTI_REGION_HOST_MAP[location]
    return f"{location}-{configured_base_host}"


def _get_decision_config() -> tuple[str, str, List[str], str, str]:
    project_id = os.environ.get(CLOUD_PROJECT_ENV, "").strip()
    if not project_id:
        try:
            from django.conf import settings
            project_id = str(getattr(settings, CLOUD_PROJECT_ENV, "")).strip()
        except Exception:
            project_id = ""
    if not project_id:
        raise DecisionAPIError(
            f"Missing required environment variable: {CLOUD_PROJECT_ENV}",
            retryable=False,
        )

    model = os.environ.get(DECISION_MODEL_ENV, DEFAULT_DECISION_MODEL).strip() or DEFAULT_DECISION_MODEL
    raw_locations = os.environ.get(DECISION_LOCATION_ENV, DEFAULT_DECISION_LOCATIONS).strip()
    locations = _parse_locations(raw_locations or DEFAULT_DECISION_LOCATIONS)
    api_version = (
        os.environ.get(DECISION_API_VERSION_ENV, DEFAULT_DECISION_API_VERSION).strip()
        or DEFAULT_DECISION_API_VERSION
    )
    base_host = (
        os.environ.get(DECISION_BASE_HOST_ENV, DEFAULT_DECISION_BASE_HOST).strip()
        or DEFAULT_DECISION_BASE_HOST
    )
    return project_id, model, locations, api_version, base_host


def _invalidate_access_token() -> None:
    """Clear cached OAuth2 credentials so the next call re-authenticates."""
    global _credentials
    with _credentials_lock:
        _credentials = None


def _get_access_token() -> str:
    global _credentials
    try:
        import google.auth
        from google.auth.transport.requests import Request
    except ImportError as exc:
        raise DecisionAPIError(
            "google-auth is required to call gemini-decision-2",
            retryable=False,
        ) from exc

    with _credentials_lock:
        if _credentials is None:
            _credentials, _ = google.auth.default(scopes=[CLOUD_PLATFORM_SCOPE])
        if not _credentials.valid or not _credentials.token:
            _credentials.refresh(Request())
        if not _credentials.token:
            raise DecisionAPIError(
                "Failed to obtain OAuth2 access token for Vertex AI Decisions API",
                retryable=False,
            )
        return _credentials.token


def _build_summary_feedback(is_correct: bool, weak_criteria: List[str]) -> str:
    if is_correct:
        return DEFAULT_PASS_FEEDBACK
    issues = [CRITERION_FAILURE_MESSAGES[key] for key in weak_criteria if key in CRITERION_FAILURE_MESSAGES]
    return " ".join(issues) if issues else "Câu viết cần chỉnh sửa thêm. Nhấn \"Giải thích\" để xem chi tiết."


def score_decision_answers(
    answers: Dict[str, Any],
    model_name: str = DEFAULT_DECISION_MODEL,
    location: str = "",
    latency_ms: float = 0.0,
) -> WritingDecisionEvaluation:
    """Convert gemini-decision-2 noul probabilities into score, gate, and user-ready result_data."""
    probabilities: Dict[str, float] = {}
    for key in CRITERION_WEIGHTS:
        entry = answers.get(key)
        if not isinstance(entry, dict) or "noul" not in entry:
            raise DecisionAPIError(
                f"Missing 'noul' probability for criterion '{key}'",
                location=location or None,
                retryable=False,
            )
        raw_prob = float(entry["noul"])
        probabilities[key] = max(0.0, min(1.0, raw_prob))

    raw_score = sum(
        weight * probabilities[key] for key, weight in CRITERION_WEIGHTS.items()
    )
    score = round(raw_score)
    weak_criteria = [
        key for key in CRITERION_WEIGHTS if probabilities[key] < PASS_THRESHOLD
    ]

    if probabilities[TARGET_WORD_KEY] < FAIL_THRESHOLD:
        score = min(score, MAX_SCORE_MISSING_TARGET)

    is_correct = not weak_criteria
    feedback = _build_summary_feedback(is_correct=is_correct, weak_criteria=weak_criteria)

    result_data: Dict[str, Any] = {
        "score": score,
        "is_correct": is_correct,
        "feedback": feedback,
        "suggestion": "",
        "weak_criteria": weak_criteria,
        "needs_explanation": not is_correct,
        "explanation_loaded": False,
        "evaluation_source": model_name,
    }
    return WritingDecisionEvaluation(
        score=score,
        is_correct=is_correct,
        probabilities=probabilities,
        weak_criteria=weak_criteria,
        result_data=result_data,
        location=location,
        latency_ms=latency_ms,
    )


def evaluate_writing_with_decision_api(
    sentence: str,
    target_word: str,
    timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
    location: Optional[str] = None,
) -> WritingDecisionEvaluation:
    """Call gemini-decision-2 on Vertex AI and return the evaluated result."""
    project_id, model, locations, api_version, base_host = _get_decision_config()
    target_location = (location or locations[0]).strip().lower()
    host = _resolve_decision_host(target_location, base_host)
    access_token = _get_access_token()
    url = f"https://{host}/{api_version}/projects/{project_id}/locations/{target_location}/decisions"

    payload = {
        "model": model,
        "input": get_writing_decision_input(sentence=sentence, target_word=target_word),
        "questions": get_writing_decision_questions(),
    }
    headers = {
        "Authorization": f"Bearer {access_token}",
        "X-Goog-User-Project": project_id,
        "Content-Type": "application/json",
    }

    client = _get_http_client()
    start_time = time.monotonic()
    try:
        response = client.post(url, headers=headers, json=payload, timeout=timeout_seconds)
    except httpx.HTTPError as exc:
        latency_ms = round((time.monotonic() - start_time) * 1000, 1)
        raise DecisionAPIError(
            f"[{target_location}] HTTP error calling Decisions API after {latency_ms}ms: {exc}",
            location=target_location,
            retryable=True,
        ) from exc

    latency_ms = round((time.monotonic() - start_time) * 1000, 1)

    if response.status_code != 200:
        if response.status_code == HTTP_STATUS_UNAUTHORIZED:
            _invalidate_access_token()
        retry_after = _parse_retry_after(response.headers.get("Retry-After"))
        error_summary = _extract_error_summary(response.text)
        is_retryable = response.status_code in RETRYABLE_STATUS_CODES
        raise DecisionAPIError(
            f"[{target_location}] Decisions API returned HTTP {response.status_code} "
            f"(latency_ms={latency_ms}, retry_after={retry_after}): {error_summary}",
            status_code=response.status_code,
            retry_after=retry_after,
            location=target_location,
            response_body=error_summary,
            retryable=is_retryable,
        )

    try:
        data = response.json()
    except ValueError as exc:
        raise DecisionAPIError(
            f"[{target_location}] Invalid JSON from Decisions API (latency_ms={latency_ms}): {exc}",
            location=target_location,
            retryable=False,
        ) from exc

    answers: Optional[Dict[str, Any]] = data.get("answers") if isinstance(data, dict) else None
    if not isinstance(answers, dict):
        raise DecisionAPIError(
            f"[{target_location}] Decisions API response missing 'answers' object (latency_ms={latency_ms})",
            location=target_location,
            retryable=False,
        )

    evaluation = score_decision_answers(
        answers,
        model_name=model,
        location=target_location,
        latency_ms=latency_ms,
    )
    logger.info(
        f"gemini-decision-2 succeeded (location={target_location}, "
        f"latency_ms={latency_ms}, score={evaluation.score})"
    )
    return evaluation


def _compute_in_process_delay(
    attempt: int,
    retry_delay_seconds: float,
    retry_after: Optional[float],
) -> float:
    if retry_after is not None and retry_after > 0:
        return min(retry_after, MAX_DECISION_RETRY_SLEEP_SECONDS)
    base = retry_delay_seconds * (2 ** (attempt - 1))
    jittered = base * random.uniform(JITTER_MIN_FACTOR, JITTER_MAX_FACTOR)
    return min(jittered, MAX_DECISION_RETRY_SLEEP_SECONDS)


def evaluate_writing_with_retries(
    sentence: str,
    target_word: str,
    max_attempts: int = MAX_DECISION_ATTEMPTS,
    retry_delay_seconds: float = DECISION_RETRY_DELAY_SECONDS,
    timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
) -> WritingDecisionEvaluation:
    """Retry gemini-decision-2 across healthy locations before raising DecisionAPIError."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")

    _, _, locations, _, _ = _get_decision_config()
    healthy_locations = [loc for loc in locations if not _is_location_cooling_down(loc)]
    if not healthy_locations:
        raise DecisionAPIError(
            f"All Decisions API locations are temporarily in cooldown: {locations}",
            status_code=HTTP_STATUS_TOO_MANY_REQUESTS,
            retryable=True,
        )

    # Strictly honor max_attempts instead of silently expanding to len(locations).
    total_attempts = max_attempts
    last_error: Optional[DecisionAPIError] = None

    for attempt in range(1, total_attempts + 1):
        current_location = healthy_locations[(attempt - 1) % len(healthy_locations)]
        try:
            return evaluate_writing_with_decision_api(
                sentence=sentence,
                target_word=target_word,
                timeout_seconds=timeout_seconds,
                location=current_location,
            )
        except DecisionAPIError as exc:
            last_error = exc
            logger.warning(
                f"gemini-decision-2 attempt {attempt}/{total_attempts} "
                f"(location={current_location}, status_code={exc.status_code}, "
                f"retryable={exc.retryable}, retry_after={exc.retry_after}) failed: {exc}"
            )
            if not exc.retryable:
                raise

            _mark_location_unhealthy(current_location, exc.status_code, exc.retry_after)

            if attempt >= total_attempts:
                break

            next_location = healthy_locations[attempt % len(healthy_locations)]
            should_sleep = retry_delay_seconds > 0 and (
                next_location == current_location
                or exc.status_code == HTTP_STATUS_TOO_MANY_REQUESTS
            )
            if should_sleep:
                sleep_seconds = _compute_in_process_delay(
                    attempt=attempt,
                    retry_delay_seconds=retry_delay_seconds,
                    retry_after=exc.retry_after if next_location == current_location else None,
                )
                time.sleep(sleep_seconds)

    if last_error is not None:
        raise last_error
    raise DecisionAPIError("gemini-decision-2 failed without recording an error", retryable=False)
