"""VoiceStudio local TTS backend — loopback-only adapter for saved voice profiles.

Safety & fallback guarantees:
- Strictly loopback-only (``127.0.0.1``, ``localhost``, ``::1``) with HTTP redirects
  disabled so text or profile queries are never sent off-device.
- Read-only ``health()`` (``GET /health``) and ``list_profiles()`` /
  ``available_voices()`` (``GET /v1/audio/voices``) never trigger model loads
  or audio synthesis.
- Resolves saved profile names (default: ``"My Voice"``) dynamically to their
  exact unique profile ID via ``GET /v1/audio/voices``; never guesses a
  different profile, demo voice, or OpenAI alias if missing or ambiguous.
- Never auto-starts VoiceStudio and performs no warm-up synthesis.
"""

from __future__ import annotations

import io
import os
import unicodedata
import wave
from typing import Any, Dict, List, Tuple
from urllib.parse import urlsplit

import httpx

from igris.core.registry import TTSRegistry
from igris.speech.tts import TTSBackend, TTSResult

DEFAULT_VOICESTUDIO_URL = "http://127.0.0.1:3900"
DEFAULT_VOICESTUDIO_MODEL = "tts-1"
DEFAULT_VOICESTUDIO_PROFILE = "My Voice"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _normalize_profile_key(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip().casefold()


def validate_loopback_base_url(url: str) -> str:
    """Validate and normalize a strictly loopback VoiceStudio base URL."""
    raw = (url or DEFAULT_VOICESTUDIO_URL).strip()
    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError(
            f"VoiceStudio URL must use http or https (got {parsed.scheme!r})."
        )
    if parsed.username or parsed.password:
        raise ValueError("VoiceStudio URL must not include embedded credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError(
            "VoiceStudio URL must not include query parameters or fragments."
        )
    if parsed.path not in {"", "/"}:
        raise ValueError(
            "VoiceStudio URL must be a bare loopback origin without a path prefix."
        )
    host = (parsed.hostname or "").strip().lower()
    if host not in _LOOPBACK_HOSTS:
        raise ValueError(
            (
                "Refusing non-loopback VoiceStudio host "
                f"{host!r}"
                "; only localhost/127.0.0.1/::1 are allowed."
            )
        )
    port = parsed.port
    host_fmt = f"[{host}]" if ":" in host else host
    port_fmt = f":{port}" if port is not None else ""
    return f"{parsed.scheme.lower()}://{host_fmt}{port_fmt}"


def _wav_metadata(audio: bytes) -> Tuple[int, float]:
    """Return ``(sample_rate, duration_seconds)`` parsed from RIFF WAV bytes."""
    if len(audio) < 44 or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
        raise RuntimeError("VoiceStudio returned invalid WAV audio bytes.")
    try:
        with wave.open(io.BytesIO(audio), "rb") as wf:
            rate = int(wf.getframerate() or 24000)
            frames = int(wf.getnframes() or 0)
            duration = (frames / rate) if rate > 0 else 0.0
            return rate, duration
    except (wave.Error, EOFError, ValueError) as exc:
        raise RuntimeError(f"VoiceStudio returned unreadable WAV audio: {exc}") from exc


@TTSRegistry.register("voicestudio")
class VoiceStudioTTSBackend(TTSBackend):
    """Local VoiceStudio TTS backend using the OpenAI-compatible loopback API."""

    backend_id = "voicestudio"

    def __init__(
        self,
        *,
        base_url: str = "",
        model: str = "",
        default_profile: str = "",
        health_timeout: float = 2.0,
        request_timeout: float = 120.0,
    ) -> None:
        raw_url = (
            base_url or os.environ.get("VOICESTUDIO_URL", "") or DEFAULT_VOICESTUDIO_URL
        )
        self._base_url = validate_loopback_base_url(raw_url)
        self._model = (
            model
            or os.environ.get("VOICESTUDIO_MODEL", "")
            or DEFAULT_VOICESTUDIO_MODEL
        ).strip()
        self._default_profile = (
            default_profile
            or os.environ.get("VOICESTUDIO_VOICE", "")
            or DEFAULT_VOICESTUDIO_PROFILE
        ).strip()
        self._health_timeout = float(health_timeout)
        self._request_timeout = float(request_timeout)

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def default_profile(self) -> str:
        return self._default_profile

    def health(self) -> bool:
        """Check local VoiceStudio liveness via read-only ``GET /health``."""
        try:
            resp = httpx.get(
                f"{self._base_url}/health",
                timeout=self._health_timeout,
                follow_redirects=False,
            )
        except httpx.HTTPError:
            return False
        if resp.status_code != 200:
            return False
        try:
            payload = resp.json()
        except ValueError:
            return False
        return isinstance(payload, dict) and payload.get("status") == "ok"

    def list_profiles(self) -> List[Dict[str, Any]]:
        """Fetch saved voice profiles via read-only ``GET /v1/audio/voices``."""
        resp = httpx.get(
            f"{self._base_url}/v1/audio/voices",
            timeout=min(self._request_timeout, 5.0),
            follow_redirects=False,
        )
        resp.raise_for_status()
        payload = resp.json()
        voices = payload.get("voices") if isinstance(payload, dict) else None
        if not isinstance(voices, list):
            raise RuntimeError(
                "VoiceStudio returned an unexpected /v1/audio/voices payload."
            )
        profiles: List[Dict[str, Any]] = []
        for item in voices:
            if not isinstance(item, dict) or item.get("type") != "profile":
                continue
            pid = str(item.get("voice_id") or item.get("id") or "").strip()
            name = str(item.get("name") or "").strip()
            if not pid:
                continue
            profiles.append(
                {
                    "voice_id": pid,
                    "name": name,
                    "language": str(item.get("language") or ""),
                    "addressable_by_name": bool(item.get("addressable_by_name", False)),
                }
            )
        return profiles

    def available_voices(self) -> List[str]:
        """Return saved VoiceStudio profile IDs (read-only)."""
        return [profile["voice_id"] for profile in self.list_profiles()]

    def resolve_profile(self, voice: str = "") -> Tuple[str, str]:
        """Resolve an exact profile ID or unique case-insensitive profile name.

        Never substitutes a demo voice, OpenAI alias, or unrelated profile.
        """
        target = (voice or self._default_profile).strip()
        if not target:
            raise RuntimeError("No VoiceStudio voice profile was specified.")
        profiles = self.list_profiles()
        for profile in profiles:
            if profile["voice_id"] == target:
                return profile["voice_id"], profile["name"]
        key = _normalize_profile_key(target)
        matches = [p for p in profiles if _normalize_profile_key(p["name"]) == key]
        if len(matches) == 1:
            return matches[0]["voice_id"], matches[0]["name"]
        if len(matches) > 1:
            ids = ", ".join(p["voice_id"] for p in matches)
            raise RuntimeError(
                (
                    "Multiple VoiceStudio profiles match "
                    f"{target!r}"
                    ": "
                    f"{ids}"
                    ". Use an exact profile ID."
                )
            )
        raise RuntimeError(f"Saved VoiceStudio profile {target!r} was not found.")

    def synthesize(
        self,
        text: str,
        *,
        voice_id: str = "",
        speed: float = 1.0,
        output_format: str = "wav",
    ) -> TTSResult:
        """Synthesize *text* with a verified saved VoiceStudio profile."""
        clean_text = (text or "").strip()
        if not clean_text:
            raise ValueError("Cannot synthesize empty text.")
        fmt = (output_format or "wav").strip().lower()
        if fmt != "wav":
            raise ValueError(
                f"VoiceStudioTTSBackend supports output_format='wav' (got {fmt!r})."
            )

        resolved_id, resolved_name = self.resolve_profile(voice_id)
        clamped_speed = max(0.25, min(4.0, float(speed)))
        resp = httpx.post(
            f"{self._base_url}/v1/audio/speech",
            json={
                "model": self._model,
                "input": clean_text,
                "voice": resolved_id,
                "response_format": fmt,
                "speed": clamped_speed,
            },
            timeout=self._request_timeout,
            follow_redirects=False,
        )
        resp.raise_for_status()
        audio = resp.content
        if not audio:
            raise RuntimeError("VoiceStudio returned empty audio bytes.")
        sample_rate, duration = _wav_metadata(audio)
        return TTSResult(
            audio=audio,
            format=fmt,
            duration_seconds=duration,
            voice_id=resolved_id,
            sample_rate=sample_rate,
            metadata={
                "backend": "voicestudio",
                "profile_id": resolved_id,
                "profile_name": resolved_name,
                "model": self._model,
            },
        )


__all__ = [
    "DEFAULT_VOICESTUDIO_MODEL",
    "DEFAULT_VOICESTUDIO_PROFILE",
    "DEFAULT_VOICESTUDIO_URL",
    "VoiceStudioTTSBackend",
    "validate_loopback_base_url",
]
