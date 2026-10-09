import io
import json
import logging
import os
import shutil
from typing import Dict, Optional
from uuid import uuid4

from google import genai
from google.cloud import storage
from google.genai import types
from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger(__name__)

IMAGE_CACHE_DIR = os.environ.get("IMAGE_CACHE_DIR", os.path.join("/app", "media", "image_cache"))
MOCK_IMAGE_PATH = os.path.join(IMAGE_CACHE_DIR, "mock_sample.png")
MAX_COMMUNITY_IMAGE_BYTES = 5 * 1024 * 1024
ALLOWED_COMMUNITY_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
COMMUNITY_IMAGE_MAX_DIM = 1080
COMMUNITY_IMAGE_WEBP_QUALITY = 85

_genai_client = None
_gcs_bucket = None
_gcs_initialized = False


def _is_debug_mode() -> bool:
    return os.environ.get("DJANGO_DEBUG", "False").lower() in ("true", "1", "t")


def _get_project_id() -> Optional[str]:
    env_project = os.environ.get("GOOGLE_CLOUD_PROJECT")
    if env_project:
        return env_project
    key_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
    if key_path and os.path.exists(key_path):
        try:
            with open(key_path, "r", encoding="utf-8") as cred_file:
                return json.load(cred_file).get("project_id")
        except Exception as exc:
            logger.error(f"Failed reading project_id from credentials file: {exc}")
    return None


def _get_genai_client():
    global _genai_client
    if _genai_client is not None:
        return _genai_client

    project_id = _get_project_id()
    if not project_id:
        logger.warning("Vertex AI Imagen client unavailable: GOOGLE_CLOUD_PROJECT not set.")
        return None

    location = os.environ.get("IMAGEN_LOCATION", "")
    if not location:
        logger.warning("Vertex AI Imagen client unavailable: IMAGEN_LOCATION not set.")
        return None
    try:
        _genai_client = genai.Client(vertexai=True, project=project_id, location=location)
    except Exception as exc:
        logger.error(f"Failed to initialize Imagen GenAI client: {exc}")
        return None
    return _genai_client


def get_gcs_bucket():
    """Return lazily initialized GCS bucket for images, or None when unconfigured."""
    global _gcs_bucket, _gcs_initialized
    if _gcs_initialized:
        return _gcs_bucket

    _gcs_initialized = True
    bucket_name = os.environ.get("GS_BUCKET_NAME", "")
    key_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
    if not bucket_name or not key_path or not os.path.exists(key_path):
        logger.warning("GCS credentials or GS_BUCKET_NAME not configured for image service.")
        return None

    try:
        client = storage.Client()
        _gcs_bucket = client.bucket(bucket_name)
    except Exception as exc:
        logger.error(f"Failed to initialize GCS bucket for images: {exc}")
        _gcs_bucket = None
    return _gcs_bucket


def _ensure_mock_placeholder() -> str:
    os.makedirs(IMAGE_CACHE_DIR, exist_ok=True)
    if os.path.exists(MOCK_IMAGE_PATH):
        return MOCK_IMAGE_PATH

    img = Image.new("RGB", (512, 512), color=(240, 240, 245))
    draw = ImageDraw.Draw(img)
    for i in range(0, 512, 32):
        draw.line([(i, 0), (i, 512)], fill=(220, 220, 230), width=1)
        draw.line([(0, i), (512, i)], fill=(220, 220, 230), width=1)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 36)
        font_sm = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 16)
    except OSError:
        font = ImageFont.load_default()
        font_sm = font
    draw.text((256, 220), "MOCK IMAGE", fill=(100, 100, 120), font=font, anchor="mm")
    draw.text((256, 270), "Debug Mode · No API Cost", fill=(150, 150, 170), font=font_sm, anchor="mm")
    draw.rectangle([(4, 4), (507, 507)], outline=(180, 180, 200), width=2)
    img.save(MOCK_IMAGE_PATH, "PNG")
    return MOCK_IMAGE_PATH


