"""In-process AI chat turn runner executed by Celery queue_ai workers.

Replaces the standalone ai_chat_service Redis listener and removes raw Celery
protocol RPUSH hacks by calling Django ORM and Celery APIs directly.
"""

import asyncio
from contextlib import suppress
import json
import logging
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional

import edge_tts
import json_repair
from google.genai import types

from core_project.ws_utils import get_redis_client
from .ai_agent import ChineseTutorAgent
from .parser import StreamTutorParser
from .prompts import MAX_HISTORY_TURNS, get_system_instruction
from .tts_handler import _sanitize_text_for_audio, resolve_voice_preset

logger = logging.getLogger(__name__)

HISTORY_TTL_SECONDS = 30 * 24 * 60 * 60
MAX_ACTIVE_HISTORY_MESSAGES = 20
AUDIO_CHUNK_BYTES = 4096
EDGE_TTS_AUDIO_CHUNK_TYPE = "audio"
DEFAULT_LEARNING_LANGUAGE = "zh"
NON_CHINESE_RETRY_TEMPERATURE = 0.5
EVENT_AI_CHAT_CHUNK = "ai_chat_chunk"
EVENT_AUDIO_SENTENCE_START = "audio_sentence_start"
EVENT_AUDIO_SENTENCE_END = "audio_sentence_end"


def _has_chinese_chars(text: str) -> bool:
    """Return True if text contains at least one CJK unified ideograph."""
    return bool(text) and any("\u4e00" <= ch <= "\u9fff" for ch in text)

ZH_WUXIA_MAPPING = {
    "Sư huynh": "师兄",
    "Sư tỷ": "师姐",
    "Đệ đệ": "师弟",
    "Sư đệ": "师弟",
    "Muội muội": "妹妹",
    "Sư muội": "师妹",
    "Tỷ tỷ": "姐姐",
    "Đồng môn": "同门",
    "Đệ tử": "徒儿",
    "Sư phụ": "为师",
    "Nữ Sư Phụ": "为师",
}

VI_WUXIA_MAPPING = {
    "师兄": "Sư huynh",
    "师姐": "Sư tỷ",
    "师弟": "Đệ đệ",
    "师妹": "Muội muội",
    "妹妹": "Muội muội",
    "姐姐": "Tỷ tỷ",
    "同门": "Đồng môn",
    "徒儿": "Đệ tử",
    "为师": "Sư phụ",
}


def _publish_json(redis_client, user_id: str, msg_type: str, payload: Dict[str, Any]) -> None:
    message = {
        "id": str(uuid.uuid4()),
        "user_id": str(user_id),
        "type": msg_type,
        "payload": payload,
    }
    redis_client.publish("ws:notifications", json.dumps(message, ensure_ascii=False))


def _resolve_honorifics(
    context_setting: str,
    user_honorific: str,
    agent_self_ref: str,
) -> tuple[str, str, str, str]:
    if context_setting == "wuxia":
        if user_honorific in ZH_WUXIA_MAPPING:
            user_honorific_zh = ZH_WUXIA_MAPPING[user_honorific]
            user_honorific_vi = user_honorific
        else:
            user_honorific_zh = user_honorific
            user_honorific_vi = VI_WUXIA_MAPPING.get(user_honorific, user_honorific)

        if agent_self_ref in ZH_WUXIA_MAPPING:
            agent_self_ref_zh = ZH_WUXIA_MAPPING[agent_self_ref]
            agent_self_ref_vi = agent_self_ref
        else:
            agent_self_ref_zh = agent_self_ref
            agent_self_ref_vi = VI_WUXIA_MAPPING.get(agent_self_ref, agent_self_ref)
        return user_honorific_zh, agent_self_ref_zh, user_honorific_vi, agent_self_ref_vi

    user_honorific_zh = "您" if user_honorific in ("Cô", "Thầy") else "你"
    agent_self_ref_zh = "老师" if agent_self_ref == "Cô" else "我"
    return user_honorific_zh, agent_self_ref_zh, user_honorific, agent_self_ref


async def _stream_sentence_audio(
    redis_client,
    audio_channel: str,
    sentence: str,
    emotion: str,
    learning_language: str,
) -> None:
    tts_text = _sanitize_text_for_audio(sentence, learning_language)
    if not tts_text:
        return
    if not _has_chinese_chars(tts_text):
        return

    preset = resolve_voice_preset(emotion, learning_language)
    communicate = edge_tts.Communicate(
        text=tts_text,
        voice=preset["voice"],
        rate=preset["rate"],
        volume=preset["volume"],
    )
    async for chunk in communicate.stream():
        if chunk.get("type") != EDGE_TTS_AUDIO_CHUNK_TYPE:
            continue
        audio_bytes = chunk.get("data")
        if not audio_bytes:
            continue
        for idx in range(0, len(audio_bytes), AUDIO_CHUNK_BYTES):
            await asyncio.to_thread(
                redis_client.publish,
                audio_channel,
                audio_bytes[idx:idx + AUDIO_CHUNK_BYTES],
            )


