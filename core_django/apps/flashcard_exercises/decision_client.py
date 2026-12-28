"""Lightweight Vertex AI REST client for gemini-decision-2 writing evaluation.

Uses OAuth2 service account credentials (ADC / GOOGLE_APPLICATION_CREDENTIALS)
and httpx so the project can call the global Decisions API without upgrading
google-genai from 2.x to 3.2+.
"""

from dataclasses import dataclass
import logging
import os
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
DEFAULT_DECISION_LOCATIONS = "eu,us,global"
DEFAULT_DECISION_API_VERSION = "v1beta1"
DEFAULT_DECISION_BASE_HOST = "aiplatform.googleapis.com"
CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

MULTI_REGION_HOST_MAP: Dict[str, str] = {
    "global": "aiplatform.googleapis.com",
    "us": "aiplatform.us.rep.googleapis.com",
    "eu": "aiplatform.eu.rep.googleapis.com",
}

REQUEST_TIMEOUT_SECONDS = 10.0
MAX_DECISION_ATTEMPTS = 3
DECISION_RETRY_DELAY_SECONDS = 1.0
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


class DecisionAPIError(RuntimeError):
    """Raised when the gemini-decision-2 endpoint cannot be called or parsed."""


@dataclass(frozen=True)
class WritingDecisionEvaluation:
    score: int
    is_correct: bool
    probabilities: Dict[str, float]
    weak_criteria: List[str]
    result_data: Dict[str, Any]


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
        raise DecisionAPIError(f"Missing required environment variable: {CLOUD_PROJECT_ENV}")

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


def _get_access_token() -> str:
    global _credentials
    try:
        import google.auth
        from google.auth.transport.requests import Request
    except ImportError as exc:
        raise DecisionAPIError("google-auth is required to call gemini-decision-2") from exc

    with _credentials_lock:
        if _credentials is None:
            _credentials, _ = google.auth.default(scopes=[CLOUD_PLATFORM_SCOPE])
        if not _credentials.valid or not _credentials.token:
            _credentials.refresh(Request())
        if not _credentials.token:
            raise DecisionAPIError("Failed to obtain OAuth2 access token for Vertex AI Decisions API")
        return _credentials.token


def _build_summary_feedback(is_correct: bool, weak_criteria: List[str]) -> str:
    if is_correct:
        return DEFAULT_PASS_FEEDBACK
    issues = [CRITERION_FAILURE_MESSAGES[key] for key in weak_criteria if key in CRITERION_FAILURE_MESSAGES]
    return " ".join(issues) if issues else "Câu viết cần chỉnh sửa thêm. Nhấn \"Giải thích\" để xem chi tiết."


def score_decision_answers(
    answers: Dict[str, Any],
    model_name: str = DEFAULT_DECISION_MODEL,
) -> WritingDecisionEvaluation:
    """Convert gemini-decision-2 noul probabilities into score, gate, and user-ready result_data."""
    probabilities: Dict[str, float] = {}
    for key in CRITERION_WEIGHTS:
        entry = answers.get(key)
        if not isinstance(entry, dict) or "noul" not in entry:
            raise DecisionAPIError(f"Missing 'noul' probability for criterion '{key}'")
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

    try:
        with httpx.Client(timeout=timeout_seconds) as client:
            response = client.post(url, headers=headers, json=payload)
    except httpx.HTTPError as exc:
        raise DecisionAPIError(
            f"[{target_location}] HTTP error calling Decisions API: {exc}"
        ) from exc

    if response.status_code != 200:
        raise DecisionAPIError(
            f"[{target_location}] Decisions API returned HTTP {response.status_code}: {response.text[:300]}"
        )

    try:
        data = response.json()
    except ValueError as exc:
        raise DecisionAPIError(
            f"[{target_location}] Invalid JSON from Decisions API: {exc}"
        ) from exc

    answers: Optional[Dict[str, Any]] = data.get("answers") if isinstance(data, dict) else None
    if not isinstance(answers, dict):
        raise DecisionAPIError(
            f"[{target_location}] Decisions API response missing 'answers' object"
        )

    return score_decision_answers(answers, model_name=model)


def evaluate_writing_with_retries(
    sentence: str,
    target_word: str,
    max_attempts: int = MAX_DECISION_ATTEMPTS,
    retry_delay_seconds: float = DECISION_RETRY_DELAY_SECONDS,
    timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
) -> WritingDecisionEvaluation:
    """Retry gemini-decision-2 across configured locations before raising DecisionAPIError."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")

    _, _, locations, _, _ = _get_decision_config()
    total_attempts = max(max_attempts, len(locations))
    last_error: Optional[Exception] = None

    for attempt in range(1, total_attempts + 1):
        current_location = locations[(attempt - 1) % len(locations)]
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
                f"(location={current_location}) failed: {exc}"
            )
            next_location = (
                locations[attempt % len(locations)] if attempt < total_attempts else None
            )
            # Only sleep when retrying the exact same region pool; switch regions immediately.
            if (
                next_location is not None
                and next_location == current_location
                and retry_delay_seconds > 0
            ):
                time.sleep(retry_delay_seconds * attempt)

    assert last_error is not None
    raise last_error
