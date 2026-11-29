"""Tests for AudioPipeline WAV lifecycle with mocked piper/whisper.

We don't currently run TTS/STT in unit tests; model load is too heavy. We
exercise the lifecycle paths around synthesized mock wavs.
"""
import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from afk_mode_bridge.audio import AudioPipeline


class _FakeWhisper:
    """faster_whisper-like stand-in for the unit test."""
    def transcribe(self, path, language=None, beam_size=None):
        # Pretend the model returned a single segment saying "synthetic result"
        return iter([SimpleNamespace(text="synthetic result")]), {"language": language}


class _FakeVoice:
    def synthesize_wav(self, text, wav_file):
        # Write a tiny silent 16-bit mono 16kHz WAV so the file appears non-empty.
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes(b"\x00\x00" * 1600)  # 0.1s of silence


@pytest.fixture
def cfg():
    audio_dir = tempfile.mkdtemp(prefix="afk_mode_audio_")
    return SimpleNamespace(
        shared_audio_dir=audio_dir,
        tts_voice_model="fake",
        stt_model="fake",
        debug_keep_audio=False,
    )


async def test_synthesize_and_cleanup(cfg):
    pipe = AudioPipeline(cfg)
    # Inject the fakes
    pipe._voice = _FakeVoice()
    pipe._whisper_model = _FakeWhisper()

    rid = "abc123"
    out = await pipe.synthesize(rid, "hello")
    assert out.exists() and out.stat().st_size > 100

    # cleanup deletes the file
    await pipe.cleanup(rid)
    assert not out.exists()


async def test_cleanup_with_debug_flag_keeps_files(cfg):
    cfg2 = SimpleNamespace(**{**cfg.__dict__, "debug_keep_audio": True})
    pipe = AudioPipeline(cfg2)
    pipe._voice = _FakeVoice()
    pipe._whisper_model = _FakeWhisper()

    rid = "abc-debug"
    out = await pipe.synthesize(rid, "hi")
    await pipe.cleanup(rid)
    # File should still be there because debug is on
    assert out.exists()