async def _tts_worker(
    tts_queue: "asyncio.Queue[Optional[tuple[str, str]]]",
    redis_client,
    user_id_str: str,
    persona_id: Optional[str],
    audio_channel: str,
    learning_language: str,
) -> None:
    while True:
        job = await tts_queue.get()
        if job is None:
            tts_queue.task_done()
            break

        sentence, chunk_emotion = job
        was_cancelled = False
        try:
            await asyncio.to_thread(
                _publish_json,
                redis_client,
                user_id_str,
                EVENT_AUDIO_SENTENCE_START,
                {"text": sentence, "persona_id": persona_id},
            )
            await _stream_sentence_audio(
                redis_client=redis_client,
                audio_channel=audio_channel,
                sentence=sentence,
                emotion=chunk_emotion,
                learning_language=learning_language,
            )
        except asyncio.CancelledError:
            was_cancelled = True
            raise
        except Exception as tts_err:
            logger.error(f"Edge-TTS failed for sentence '{sentence}': {tts_err}")
        finally:
            if not was_cancelled:
                await asyncio.to_thread(
                    _publish_json,
                    redis_client,
                    user_id_str,
                    EVENT_AUDIO_SENTENCE_END,
                    {"text": sentence, "persona_id": persona_id},
                )
            tts_queue.task_done()


async def _run_streaming_turn_with_tts(
    agent: ChineseTutorAgent,
    contents: List[types.Content],
    gen_config: types.GenerateContentConfig,
    parser: StreamTutorParser,
    redis_client,
    user_id_str: str,
    persona_id: Optional[str],
    audio_channel: str,
    learning_language: str,
) -> tuple[str, Any]:
    tts_queue: asyncio.Queue[Optional[tuple[str, str]]] = asyncio.Queue()
    worker_task = asyncio.create_task(
        _tts_worker(
            tts_queue=tts_queue,
            redis_client=redis_client,
            user_id_str=user_id_str,
            persona_id=persona_id,
            audio_channel=audio_channel,
            learning_language=learning_language,
        )
    )

    async def _on_chunk(chunk_text: str) -> None:
        for sentence, chunk_emotion in parser.feed(chunk_text):
            if not _has_chinese_chars(sentence):
                logger.warning(f"Skipping non-Chinese streamed chunk: {sentence[:80]!r}")
                continue
            await asyncio.to_thread(
                _publish_json,
                redis_client,
                user_id_str,
                EVENT_AI_CHAT_CHUNK,
                {
                    "text": sentence,
                    "emotion": chunk_emotion,
                    "is_final": False,
                    "persona_id": persona_id,
                },
            )
            tts_queue.put_nowait((sentence, chunk_emotion))

    try:
        full_response_text, usage = await _stream_gemini_response(
            agent, contents, gen_config, _on_chunk
        )
        tts_queue.put_nowait(None)
        await tts_queue.join()
        await worker_task
        return full_response_text, usage
    except BaseException:
        worker_task.cancel()
        with suppress(asyncio.CancelledError):
            await worker_task
        raise


def _decode_redis_messages(raw_items: List[Any]) -> List[Dict[str, Any]]:
    messages: List[Dict[str, Any]] = []
    for item in raw_items:
        if not item:
            continue
        if isinstance(item, bytes):
            item = item.decode("utf-8")
        try:
            messages.append(json.loads(item))
        except (json.JSONDecodeError, TypeError):
            continue
    return messages


def _persist_overflow_messages(user_id: str, persona_id: Optional[str], messages: List[Dict[str, Any]]) -> None:
    if not messages:
        return
    from django.contrib.auth import get_user_model
    from apps.xiaoyue_chat.models import ChatMessage

    user = get_user_model().objects.filter(id=user_id).first()
    if not user:
        return

    rows = []
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        if role == "assistant":
            try:
                parsed = json.loads(content)
                if isinstance(parsed, dict):
                    content = parsed.get("target_text", content)
            except (json.JSONDecodeError, TypeError):
                pass
        rows.append(ChatMessage(user=user, persona_id=persona_id, role=role, content=content))

    if rows:
        ChatMessage.objects.bulk_create(rows)


