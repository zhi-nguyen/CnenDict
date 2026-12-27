"""Service helpers for on-demand generative writing explanations."""

import json
import logging
from typing import Dict, List, Optional

from .prompts import (
    get_writing_explanation_prompt,
    get_writing_explanation_system_prompt,
)

logger = logging.getLogger(__name__)


def _clean_json_fence(raw_text: str) -> str:
    text = (raw_text or "").strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


def generate_writing_explanation(
    sentence: str,
    target_word: str,
    lang: str = "zh",
    weak_criteria: Optional[List[str]] = None,
) -> Dict[str, str]:
    """Call the generative Gemini model to explain writing errors and suggest a fix."""
    from apps.core_shared.ai_client import get_genai_client, get_gemini_model_name

    client = get_genai_client()
    prompt = get_writing_explanation_prompt(
        sentence=sentence,
        target_word=target_word,
        lang=lang,
        weak_criteria=weak_criteria,
    )
    response = client.models.generate_content(
        model=get_gemini_model_name(),
        contents=prompt,
        config={
            "system_instruction": get_writing_explanation_system_prompt(lang),
            "response_mime_type": "application/json",
        },
    )
    cleaned = _clean_json_fence(response.text)
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Gemini explanation response is not a JSON object")

    return {
        "feedback": str(parsed.get("feedback", "")).strip(),
        "suggestion": str(parsed.get("suggestion", "")).strip(),
    }
