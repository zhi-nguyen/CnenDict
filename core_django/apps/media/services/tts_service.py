import asyncio
import hashlib
import logging
import os
import re
from typing import Optional, Tuple

import edge_tts
from google.cloud import storage

logger = logging.getLogger(__name__)

TTS_CACHE_DIR = os.environ.get("TTS_CACHE_DIR", os.path.join("/app", "media", "tts_cache"))
DEFAULT_ZH_VOICE = os.environ.get("DEFAULT_ZH_VOICE", "zh-CN-XiaoxiaoNeural")
DEFAULT_EN_VOICE = os.environ.get("DEFAULT_EN_VOICE", "en-US-AriaNeural")
GS_BUCKET_NAME = os.environ.get("GS_BUCKET_NAME", "")

VOICE_MAPPING = {
    "zh": {
        "female": "zh-CN-XiaoxiaoNeural",
        "male": "zh-CN-YunxiNeural",
    },
    "en": {
        "female": "en-US-AriaNeural",
        "male": "en-US-GuyNeural",
    },
}

_gcs_bucket = None
_gcs_initialized = False


def get_gcs_bucket():
    """Return a lazily initialized GCS bucket instance, or None when unconfigured."""
    global _gcs_bucket, _gcs_initialized
    if _gcs_initialized:
        return _gcs_bucket

    _gcs_initialized = True
    creds_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
    bucket_name = os.environ.get("GS_BUCKET_NAME", GS_BUCKET_NAME)
    if not bucket_name or not creds_path or not os.path.exists(creds_path):
        logger.warning("GCS credentials or GS_BUCKET_NAME not configured. TTS cloud caching disabled.")
        return None

    try:
        client = storage.Client()
        _gcs_bucket = client.bucket(bucket_name)
    except Exception as exc:
        logger.error(f"Failed to initialize GCS client for TTS: {exc}")
        _gcs_bucket = None
    return _gcs_bucket


def resolve_voice(lang: str = "zh", voice: Optional[str] = None) -> str:
    if voice and voice.strip():
        return voice.strip()
    if (lang or "zh").lower() == "en":
        return DEFAULT_EN_VOICE
    return DEFAULT_ZH_VOICE


def generate_text_cache_key(text: str, voice: str) -> str:
    clean_text = text.strip()
    if not re.search(r"[\u4e00-\u9fa5]", clean_text):
        clean_text = clean_text.lower()
    return hashlib.md5(f"{clean_text}_{voice}".encode("utf-8")).hexdigest()


def _upload_to_gcs(local_path: str, blob_name: str) -> None:
    bucket = get_gcs_bucket()
    if not bucket:
        return
    try:
        blob = bucket.blob(blob_name)
        blob.upload_from_filename(local_path)
        logger.info(f"Uploaded TTS cache file to GCS: {blob_name}")
    except Exception as exc:
        logger.error(f"Failed uploading {blob_name} to GCS: {exc}")


async def _synthesize_edge_tts(text: str, voice: str, output_path: str) -> None:
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(output_path)


def synthesize_tts_file(
    text: str,
    lang: str = "zh",
    voice: Optional[str] = None,
    upload_to_gcs: bool = True,
) -> Tuple[str, str]:
    """
    Generate (or fetch from local/GCS cache) an MP3 file for the given text.

    Returns:
        (local_file_path, filename)
    """
    clean_text = (text or "").strip()
    if not clean_text:
        raise ValueError("Text cannot be empty")

    target_voice = resolve_voice(lang=lang, voice=voice)
    cache_key = generate_text_cache_key(clean_text, target_voice)
    filename = f"{cache_key}.mp3"
    os.makedirs(TTS_CACHE_DIR, exist_ok=True)
    local_path = os.path.join(TTS_CACHE_DIR, filename)
    blob_name = f"tts/{filename}"

    if os.path.exists(local_path):
        return local_path, filename

    bucket = get_gcs_bucket()
    if bucket:
        try:
            blob = bucket.blob(blob_name)
            if blob.exists():
                blob.download_to_filename(local_path)
                return local_path, filename
        except Exception as exc:
            logger.error(f"Failed checking/downloading TTS blob {blob_name}: {exc}")

    asyncio.run(_synthesize_edge_tts(clean_text, target_voice, local_path))

    if upload_to_gcs and bucket:
        _upload_to_gcs(local_path, blob_name)

    return local_path, filename


def synthesize_tts_bytes(
    text: str,
    lang: str = "zh",
    voice: Optional[str] = None,
) -> bytes:
    """Return raw MP3 bytes for the given text using the shared TTS cache."""
    local_path, _ = synthesize_tts_file(text=text, lang=lang, voice=voice)
    with open(local_path, "rb") as audio_file:
        return audio_file.read()
