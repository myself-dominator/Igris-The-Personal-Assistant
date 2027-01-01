"""Tests for Faster-Whisper speech backend."""

from unittest.mock import MagicMock, patch

import pytest

from igris.core.registry import SpeechRegistry
from igris.speech.faster_whisper import FasterWhisperBackend


@pytest.fixture(autouse=True)
def _register_faster_whisper():
    """Re-register after any registry clear."""
    if not SpeechRegistry.contains("faster-whisper"):
        SpeechRegistry.register_value("faster-whisper", FasterWhisperBackend)


def test_faster_whisper_backend_registers():
    """Backend registers itself in SpeechRegistry."""
    assert SpeechRegistry.contains("faster-whisper")


def test_faster_whisper_transcribe():
    """Transcribe returns a TranscriptionResult."""
    from igris.speech._stubs import TranscriptionResult

    mock_model = MagicMock()
    mock_segment = MagicMock()
    mock_segment.text = " Hello world"
    mock_segment.start = 0.0
    mock_segment.end = 1.2
    mock_segment.avg_logprob = -0.3

    mock_info = MagicMock()
    mock_info.language = "en"
    mock_info.language_probability = 0.95
    mock_info.duration = 1.5

    mock_model.transcribe.return_value = ([mock_segment], mock_info)

    with patch(
        "igris.speech.faster_whisper.WhisperModel",
        return_value=mock_model,
    ):
        from igris.speech.faster_whisper import FasterWhisperBackend

        backend = FasterWhisperBackend(model_size="base", device="cpu")
        result = backend.transcribe(b"fake audio bytes")

        assert isinstance(result, TranscriptionResult)
        assert result.text == "Hello world"
        assert result.language == "en"
        assert result.duration_seconds == 1.5


def test_faster_whisper_keeps_memory_stream_open_for_lazy_decode():
    """The decoder may first read the stream while iterating over segments."""

    mock_info = MagicMock()
    mock_info.language = "en"
    mock_info.language_probability = 0.95
    mock_info.duration = 1.5

    seen = {}

    def fake_transcribe(stream, **kwargs):
        seen["stream"] = stream

        def read_segments():
            seen["content"] = stream.read()
            yield from ()

        return read_segments(), mock_info

    mock_model = MagicMock()
    mock_model.transcribe.side_effect = fake_transcribe

    with patch(
        "igris.speech.faster_whisper.WhisperModel",
        return_value=mock_model,
    ):
        backend = FasterWhisperBackend(model_size="base", device="cpu")
        backend.transcribe(b"fake audio bytes")

    assert seen["content"] == b"fake audio bytes"
    assert seen["stream"].closed


def test_faster_whisper_closes_memory_stream_on_error():
    seen = {}

    def fake_transcribe(stream, **kwargs):
        seen["stream"] = stream
        raise RuntimeError("decode failed")

    mock_model = MagicMock()
    mock_model.transcribe.side_effect = fake_transcribe

    with patch(
        "igris.speech.faster_whisper.WhisperModel",
        return_value=mock_model,
    ):
        backend = FasterWhisperBackend(model_size="base", device="cpu")
        with pytest.raises(RuntimeError, match="decode failed"):
            backend.transcribe(b"fake audio bytes")

    assert seen["stream"].closed
    assert "decode failed" in (backend.last_error() or "")


def test_faster_whisper_falls_back_from_unsupported_float16():
    mock_model = MagicMock()

    with (
        patch(
            "igris.speech.faster_whisper.WhisperModel",
            return_value=mock_model,
        ) as mock_whisper,
        patch(
            "igris.speech.faster_whisper.ctranslate2",
            MagicMock(
                get_supported_compute_types=MagicMock(return_value={"float32", "int8"})
            ),
        ),
    ):
        backend = FasterWhisperBackend(
            model_size="base",
            device="cpu",
            compute_type="float16",
        )
        assert backend._ensure_model() is mock_model

    mock_whisper.assert_called_once_with("base", device="cpu", compute_type="int8")


def test_faster_whisper_missing_dependency_hint_uses_desktop_extra():
    with patch("igris.speech.faster_whisper.WhisperModel", new=None):
        backend = FasterWhisperBackend()

        with pytest.raises(ImportError) as excinfo:
            backend._ensure_model()

    assert "uv sync --extra desktop" in str(excinfo.value)
    assert "uv sync --extra speech" not in str(excinfo.value)


def test_faster_whisper_health_no_model():
    """Health returns False before model is loaded."""
    with patch(
        "igris.speech.faster_whisper.WhisperModel",
        new=None,
    ):
        backend = FasterWhisperBackend()
        assert backend.health() is False
        assert "uv sync --extra desktop" in (backend.last_error() or "")


def test_faster_whisper_health_captures_load_error():
    with patch(
        "igris.speech.faster_whisper.WhisperModel",
        side_effect=RuntimeError("missing cublas64_12.dll"),
    ):
        backend = FasterWhisperBackend()
        assert backend.health() is False
        assert "missing cublas64_12.dll" in (backend.last_error() or "")


