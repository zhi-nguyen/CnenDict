import asyncio
import importlib.util
import os
import sys
import types
import unittest
from unittest.mock import MagicMock, patch


def _ensure_stub_module(name: str, attrs: dict | None = None) -> None:
    if name in sys.modules:
        return
    try:
        if importlib.util.find_spec(name) is not None:
            return
    except ModuleNotFoundError:
        pass
    mod = types.ModuleType(name)
    for key, value in (attrs or {}).items():
        setattr(mod, key, value)
    sys.modules[name] = mod


# Allow running these unit tests standalone without booting Django or external SDKs.
_ensure_stub_module("edge_tts")
_ensure_stub_module("json_repair")
if "google.genai" not in sys.modules:
    genai_types = types.SimpleNamespace(Content=object, GenerateContentConfig=object, Part=object)
    _ensure_stub_module("google")
    _ensure_stub_module("google.genai", {"types": genai_types})
_ensure_stub_module("core_project")
_ensure_stub_module("core_project.ws_utils", {"get_redis_client": MagicMock()})

from apps.xiaoyue_chat.services import chat_runner, tts_handler


class TestVoicePresetResolution(unittest.TestCase):
    def test_resolve_voice_preset_reads_env_voice(self):
        with patch.dict(os.environ, {"DEFAULT_ZH_VOICE": "zh-CN-XiaoxiaoNeural"}, clear=False):
            preset = tts_handler.resolve_voice_preset("happy", "zh")
        self.assertEqual(preset["voice"], "zh-CN-XiaoxiaoNeural")
        self.assertEqual(preset["rate"], "+10%")
        self.assertEqual(preset["volume"], "+10%")

    def test_resolve_voice_preset_falls_back_to_neutral_prosody(self):
        with patch.dict(os.environ, {"DEFAULT_ZH_VOICE": "zh-CN-XiaoxiaoNeural"}, clear=False):
            preset = tts_handler.resolve_voice_preset("unknown_emotion", "zh")
        self.assertEqual(preset["rate"], "+0%")
        self.assertEqual(preset["volume"], "+0%")

    def test_resolve_voice_preset_raises_when_env_missing(self):
        with patch.dict(os.environ, {"DEFAULT_ZH_VOICE": ""}, clear=False):
            with patch.object(tts_handler, "DEFAULT_ZH_VOICE", ""):
                with self.assertRaises(ValueError):
                    tts_handler.resolve_voice_preset("neutral", "zh")


