"""
Text-to-Speech handler and utilities for AI Chat.
Contains Edge-TTS voice presets and text sanitization helpers.
"""

import logging
import os
import re
from typing import Dict

logger = logging.getLogger(__name__)

DEFAULT_VOICE_ENV = "DEFAULT_ZH_VOICE"
DEFAULT_EMOTION = "neutral"
DEFAULT_LANGUAGE = "zh"

def _sanitize_text_for_audio(text: str, learning_language: str = DEFAULT_LANGUAGE) -> str:
    """
    Sanitize text for speech synthesis:
    1. Replace ellipses with commas to add natural pauses.
    2. For Chinese (zh), strip out Latin/Vietnamese words so the TTS engine only reads Chinese characters.
    """
    if not text:
        return ""
    
    # Replace triple dots or ellipsis characters with a comma for better voice rhythm
    cleaned_text = re.sub(r'(\.{2,}|…+)', '，', text)
    
    if learning_language == "zh":
        # Match one or more Latin/Vietnamese words (with common diacritics), optionally separated by spaces/hyphens
        latin_vi_pattern = r'[a-zA-ZáàảãạâấầẩẫậăắằẳẵặéèẻẽẹêếềểễệíìỉĩịóòỏõọôốồổỗộơớờởỡợúùủũụưứừửữựýỳỷỹỵđĐ]+(?:\s+[a-zA-ZáàảãạâấầẩẫậăắằẳẵặéèẻẽẹêếềểễệíìỉĩịóòỏõọôốồổỗộơớờởỡợúùủũụưứừửữựýỳỷỹỵđĐ]+)*'
        
        # Remove quoted Latin/Vietnamese strings: e.g. "xin chào" or “xin chào”
        cleaned_text = re.sub(r'["“\'‘]' + latin_vi_pattern + r'["”\'’]', '', cleaned_text)
        
        # Remove unquoted Latin/Vietnamese words
        cleaned_text = re.sub(latin_vi_pattern, '', cleaned_text)
        
        # Clean up empty quotes and extra spaces
        cleaned_text = re.sub(r'“”|""|\'\'|‘’', '', cleaned_text)
        cleaned_text = re.sub(r'\s+', ' ', cleaned_text).strip()
        
    return cleaned_text


DEFAULT_ZH_VOICE = os.environ.get(DEFAULT_VOICE_ENV, "").strip()

VOICE_PRESET_PROSODY: Dict[str, Dict[str, str]] = {
    "neutral": {"rate": "+0%", "volume": "+0%"},
    "happy": {"rate": "+10%", "volume": "+10%"},
    "excited": {"rate": "+15%", "volume": "+20%"},
    "cheerful": {"rate": "+10%", "volume": "+10%"},
    "strict": {"rate": "-5%", "volume": "+10%"},
    "concerned": {"rate": "-5%", "volume": "-15%"},
    "sulking": {"rate": "-10%", "volume": "-10%"},
    "angry": {"rate": "+20%", "volume": "+25%"},
}

VOICE_PRESETS: Dict[str, Dict[str, str]] = {
    emotion: {"voice": DEFAULT_ZH_VOICE, **prosody}
    for emotion, prosody in VOICE_PRESET_PROSODY.items()
}


def get_voice_presets(learning_language: str = DEFAULT_LANGUAGE) -> Dict[str, Dict[str, str]]:
    """Return Chinese Edge-TTS voice presets resolved from the current environment."""
    voice = os.environ.get(DEFAULT_VOICE_ENV, DEFAULT_ZH_VOICE).strip()
    return {
        emotion: {"voice": voice, **prosody}
        for emotion, prosody in VOICE_PRESET_PROSODY.items()
    }


def resolve_voice_preset(emotion: str, learning_language: str = DEFAULT_LANGUAGE) -> Dict[str, str]:
    """Return a validated voice preset for the requested emotion."""
    presets = get_voice_presets(learning_language)
    preset = presets.get(emotion, presets[DEFAULT_EMOTION])
    if not preset["voice"]:
        raise ValueError(f"Missing required environment variable: {DEFAULT_VOICE_ENV}")
    return preset

