"""Isolated mocked tests for local VoiceStudio TTS integration ("My Voice").

Safety guarantees:
- All HTTP calls (httpx.get / httpx.post), winsound playback, and Kokoro model
  calls are mocked; zero real network traffic or audio synthesis occurs.
- Verifies loopback-only URL enforcement, read-only health/profile resolution,
  ambiguity/missing-profile refusal, fallback without voice-ID leakage,
  local-only personal speech gating, and preference validation.
"""

from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

import igris.speech  # noqa: F401
from igris.cli._voice_chat import _LOCAL_TTS_BACKENDS, VoiceSession
from igris.server.api_routes import speech_router
from igris.server.tasks_routes import create_tasks_router
from igris.speech._tts_discovery import (
    BACKEND_DEFAULT_VOICE,
    TTS_BACKEND_ORDER,
    default_voice_for,
    get_tts_backend,
)
from igris.speech.tts import TTSResult
from igris.speech.voicestudio_tts import (
    DEFAULT_VOICESTUDIO_PROFILE,
    VoiceStudioTTSBackend,
    validate_loopback_base_url,
)
from igris.tasks.personal_service import PersonalService
from igris.tasks.store import TaskStore
from igris.tools.approval_store import ApprovalStore


def _make_wav(sample_rate: int = 24000, frames: int = 2400) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


def _mock_response(
    status_code: int, *, json_body=None, content: bytes = b""
) -> httpx.Response:
    req = httpx.Request("GET", "http://127.0.0.1:3900/mock")
    if json_body is not None:
        return httpx.Response(status_code, json=json_body, request=req)
    return httpx.Response(status_code, content=content, request=req)


_VOICES_PAYLOAD = {
    "voices": [
        {"id": "alloy", "voice_id": "alloy", "name": "Alloy", "type": "openai_alias"},
        {
            "id": "b13579fa",
            "voice_id": "b13579fa",
            "name": "My Voice",
            "type": "profile",
            "language": "Auto",
            "addressable_by_name": True,
        },
        {
            "id": "demo0001",
            "voice_id": "demo0001",
            "name": "Demo Voice",
            "type": "profile",
            "language": "English",
            "addressable_by_name": True,
        },
    ]
}