class TestConcurrentEdgeTtsPipeline(unittest.TestCase):
    def test_stream_sentence_audio_publishes_chunked_mp3_bytes(self):
        payload_bytes = b"a" * (chat_runner.AUDIO_CHUNK_BYTES + 123)
        published_chunks = []

        class FakeCommunicate:
            def __init__(self, text, voice, rate, volume):
                self.args = (text, voice, rate, volume)

            async def stream(self):
                yield {"type": "WordBoundary", "data": b"ignored"}
                yield {"type": "audio", "data": payload_bytes}

        fake_redis = MagicMock()
        fake_redis.publish.side_effect = lambda channel, data: published_chunks.append((channel, data))

        with patch.dict(os.environ, {"DEFAULT_ZH_VOICE": "zh-CN-XiaoxiaoNeural"}, clear=False):
            with patch.object(chat_runner.edge_tts, "Communicate", FakeCommunicate, create=True):
                asyncio.run(
                    chat_runner._stream_sentence_audio(
                        redis_client=fake_redis,
                        audio_channel="ws:audio:u1",
                        sentence="你好 hello",
                        emotion="excited",
                        learning_language="zh",
                    )
                )

        self.assertEqual(len(published_chunks), 2)
        self.assertEqual(published_chunks[0][0], "ws:audio:u1")
        self.assertEqual(len(published_chunks[0][1]), chat_runner.AUDIO_CHUNK_BYTES)
        self.assertEqual(len(published_chunks[1][1]), 123)

    def test_stream_sentence_audio_skips_text_without_chinese_chars(self):
        fake_redis = MagicMock()
        with patch.object(chat_runner.edge_tts, "Communicate", MagicMock(), create=True) as mock_comm:
            asyncio.run(
                chat_runner._stream_sentence_audio(
                    redis_client=fake_redis,
                    audio_channel="ws:audio:u1",
                    sentence="xin chao",
                    emotion="neutral",
                    learning_language="zh",
                )
            )
        mock_comm.assert_not_called()
        fake_redis.publish.assert_not_called()

    def test_pipeline_runs_tts_concurrently_and_isolates_errors(self):
        timeline = []
        tts_started = asyncio.Event()

        class FakeParser:
            def feed(self, chunk_text):
                if chunk_text == "c1":
                    return [("第一句", "neutral")]
                if chunk_text == "c2":
                    return [("第二句", "happy")]
                return []

        async def fake_stream_gemini(agent, history, config, on_chunk):
            timeline.append("gemini_c1")
            await on_chunk("c1")
            await asyncio.wait_for(tts_started.wait(), timeout=2.0)
            timeline.append("gemini_c2")
            await on_chunk("c2")
            return "{}", None

        async def fake_stream_audio(redis_client, audio_channel, sentence, emotion, learning_language):
            timeline.append(f"tts_start:{sentence}")
            if sentence == "第一句":
                tts_started.set()
                raise RuntimeError("simulated edge-tts 403")
            timeline.append(f"tts_done:{sentence}")

        events = []

        def fake_publish_json(redis_client, user_id, msg_type, payload):
            events.append((msg_type, payload.get("text")))

        with patch.object(chat_runner, "_stream_gemini_response", side_effect=fake_stream_gemini):
            with patch.object(chat_runner, "_stream_sentence_audio", side_effect=fake_stream_audio):
                with patch.object(chat_runner, "_publish_json", side_effect=fake_publish_json):
                    full_text, usage = asyncio.run(
                        chat_runner._run_streaming_turn_with_tts(
                            agent=MagicMock(),
                            contents=[],
                            gen_config=MagicMock(),
                            parser=FakeParser(),
                            redis_client=MagicMock(),
                            user_id_str="u1",
                            persona_id="p1",
                            audio_channel="ws:audio:u1",
                            learning_language="zh",
                        )
                    )

        self.assertEqual(full_text, "{}")
        self.assertIsNone(usage)
        self.assertLess(timeline.index("tts_start:第一句"), timeline.index("gemini_c2"))
        self.assertIn("tts_done:第二句", timeline)
        chat_chunks = [text for event_type, text in events if event_type == "ai_chat_chunk"]
        audio_events = [(event_type, text) for event_type, text in events if event_type != "ai_chat_chunk"]
        self.assertEqual(chat_chunks, ["第一句", "第二句"])
        self.assertEqual(
            audio_events,
            [
                ("audio_sentence_start", "第一句"),
                ("audio_sentence_end", "第一句"),
                ("audio_sentence_start", "第二句"),
                ("audio_sentence_end", "第二句"),
            ],
        )

    def test_pipeline_skips_non_chinese_chunks_and_tts(self):
        class FakeParser:
            def feed(self, chunk_text):
                if chunk_text == "bad":
                    return [("System operational.", "neutral")]
                return [("你好！", "happy")]

        async def fake_stream_gemini(agent, history, config, on_chunk):
            await on_chunk("bad")
            await on_chunk("good")
            return "{}", None

        events = []

        def fake_publish_json(redis_client, user_id, msg_type, payload):
            events.append((msg_type, payload.get("text")))

        with patch.object(chat_runner, "_stream_gemini_response", side_effect=fake_stream_gemini):
            with patch.object(chat_runner, "_stream_sentence_audio") as mock_audio:
                with patch.object(chat_runner, "_publish_json", side_effect=fake_publish_json):
                    asyncio.run(
                        chat_runner._run_streaming_turn_with_tts(
                            agent=MagicMock(),
                            contents=[],
                            gen_config=MagicMock(),
                            parser=FakeParser(),
                            redis_client=MagicMock(),
                            user_id_str="u1",
                            persona_id="p1",
                            audio_channel="ws:audio:u1",
                            learning_language="zh",
                        )
                    )

        mock_audio.assert_called_once()
        self.assertEqual(mock_audio.call_args.kwargs["sentence"], "你好！")
        self.assertEqual(
            events,
            [
                ("ai_chat_chunk", "你好！"),
                ("audio_sentence_start", "你好！"),
                ("audio_sentence_end", "你好！"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