def _trim_history_and_persist(redis_client, history_key: str, user_id: str, persona_id: Optional[str]) -> None:
    current_len = redis_client.llen(history_key)
    if current_len <= MAX_ACTIVE_HISTORY_MESSAGES:
        return
    overflow_count = current_len - MAX_ACTIVE_HISTORY_MESSAGES
    popped = [redis_client.lpop(history_key) for _ in range(overflow_count)]
    _persist_overflow_messages(user_id, persona_id, _decode_redis_messages(popped))


def _append_history(redis_client, history_key: str, message: Dict[str, Any]) -> None:
    redis_client.rpush(history_key, json.dumps(message, ensure_ascii=False))
    redis_client.expire(history_key, HISTORY_TTL_SECONDS)


async def _stream_gemini_response(
    agent: ChineseTutorAgent,
    history: List[types.Content],
    config: types.GenerateContentConfig,
    on_chunk: Callable[[str], Awaitable[None]],
):
    stream = await agent.client.aio.models.generate_content_stream(
        model=agent.model_name,
        contents=history,
        config=config,
    )
    usage = None
    full_text = ""
    async for chunk in stream:
        chunk_text = chunk.text or ""
        full_text += chunk_text
        if chunk.usage_metadata:
            usage = chunk.usage_metadata
        await on_chunk(chunk_text)
    return full_text, usage


