import os
import time
import tempfile
import uuid
import logging
import traceback
from contextlib import asynccontextmanager
from fastapi import FastAPI, UploadFile, File, Form, BackgroundTasks, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

from inference_pipeline import ChinesePronunciationScorer

scorer = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Lifespan event to load the ML models exactly ONCE when the server starts.
    """
    global scorer
    print("🚀 Starting Chinese AI Service...")
    try:
        scorer = ChinesePronunciationScorer()
        print("✅ ChinesePronunciationScorer globally initialized.")
    except Exception as e:
        print(f"❌ Failed to initialize ChinesePronunciationScorer: {e}")
        raise e

    yield

    print("🛑 Shutting down Chinese AI Service.")
    scorer = None


_EXPOSE_API_DOCS = os.environ.get("ENABLE_API_DOCS", "").lower() in ("true", "1", "t")

app = FastAPI(
    title="Chinese AI Pronunciation Service",
    description="Microservice for Chinese Mandarin pronunciation scoring using FunASR Paraformer-zh",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if _EXPOSE_API_DOCS else None,
    redoc_url="/redoc" if _EXPOSE_API_DOCS else None,
    openapi_url="/openapi.json" if _EXPOSE_API_DOCS else None,
)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    error_id = uuid.uuid4().hex[:12]
    logger.error("[%s] Unhandled exception on %s %s: %s", error_id, request.method, request.url.path, exc, exc_info=True)
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal processing error.",
            "error_code": "internal_error",
            "error_id": error_id,
        },
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def cleanup_temp_file(file_path: str):
    """Background task to delete temporary audio files after response is sent."""
    try:
        if os.path.exists(file_path):
            os.remove(file_path)
            print(f"🗑️ Deleted temporary file: {file_path}")
    except Exception as e:
        print(f"⚠️ Failed to delete temporary file {file_path}: {e}")


@app.get("/health")
async def health_check():
    """Health check endpoint for Docker orchestration."""
    cuda_active = False
    if scorer is not None and scorer.model_loaded and scorer.model is not None:
        cuda_active = getattr(scorer.model, "device", "") == "cuda"

    return {
        "status": "healthy",
        "service": "ai_service_zh",
        "model_loaded": scorer is not None and scorer.model_loaded,
        "device": "cuda" if cuda_active else "cpu",
    }


@app.post("/api/v1/score")
async def score_endpoint(
    background_tasks: BackgroundTasks,
    audio_file: UploadFile = File(...),
    target_text: str = Form(None),
):
    """
    Dual-routing scoring endpoint:
    - If target_text is provided: Read-Aloud scoring (character-level)
    - If target_text is omitted: Free Decoding ASR
    """
    if not audio_file.filename:
        return JSONResponse(
            status_code=400,
            content={"detail": "Audio file is required.", "error_code": "invalid_audio"},
        )

    temp_dir = tempfile.gettempdir()
    file_ext = os.path.splitext(audio_file.filename)[1] or ".wav"
    temp_file_path = os.path.join(temp_dir, f"audio_zh_{uuid.uuid4().hex}{file_ext}")

    try:
        with open(temp_file_path, "wb") as f:
            content = await audio_file.read()
            f.write(content)
    except Exception as e:
        error_id = uuid.uuid4().hex[:12]
        logger.error("[%s] Failed to save audio file: %s", error_id, e, exc_info=True)
        return JSONResponse(
            status_code=500,
            content={
                "detail": "Failed to process uploaded audio file.",
                "error_code": "internal_error",
                "error_id": error_id,
            },
        )

    background_tasks.add_task(cleanup_temp_file, temp_file_path)

    if target_text and target_text.strip():
        logger.info(f"🔄 [ZH] Read-Aloud mode. Target: '{target_text}'")
        try:
            result = await run_in_threadpool(
                scorer.score_audio, temp_file_path, target_text
            )
            if "error" in result:
                code = result.get("error_code", "invalid_audio")
                http_code = 503 if code in ("oom_error", "model_error") else 400
                return JSONResponse(
                    status_code=http_code,
                    content={"detail": result["error"], "error_code": code},
                )
            return result

        except HTTPException:
            raise
        except Exception as e:
            error_id = uuid.uuid4().hex[:12]
            logger.error("[%s] [ZH] Read-Aloud scoring failed: %s\n%s", error_id, e, traceback.format_exc())
            return JSONResponse(
                status_code=500,
                content={
                    "detail": "Pronunciation scoring failed.",
                    "error_code": "model_error",
                    "error_id": error_id,
                },
            )

    else:
        logger.info("🔄 [ZH] Free Decoding mode")
        try:
            result = await run_in_threadpool(
                scorer.decode_and_score, temp_file_path
            )
            if "error" in result:
                code = result.get("error_code", "invalid_audio")
                http_code = 503 if code in ("oom_error", "model_error") else 400
                return JSONResponse(
                    status_code=http_code,
                    content={"detail": result["error"], "error_code": code},
                )
            return result

        except HTTPException:
            raise
        except Exception as e:
            error_id = uuid.uuid4().hex[:12]
            logger.error("[%s] [ZH] Free Decoding failed: %s\n%s", error_id, e, traceback.format_exc())
            return JSONResponse(
                status_code=500,
                content={
                    "detail": "Pronunciation scoring failed.",
                    "error_code": "model_error",
                    "error_id": error_id,
                },
            )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8001, reload=True)
