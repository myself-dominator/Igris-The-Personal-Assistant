"""Faster-Whisper speech-to-text backend (local, CTranslate2-based)."""

from __future__ import annotations

import logging
import threading
from inspect import signature
from io import BytesIO
from typing import List, Optional

from igris.core.registry import SpeechRegistry
from igris.speech._stubs import Segment, SpeechBackend, TranscriptionResult

try:
    from faster_whisper import WhisperModel
except ImportError:
    WhisperModel = None  # type: ignore[assignment, misc]

try:
    import ctranslate2
except ImportError:
    ctranslate2 = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


@SpeechRegistry.register("faster-whisper")
class FasterWhisperBackend(SpeechBackend):
    """Local speech-to-text using Faster-Whisper (CTranslate2)."""

    backend_id = "faster-whisper"
    supports_hotwords = True
    supports_fast_transcription = True
    selectable_models = ("tiny", "base", "small", "medium", "large-v3")

    def __init__(
        self,
        model_size: str = "base",
        device: str = "auto",
        compute_type: str = "float16",
    ) -> None:
        self._model_size = model_size
        self._device = device
        self._compute_type = compute_type
        self._model: Optional[WhisperModel] = None
        self.loaded_model: Optional[str] = None
        self._transcribe_parameters: set[str] = set()
        self._last_error: Optional[str] = None
        self._inference_lock = threading.Lock()

    def _resolve_compute_type(self) -> str:
        """Pick a CTranslate2 compute type supported by the configured device."""
        if ctranslate2 is None:
            return self._compute_type

        try:
            supported = set(ctranslate2.get_supported_compute_types(self._device))
        except Exception as exc:
            logger.debug(
                "Could not inspect CTranslate2 compute types for %s: %s",
                self._device,
                exc,
            )
            return self._compute_type

        if self._compute_type in supported:
            return self._compute_type

        preferences = (
            ("int8", "float32", "int8_float32", "int16")
            if self._compute_type == "float16"
            else ("float32", "int8", "int8_float32", "int16")
        )
        fallback = next((value for value in preferences if value in supported), None)
        if fallback is None:
            return self._compute_type

        logger.warning(
            "CTranslate2 compute_type=%r is not supported on device=%r; "
            "using %r instead",
            self._compute_type,
            self._device,
            fallback,
        )
        return fallback

    @property
    def default_model(self) -> str:
        return self._model_size

    def _ensure_model(self, model_size: Optional[str] = None) -> WhisperModel:
        """Lazy-load the Whisper model on first use."""
        requested = model_size or self._model_size
        if self._model is None or self.loaded_model != requested:
            if WhisperModel is None:
                self._last_error = (
                    "faster-whisper is not installed. "
                    "Install with: uv sync --extra desktop"
                )
                raise ImportError(self._last_error)
            compute_type = self._resolve_compute_type()
            # Release the previous model before loading another one. Keeping
            # both resident can exhaust memory during an otherwise valid switch.
            self._model, self.loaded_model = None, None
            model = WhisperModel(
                requested,
                device=self._device,
                compute_type=compute_type,
            )
            self._transcribe_parameters = set(signature(model.transcribe).parameters)
            self._model, self.loaded_model = model, requested
        self._last_error = None
        return self._model

    def _transcribe_audio(
        self,
        audio: bytes,
        language: Optional[str],
        hotwords: Optional[str],
        fast: bool,
        model_size: Optional[str],
    ):
        with self._inference_lock:
            for attempt in range(2):
                try:
                    model = self._ensure_model(model_size)
                    kwargs = {"language": language} if language else {}
                    parameters = self._transcribe_parameters
                    if fast:
                        # The app favors latency. Batch and CLI callers keep their
                        # existing decoding defaults unless they opt in.
                        kwargs.update(
                            {
                                key: value
                                for key, value in {
                                    "beam_size": 1,
                                    "best_of": 1,
                                    "temperature": (0.0, 0.4),
                                }.items()
                                if key in parameters
                            }
                        )
                    if "vad_filter" in parameters:
                        kwargs["vad_filter"] = True
                    # A vocabulary hint without VAD can make Whisper hear a word in
                    # noise.
                    if (
                        hotwords
                        and "hotwords" in parameters
                        and "vad_filter" in parameters
                    ):
                        kwargs["hotwords"] = hotwords
                    # Keep the stream alive for lazy decoding and give a CPU
                    # retry its own stream positioned at the beginning.
                    with BytesIO(audio) as stream:
                        segments, info = model.transcribe(stream, **kwargs)
                        return list(segments), info
                except (RuntimeError, OSError) as exc:
                    message = str(exc).casefold()
                    if (
                        attempt
                        or self._device == "cpu"
                        or not any(
                            marker in message
                            for marker in (
                                "cublas",
                                "cudnn",
                                "cudart",
                                "cuda driver",
                                "cuda failed",
                            )
                        )
                    ):
                        raise
                    logger.warning(
                        (
                            "Faster-Whisper accelerator unavailable. Retrying with "
                            "local CPU inference."
                        )
                    )
                    self._device, self._compute_type, self._model = "cpu", "int8", None

    def transcribe(
        self,
        audio: bytes,
        *,
        format: str = "wav",
        language: Optional[str] = None,
        hotwords: Optional[str] = None,
        fast: bool = False,
        model_size: Optional[str] = None,
    ) -> TranscriptionResult:
        """Transcribe audio bytes using Faster-Whisper."""
        try:
            # PyAV detects the container directly from the uploaded bytes.
            segments_list, info = self._transcribe_audio(
                audio, language, hotwords, fast, model_size
            )
        except Exception as exc:
            self._last_error = str(exc)
            raise

        # Build result
        text_parts = []
        segments = []
        for segment in segments_list:
            text_parts.append(segment.text)
            segments.append(
                Segment(text=segment.text.strip(), start=segment.start, end=segment.end)
            )

        self._last_error = None
        return TranscriptionResult(
            text="".join(text_parts).strip(),
            language=getattr(info, "language", None),
            confidence=getattr(info, "language_probability", None),
            duration_seconds=getattr(info, "duration", 0.0),
            segments=segments,
        )

    def health(self) -> bool:
        """Check if model is loaded or loadable."""
        try:
            with self._inference_lock:
                if self._model is None:
                    self._ensure_model()
            return True
        except Exception as exc:
            self._last_error = str(exc)
            logger.debug("Faster-Whisper health check failed: %s", exc)
            return False

    def last_error(self) -> Optional[str]:
        """Return the last model load or transcription error, if any."""
        return self._last_error

    def supported_formats(self) -> List[str]:
        """Supported audio formats (same as ffmpeg/Whisper)."""
        return ["wav", "mp3", "m4a", "ogg", "flac", "webm"]