def execute_chat_turn(
    user_id: str,
    user_text: str,
    persona: Dict[str, Any],
    emotion: Dict[str, Any],
    persona_id: Optional[str] = None,
    past_context: str = "",
) -> Dict[str, Any]:
    """Run one complete AI chat turn: stream text, synthesize MP3 chunks, update state, dispatch EXP."""
    redis_client = get_redis_client()
    user_id_str = str(user_id)
    history_key = f"chat:history:{user_id_str}:{persona_id}" if persona_id else f"chat:history:{user_id_str}"
    emotion_key = f"chat:emotion:{user_id_str}:{persona_id}" if persona_id else f"chat:emotion:{user_id_str}"
    audio_channel = f"ws:audio:{user_id_str}"

    context_setting = persona.get("context_setting", "wuxia")
    learning_language = DEFAULT_LEARNING_LANGUAGE
    relation_type = persona.get("relation_type") or persona.get("relation_choice") or "default"
    joy_current = float(emotion.get("joy", 0.5))
    sad_current = float(emotion.get("sad", 0.1))
    joy_decay_rate = float(persona.get("joy_decay_rate", 0.4))
    sad_decay_rate = float(persona.get("sad_decay_rate", 0.6))

    user_honorific_zh, agent_self_ref_zh, user_honorific_vi, agent_self_ref_vi = _resolve_honorifics(
        context_setting=context_setting,
        user_honorific=persona.get("user_honorific", "师兄"),
        agent_self_ref=persona.get("agent_self_ref", "妹妹"),
    )

    system_instruction = get_system_instruction(
        agent_name=persona.get("agent_name", "小月"),
        personality_desc=persona.get("personality_desc", "Vui vẻ"),
        user_honorific_zh=user_honorific_zh,
        agent_self_ref_zh=agent_self_ref_zh,
        user_honorific_vi=user_honorific_vi,
        agent_self_ref_vi=agent_self_ref_vi,
        joy_current=joy_current,
        sad_current=sad_current,
        joy_sensitivity=float(persona.get("joy_sensitivity", 1.0)),
        sad_sensitivity=float(persona.get("sad_sensitivity", 0.5)),
        learning_language=learning_language,
        context_setting=context_setting,
        user_level=persona.get("user_level", "Beginner"),
        user_name=persona.get("user_name", "User"),
        relation_type=relation_type,
    )
    if past_context:
        system_instruction += f"\n\n### PAST CONVERSATION CONTEXT\n{past_context}"

    agent = ChineseTutorAgent()
    raw_history = redis_client.lrange(history_key, -MAX_HISTORY_TURNS, -1)
    conversation_history = _decode_redis_messages(raw_history)
    contents = agent._format_conversation_history(conversation_history, learning_language=learning_language)
    contents.append(types.Content(role="user", parts=[types.Part(text=user_text)]))

    gen_config = types.GenerateContentConfig(
        temperature=0.9,
        top_p=0.95,
        top_k=40,
        max_output_tokens=2048,
        response_mime_type="application/json",
        response_schema=agent.RESPONSE_SCHEMA,
        system_instruction=system_instruction,
    )

    _append_history(redis_client, history_key, {"role": "user", "content": user_text})
    parser = StreamTutorParser()

    try:
        full_response_text, usage = asyncio.run(
            _run_streaming_turn_with_tts(
                agent=agent,
                contents=contents,
                gen_config=gen_config,
                parser=parser,
                redis_client=redis_client,
                user_id_str=user_id_str,
                persona_id=persona_id,
                audio_channel=audio_channel,
                learning_language=learning_language,
            )
        )

        result = json_repair.loads(full_response_text)
        if not isinstance(result, dict):
            raise ValueError("Gemini returned non-object JSON payload")

        target_text = str(result.get("target_text") or "").strip()
        if not _has_chinese_chars(target_text):
            logger.warning(
                "Gemini returned non-Chinese target_text (%r), thought=%r. Retrying once.",
                target_text[:120],
                str(result.get("thought") or "")[:200],
            )
            retry_config = types.GenerateContentConfig(
                temperature=NON_CHINESE_RETRY_TEMPERATURE,
                top_p=0.95,
                top_k=40,
                max_output_tokens=2048,
                response_mime_type="application/json",
                response_schema=agent.RESPONSE_SCHEMA,
                system_instruction=system_instruction,
            )
            full_response_text, usage = asyncio.run(
                _run_streaming_turn_with_tts(
                    agent=agent,
                    contents=contents,
                    gen_config=retry_config,
                    parser=StreamTutorParser(),
                    redis_client=redis_client,
                    user_id_str=user_id_str,
                    persona_id=persona_id,
                    audio_channel=audio_channel,
                    learning_language=learning_language,
                )
            )
            result = json_repair.loads(full_response_text)
            if not isinstance(result, dict):
                raise ValueError("Gemini retry returned non-object JSON payload")
            target_text = str(result.get("target_text") or "").strip()
            if not _has_chinese_chars(target_text):
                raise ValueError(f"Gemini retry still returned non-Chinese target_text: {target_text[:120]!r}")

        _append_history(redis_client, history_key, {
            "role": "assistant",
            "content": json.dumps(result, ensure_ascii=False),
        })
        _trim_history_and_persist(redis_client, history_key, user_id_str, persona_id)

        active_joy = float(result.get("active_joy", joy_current))
        active_sad = float(result.get("active_sad", sad_current))
        joy_stored = max(0.0, min(1.0, active_joy * (1.0 - joy_decay_rate)))
        sad_stored = max(0.0, min(1.0, active_sad * (1.0 - sad_decay_rate)))
        redis_client.set(emotion_key, json.dumps({"joy": joy_stored, "sad": sad_stored}))

        if usage:
            result["usage_metadata"] = {
                "prompt_token_count": usage.prompt_token_count,
                "candidates_token_count": usage.candidates_token_count,
                "total_token_count": usage.total_token_count,
            }

        _publish_json(redis_client, user_id_str, "ai_chat_complete", {
            "is_final": True,
            "response": result,
            "active_joy": active_joy,
            "active_sad": active_sad,
            "persona_id": persona_id,
        })

        from apps.gamification.tasks import process_chat_exp

        process_chat_exp.delay({
            "message_id": str(uuid.uuid4()),
            "user_id": user_id_str,
            "lang": learning_language,
            "relation_type": relation_type,
            "is_reward": result.get("is_reward", "neutral"),
            "joy": active_joy,
            "sad": active_sad,
            "persona_id": persona_id,
        })
        return result

    except Exception as exc:
        logger.error(f"Error executing AI chat turn: {exc}", exc_info=True)
        try:
            redis_client.rpop(history_key)
        except Exception as pop_err:
            logger.error(f"Failed popping failed user message from {history_key}: {pop_err}")

        is_rate_limit = "429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc)
        fallback = agent._get_fallback_response(user_text, 0)
        if is_rate_limit:
            fallback["target_text"] = "系统繁忙，请稍后再试 (Hệ thống đang bận, vui lòng thử lại sau)"
            fallback["translation_hint"] = "Hệ thống AI đang quá tải (Lỗi 429). Điểm của bạn đã được hoàn lại!"
            fallback["emotion"] = "concerned"
        fallback["active_joy"] = joy_current
        fallback["active_sad"] = sad_current

        _publish_json(redis_client, user_id_str, "ai_chat_complete", {
            "is_final": True,
            "response": fallback,
            "active_joy": joy_current,
            "active_sad": sad_current,
            "persona_id": persona_id,
            "error_code": "429" if is_rate_limit else "500",
        })
        raise