def generate_image(word_id: str, lang: str, prompt: str) -> str:
    """
    Generate an image via Vertex AI Imagen (or mock placeholder in DEBUG mode)
    and upload it to GCS. Returns the public image URL.
    """
    if not word_id or not lang or not prompt:
        raise ValueError("Missing required parameters: word_id, lang, prompt")

    bucket = get_gcs_bucket()
    if not bucket:
        raise RuntimeError("GCS bucket is not configured or authenticated")

    os.makedirs(IMAGE_CACHE_DIR, exist_ok=True)
    filename = f"{word_id}.png"
    local_path = os.path.join(IMAGE_CACHE_DIR, filename)
    blob_name = f"images/{lang}/{filename}"

    try:
        if _is_debug_mode():
            shutil.copy(_ensure_mock_placeholder(), local_path)
        else:
            client = _get_genai_client()
            if not client:
                raise RuntimeError("Google GenAI Imagen client is not initialized")
            imagen_model = os.environ.get("IMAGEN_MODEL_NAME", "")
            if not imagen_model:
                raise RuntimeError("IMAGEN_MODEL_NAME environment variable must be set for image generation")
            try:
                response = client.models.generate_images(
                    model=imagen_model,
                    prompt=prompt,
                    config=types.GenerateImagesConfig(
                        number_of_images=1,
                        aspect_ratio="1:1",
                        output_mime_type="image/png",
                    ),
                )
                if not response or not response.generated_images:
                    raise RuntimeError("Imagen returned no images")
                image_bytes = response.generated_images[0].image.image_bytes
                with open(local_path, "wb") as output_file:
                    output_file.write(image_bytes)
            except Exception as exc:
                logger.warning(f"Imagen generation failed ({exc}); falling back to mock placeholder.")
                shutil.copy(_ensure_mock_placeholder(), local_path)

        blob = bucket.blob(blob_name)
        blob.upload_from_filename(local_path)
        return blob.public_url
    finally:
        if os.path.exists(local_path):
            try:
                os.remove(local_path)
            except OSError:
                pass


def delete_image(word_id: str, lang: str) -> bool:
    """Delete an image blob from GCS if present. Returns True if deleted, False if absent."""
    if not word_id or not lang:
        raise ValueError("Missing required parameters: word_id, lang")

    bucket = get_gcs_bucket()
    if not bucket:
        raise RuntimeError("GCS bucket is not configured or authenticated")

    blob_name = f"images/{lang}/{word_id}.png"
    blob = bucket.blob(blob_name)
    if blob.exists():
        blob.delete()
        return True
    return False


def process_and_upload_community_image(
    file_bytes: bytes,
    content_type: str,
    user_id: str,
) -> Dict[str, str]:
    """Validate, convert to WebP, resize, and upload a temporary community post image."""
    if content_type not in ALLOWED_COMMUNITY_IMAGE_TYPES:
        raise ValueError(f"Định dạng không hỗ trợ: {content_type}")
    if len(file_bytes) > MAX_COMMUNITY_IMAGE_BYTES:
        raise ValueError("Kích thước tệp vượt quá 5MB")

    with Image.open(io.BytesIO(file_bytes)) as img:
        rgb_img = img.convert("RGB")
        rgb_img.thumbnail((COMMUNITY_IMAGE_MAX_DIM, COMMUNITY_IMAGE_MAX_DIM), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        rgb_img.save(buffer, format="WEBP", quality=COMMUNITY_IMAGE_WEBP_QUALITY)
        webp_bytes = buffer.getvalue()

    file_id = uuid4().hex
    temp_blob_name = f"community/temp/{user_id}/{file_id}.webp"

    bucket = get_gcs_bucket()
    if not bucket:
        if _is_debug_mode():
            os.makedirs(IMAGE_CACHE_DIR, exist_ok=True)
            filename = f"community_temp_{file_id}.webp"
            local_path = os.path.join(IMAGE_CACHE_DIR, filename)
            with open(local_path, "wb") as out_file:
                out_file.write(webp_bytes)
            return {
                "image_url": f"/media/image_cache/{filename}",
                "temp_path": temp_blob_name,
            }
        raise RuntimeError("GCS bucket is not configured or authenticated")

    blob = bucket.blob(temp_blob_name)
    blob.upload_from_string(webp_bytes, content_type="image/webp")
    return {
        "image_url": blob.public_url,
        "temp_path": temp_blob_name,
    }