def test_faster_whisper_supported_formats():
    """Backend supports standard audio formats."""
    with patch("igris.speech.faster_whisper.WhisperModel"):
        from igris.speech.faster_whisper import FasterWhisperBackend

        backend = FasterWhisperBackend.__new__(FasterWhisperBackend)
        formats = backend.supported_formats()
        assert "wav" in formats
        assert "mp3" in formats
        assert "webm" in formats


def _mock_model():
    model = MagicMock()
    info = MagicMock(language="en", language_probability=0.9, duration=1.0)
    model.transcribe.return_value = ([], info)
    return model


def test_faster_whisper_hotwords_enable_vad_filter():
    """A vocabulary hint is forwarded, always together with the VAD filter.

    Hotwords alone can make Whisper "hear" the hinted word in noise (#1301).
    """
    model = _mock_model()
    response = model.transcribe.return_value
    calls = []

    def transcribe(path, *, hotwords=None, vad_filter=False):
        calls.append((hotwords, vad_filter))
        return response

    model.transcribe = transcribe
    with patch("igris.speech.faster_whisper.WhisperModel", return_value=model):
        backend = FasterWhisperBackend(model_size="base", device="cpu")
        backend.transcribe(b"audio", hotwords="Jarvis")

    assert calls == [("Jarvis", True)]


def test_faster_whisper_older_model_accepts_audio_without_unsupported_hint():
    model = _mock_model()
    response = model.transcribe.return_value
    calls = []

    def transcribe(path, *, language=None):
        calls.append(language)
        return response

    model.transcribe = transcribe
    with patch("igris.speech.faster_whisper.WhisperModel", return_value=model):
        backend = FasterWhisperBackend(model_size="base", device="cpu")
        result = backend.transcribe(b"audio", language="en", hotwords="Jarvis")

    assert calls == ["en"]
    assert result.language == "en"


def test_faster_whisper_without_hotwords_keeps_defaults():
    model = _mock_model()
    with patch("igris.speech.faster_whisper.WhisperModel", return_value=model):
        backend = FasterWhisperBackend(model_size="base", device="cpu")
        backend.transcribe(b"audio", language="en")

    assert model.transcribe.call_args.kwargs == {"language": "en"}


def test_app_fast_profile_preserves_silence_filter():
    model = _mock_model()
    result = model.transcribe.return_value
    calls = []

    def transcribe(audio, *, beam_size=5, best_of=5, temperature=0.0, vad_filter=False):
        calls.append((audio.read(), beam_size, best_of, temperature, vad_filter))
        return result

    model.transcribe = transcribe
    with patch("igris.speech.faster_whisper.WhisperModel", return_value=model):
        backend = FasterWhisperBackend(device="cpu")
        backend.transcribe(b"audio", fast=True)
        backend.transcribe(b"audio")

    assert calls == [(b"audio", 1, 1, (0.0, 0.4), True), (b"audio", 5, 5, 0.0, True)]


def test_faster_whisper_filters_silence_even_without_hotwords():
    model = _mock_model()
    response = model.transcribe.return_value
    vad_values = []

    def transcribe(path, *, vad_filter=False):
        vad_values.append(vad_filter)
        return response

    model.transcribe = transcribe
    with patch("igris.speech.faster_whisper.WhisperModel", return_value=model):
        result = FasterWhisperBackend(device="cpu").transcribe(b"audio")

    assert vad_values == [True]
    assert result.text == ""


def test_missing_cuda_runtime_during_decode_falls_back_to_cpu_once():
    gpu, cpu = _mock_model(), _mock_model()

    def broken_segments():
        raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
        yield

    gpu.transcribe.return_value = (broken_segments(), None)
    with patch(
        "igris.speech.faster_whisper.WhisperModel", side_effect=[gpu, cpu]
    ) as factory:
        backend = FasterWhisperBackend(device="cuda")
        backend.transcribe(b"audio")
        backend.transcribe(b"audio")

    assert factory.call_count == 2
    assert factory.call_args.kwargs == {"device": "cpu", "compute_type": "int8"}
    assert cpu.transcribe.call_count == 2


def test_selected_model_is_reused_and_health_does_not_reload_default():
    base, tiny = _mock_model(), _mock_model()
    with patch(
        "igris.speech.faster_whisper.WhisperModel", side_effect=[base, tiny, base]
    ) as factory:
        backend = FasterWhisperBackend(model_size="base", device="cpu")
        assert backend.health()
        backend.transcribe(b"audio", model_size="tiny")
        assert backend.health()
        backend.transcribe(b"audio", model_size="tiny")
        assert backend.loaded_model == "tiny"
        backend.transcribe(b"audio")

    assert [call.args[0] for call in factory.call_args_list] == ["base", "tiny", "base"]
    assert tiny.transcribe.call_count == 2