class TestVoiceStudioTTSBackend(unittest.TestCase):
    def test_loopback_url_validation_blocks_remote_and_unsafe_urls(self) -> None:
        self.assertEqual(
            validate_loopback_base_url("http://127.0.0.1:3900/"),
            "http://127.0.0.1:3900",
        )
        self.assertEqual(
            validate_loopback_base_url("http://localhost:3900"), "http://localhost:3900"
        )
        self.assertEqual(
            validate_loopback_base_url("http://[::1]:3900"), "http://[::1]:3900"
        )
        self.assertEqual(
            validate_loopback_base_url("https://127.0.0.1:3900"),
            "https://127.0.0.1:3900",
        )

        for bad in (
            "http://example.com:3900",
            "http://192.168.1.10:3900",
            "http://user:pass@127.0.0.1:3900",
            "http://127.0.0.1:3900/api",
            "http://127.0.0.1:3900?token=secret",
            "http://127.0.0.1:3900#frag",
            "ftp://127.0.0.1:3900",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    VoiceStudioTTSBackend(base_url=bad)

    def test_health_and_profile_listing_are_read_only_and_disable_redirects(
        self,
    ) -> None:
        backend = VoiceStudioTTSBackend()
        with (
            patch("igris.speech.voicestudio_tts.httpx.get") as mock_get,
            patch(
                "igris.speech.voicestudio_tts.httpx.post",
                side_effect=AssertionError("No POST allowed"),
            ),
        ):
            mock_get.side_effect = [
                _mock_response(200, json_body={"status": "ok"}),
                _mock_response(503, json_body={"status": "starting"}),
                httpx.ConnectError("refused"),
                _mock_response(200, json_body=_VOICES_PAYLOAD),
            ]
            self.assertTrue(backend.health())
            self.assertFalse(backend.health())
            self.assertFalse(backend.health())
            self.assertEqual(backend.available_voices(), ["b13579fa", "demo0001"])
            for call in mock_get.call_args_list:
                self.assertIs(call.kwargs.get("follow_redirects"), False)

    def test_profile_resolution_and_ambiguity_or_missing_fail_closed(self) -> None:
        backend = VoiceStudioTTSBackend()
        with patch(
            "igris.speech.voicestudio_tts.httpx.get",
            return_value=_mock_response(200, json_body=_VOICES_PAYLOAD),
        ):
            self.assertEqual(backend.default_profile, DEFAULT_VOICESTUDIO_PROFILE)
            self.assertEqual(
                backend.resolve_profile("my voice"), ("b13579fa", "My Voice")
            )
            self.assertEqual(
                backend.resolve_profile("b13579fa"), ("b13579fa", "My Voice")
            )
            # OpenAI alias or unknown Kokoro voice must never resolve to a profile.
            with self.assertRaises(RuntimeError):
                backend.resolve_profile("alloy")
            with self.assertRaises(RuntimeError):
                backend.resolve_profile("bm_george")
            with self.assertRaises(RuntimeError):
                backend.resolve_profile("Missing Voice")

        ambiguous = {
            "voices": [
                {"id": "aaa11111", "name": "My Voice", "type": "profile"},
                {"id": "bbb22222", "name": "my voice", "type": "profile"},
            ]
        }
        with patch(
            "igris.speech.voicestudio_tts.httpx.get",
            return_value=_mock_response(200, json_body=ambiguous),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                backend.resolve_profile("My Voice")
            self.assertIn("aaa11111", str(ctx.exception))
            self.assertIn("bbb22222", str(ctx.exception))

    def test_synthesize_posts_resolved_profile_id_and_parses_wav(self) -> None:
        wav_bytes = _make_wav(sample_rate=24000, frames=4800)
        backend = VoiceStudioTTSBackend()
        with (
            patch(
                "igris.speech.voicestudio_tts.httpx.get",
                return_value=_mock_response(200, json_body=_VOICES_PAYLOAD),
            ),
            patch(
                "igris.speech.voicestudio_tts.httpx.post",
                return_value=_mock_response(200, content=wav_bytes),
            ) as mock_post,
        ):
            result = backend.synthesize(
                "Hello Yashvant.", voice_id="My Voice", speed=9.0
            )

        self.assertEqual(result.voice_id, "b13579fa")
        self.assertEqual(result.sample_rate, 24000)
        self.assertAlmostEqual(result.duration_seconds, 0.2, places=3)
        self.assertEqual(result.metadata["profile_name"], "My Voice")
        self.assertIs(mock_post.call_args.kwargs["follow_redirects"], False)
        self.assertEqual(
            mock_post.call_args.kwargs["json"],
            {
                "model": "tts-1",
                "input": "Hello Yashvant.",
                "voice": "b13579fa",
                "response_format": "wav",
                "speed": 4.0,
            },
        )

        # Reject invalid non-WAV bytes instead of passing corrupt audio to players.
        with (
            patch(
                "igris.speech.voicestudio_tts.httpx.get",
                return_value=_mock_response(200, json_body=_VOICES_PAYLOAD),
            ),
            patch(
                "igris.speech.voicestudio_tts.httpx.post",
                return_value=_mock_response(200, content=b"not-a-wav"),
            ),
        ):
            with self.assertRaises(RuntimeError):
                backend.synthesize("Hello.", voice_id="My Voice")


class TestVoiceStudioDiscoveryFallbackAndRoutes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.store = TaskStore(str(self.tmp / "tasks.db"))
        self.approvals = ApprovalStore(str(self.tmp / "approvals.db"))

    def tearDown(self) -> None:
        self.approvals.close()
        self.store.close()
        self._tmpdir.cleanup()

    def test_registry_order_and_no_warmup_synthesis_for_voicestudio(self) -> None:
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import igris.speech; from igris.core.registry import TTSRegistry; "
                "assert TTSRegistry.contains('voicestudio')",
            ],
            check=True,
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(TTS_BACKEND_ORDER[:2], ("kokoro", "voicestudio"))
        self.assertEqual(BACKEND_DEFAULT_VOICE["voicestudio"], "My Voice")
        self.assertNotIn("voicestudio", _LOCAL_TTS_BACKENDS)

        session = VoiceSession(
            config=SimpleNamespace(
                speech=SimpleNamespace(
                    tts_backend="voicestudio", voice_id="My Voice", voice_speed=1.2
                )
            )
        )
        fake_kokoro = SimpleNamespace(backend_id="kokoro")
        self.assertEqual(
            session.voice_for_backend(fake_kokoro), (default_voice_for("kokoro"), 1.2)
        )

    def test_discovery_falls_back_to_kokoro_when_voicestudio_offline(self) -> None:
        fake_kokoro = MagicMock()
        fake_kokoro.backend_id = "kokoro"
        fake_kokoro.health.return_value = True

        fake_vs = MagicMock()
        fake_vs.backend_id = "voicestudio"
        fake_vs.health.return_value = False

        with (
            patch("igris.core.registry.TTSRegistry.contains", return_value=True),
            patch(
                "igris.core.registry.TTSRegistry.get",
                side_effect=lambda key: (
                    lambda: fake_vs if key == "voicestudio" else fake_kokoro
                ),
            ),
        ):
            selected = get_tts_backend("voicestudio")
        self.assertIs(selected, fake_kokoro)

    def test_api_personal_allows_voicestudio_blocks_cloud_and_falls_back_on_error(
        self,
    ) -> None:
        wav_bytes = _make_wav()
        vs_backend = MagicMock()
        vs_backend.backend_id = "voicestudio"
        vs_backend.available_voices.return_value = ["b13579fa", "demo0001"]
        vs_backend.synthesize.return_value = TTSResult(
            audio=wav_bytes, format="wav", voice_id="b13579fa", sample_rate=24000
        )

        app = FastAPI()
        app.include_router(speech_router)
        app.include_router(create_tasks_router())
        app.state.config = SimpleNamespace(
            speech=SimpleNamespace(
                tts_backend="voicestudio",
                voice_id="My Voice",
                voice_speed=1.0,
                voicestudio_url="http://127.0.0.1:3900",
                voicestudio_model="tts-1",
            )
        )
        app.state.task_store = self.store
        app.state.task_approval_store = self.approvals
        app.state.tts_backend = vs_backend
        app.state.tts_resolved = True

        with TestClient(
            app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)
        ) as client:
            health = client.get("/v1/speech/tts/health").json()
            self.assertEqual(health["backend"], "voicestudio")
            self.assertEqual(health["voices"], ["b13579fa", "demo0001"])

            ok = client.post(
                "/v1/speech/synthesize",
                json={"text": "Synthetic check", "personal": True},
            )
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.headers["x-voice-id"], "b13579fa")
            self.assertEqual(
                vs_backend.synthesize.call_args.kwargs["voice_id"], "My Voice"
            )

            # Runtime VoiceStudio failure falls back once to Kokoro bm_george (never
            # leaks "My Voice").
            vs_backend.synthesize.side_effect = RuntimeError("voicestudio offline")
            kokoro_fb = MagicMock()
            kokoro_fb.backend_id = "kokoro"
            kokoro_fb.synthesize.return_value = TTSResult(
                audio=wav_bytes, format="wav", voice_id="bm_george", sample_rate=24000
            )
            with patch(
                "igris.speech._tts_discovery.get_tts_backend", return_value=kokoro_fb
            ) as mock_fb:
                fb = client.post(
                    "/v1/speech/synthesize",
                    json={"text": "Fallback check", "personal": True},
                )
            self.assertEqual(fb.status_code, 200)
            self.assertEqual(fb.headers["x-voice-id"], "bm_george")
            self.assertEqual(fb.headers["x-fallback-from"], "voicestudio")
            self.assertEqual(
                kokoro_fb.synthesize.call_args.kwargs["voice_id"], "bm_george"
            )
            mock_fb.assert_called_once_with("kokoro", attempted={"voicestudio"})

            # Cloud backend stays blocked for personal speech.
            cloud_backend = MagicMock()
            cloud_backend.backend_id = "openai_tts"
            app.state.tts_backend = cloud_backend
            denied = client.post(
                "/v1/speech/synthesize", json={"text": "Private note", "personal": True}
            )
            self.assertEqual(denied.status_code, 503)
            cloud_backend.synthesize.assert_not_called()

            # Personal preferences accept "My Voice" and "b13579fa" while rejecting
            # unsafe strings.
            self.assertEqual(
                client.put(
                    "/v1/tasks/preferences", json={"voice_id": "My Voice"}
                ).status_code,
                200,
            )
            self.assertEqual(
                client.put(
                    "/v1/tasks/preferences", json={"voice_id": "b13579fa"}
                ).status_code,
                200,
            )
            for bad in ("../bad", "   ", "bad\nname", "/etc/passwd"):
                self.assertEqual(
                    client.put(
                        "/v1/tasks/preferences", json={"voice_id": bad}
                    ).status_code,
                    400,
                    bad,
                )

    def test_personal_service_windows_voice_uses_voicestudio_and_falls_back_to_kokoro(
        self,
    ) -> None:
        wav_vs = _make_wav(frames=1000)
        wav_ko = _make_wav(frames=1200)
        fake_vs = MagicMock()
        fake_vs.health.return_value = True
        fake_vs.synthesize.return_value = TTSResult(
            audio=wav_vs, format="wav", voice_id="b13579fa"
        )
        fake_ko = MagicMock()
        fake_ko.synthesize.return_value = TTSResult(
            audio=wav_ko, format="wav", voice_id="bm_george"
        )
        played: list[bytes] = []

        svc = PersonalService(
            task_store=self.store,
            approval_store=self.approvals,
            tts_backend="voicestudio",
            default_voice="My Voice",
            voicestudio_url="http://127.0.0.1:3900",
        )
        svc._voicestudio_tts = fake_vs
        svc._native_tts = fake_ko

        fake_winsound = SimpleNamespace(
            SND_MEMORY=1,
            SND_NODEFAULT=2,
            PlaySound=lambda audio, _flags: played.append(audio),
        )
        with (
            patch.dict("sys.modules", {"winsound": fake_winsound}),
            patch(
                "igris.tasks.personal_service.sys", SimpleNamespace(platform="win32")
            ),
            patch(
                "igris.tasks.personal_service.windows_playback_is_idle",
                return_value=True,
            ),
        ):
            svc._play_windows_item("Hello", None)
            fake_vs.synthesize.assert_called_once()
            self.assertEqual(
                fake_vs.synthesize.call_args.kwargs["voice_id"], "My Voice"
            )
            fake_ko.synthesize.assert_not_called()

            # When VoiceStudio goes offline, fall back to Kokoro bm_george (never "My
            # Voice").
            fake_vs.health.return_value = False
            svc._play_windows_item("Fallback", "My Voice")
            self.assertEqual(
                fake_ko.synthesize.call_args.kwargs["voice_id"], "bm_george"
            )
            self.assertEqual(played, [wav_vs, wav_ko])

    def test_api_resolution_uses_voicestudio_config_and_falls_back_when_offline(
        self,
    ) -> None:
        app = FastAPI()
        app.include_router(speech_router)
        app.state.config = SimpleNamespace(
            speech=SimpleNamespace(
                tts_backend="voicestudio",
                voice_id="My Voice",
                voice_speed=1.0,
                voicestudio_url="http://127.0.0.1:3900",
                voicestudio_model="tts-1",
            )
        )
        fake_kokoro = MagicMock()
        fake_kokoro.backend_id = "kokoro"
        fake_kokoro.available_voices.return_value = ["bm_george"]

        with (
            patch(
                "igris.speech.voicestudio_tts.VoiceStudioTTSBackend.health",
                return_value=False,
            ),
            patch(
                "igris.speech._tts_discovery.get_tts_backend", return_value=fake_kokoro
            ) as mock_get,
            TestClient(
                app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)
            ) as client,
        ):
            data = client.get("/v1/speech/tts/health").json()
        self.assertTrue(data["available"])
        self.assertEqual(data["backend"], "kokoro")
        self.assertEqual(data["voice_id"], "bm_george")
        mock_get.assert_called_once_with("kokoro", attempted={"voicestudio"})


if __name__ == "__main__":
    unittest.main()
