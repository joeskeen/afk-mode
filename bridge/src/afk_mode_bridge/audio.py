"""TTS (piper-tts) + STT (faster-whisper) and /shared_audio WAV lifecycle.

Files:
  <request_id>_q.wav — TTS prompt, written before dial.
  <request_id>_a.wav — user reply recording, written by Asterisk's Record().

Lifecycle:
  - Default: both files are deleted as soon as STT returns.
  - BRIDGE_DEBUG_KEEP_AUDIO=true: files are retained for inspection.

Voice choice: piper-tts writes raw 16-kHz mono 16-bit PCM WAVs natively,
which is exactly what Asterisk's Playback / Record expect — no resampling.
"""
import asyncio
import logging
import subprocess
import sys
import time
import wave
from pathlib import Path

log = logging.getLogger("afk_mode_bridge.audio")


class AudioPipeline:
    def __init__(self, cfg):
        self.cfg = cfg
        self.audio_dir = Path(cfg.shared_audio_dir)
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self._voice = None
        self._whisper_model = None

    def _get_voice(self):
        if self._voice is None:
            from piper import PiperVoice

            configured_model = Path(self.cfg.tts_voice_model).expanduser()
            model_dir = Path(self.cfg.sqlite_path).parent / "voices"
            if configured_model.is_file():
                model_path = configured_model
                model_dir = model_path.parent
            else:
                voice_name = (
                    configured_model.stem
                    if configured_model.suffix == ".onnx"
                    else self.cfg.tts_voice_model
                )
                model_path = model_dir / f"{voice_name}.onnx"
                if not model_path.is_file():
                    model_dir.mkdir(parents=True, exist_ok=True)
                    log.info("downloading Piper voice model %s", voice_name)
                    subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "piper.download_voices",
                            voice_name,
                            "--download-dir",
                            str(model_dir),
                        ],
                        check=True,
                    )

            self._voice = PiperVoice.load(model_path, download_dir=model_dir)
        return self._voice

    def _get_whisper(self):
        if self._whisper_model is None:
            from faster_whisper import WhisperModel
            self._whisper_model = WhisperModel(
                self.cfg.stt_model,
                device="cpu",
                compute_type="int8",
            )
        return self._whisper_model

    def q_path(self, request_id: str) -> Path:
        return self.audio_dir / f"{request_id}_q.wav"

    def a_path(self, request_id: str) -> Path:
        return self.audio_dir / f"{request_id}_a.wav"

    async def synthesize(self, request_id: str, text: str) -> Path:
        """Generate the TTS prompt WAV for Asterisk to play.

        piper writes a 16-kHz mono 16-bit PCM WAV straight to disk.
        """
        out = self.q_path(request_id)
        await asyncio.to_thread(self._synthesize_sync, text, str(out))
        return out

    def _synthesize_sync(self, text: str, out_path: str) -> None:
        voice = self._get_voice()
        output_path = Path(out_path)
        source_path = output_path.with_name(f"{output_path.stem}_source.wav")
        try:
            with wave.open(str(source_path), "wb") as wav_file:
                voice.synthesize_wav(text, wav_file)

            # Alpine Asterisk's format_wav reader expects 8 kHz PCM WAVs;
            # Piper voices such as en_US-lessac-medium produce 22.05 kHz.
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(source_path),
                    "-ac",
                    "1",
                    "-ar",
                    "8000",
                    "-c:a",
                    "pcm_s16le",
                    str(output_path),
                ],
                check=True,
            )
        finally:
            source_path.unlink(missing_ok=True)

    async def wait_for_recording(
        self, request_id: str, timeout: float = 600.0
    ) -> Path | None:
        """Poll for the user's A-side recording to appear on disk.

        Asterisk's Record() writes the .wav at hangup; we wait for a
        non-empty file (silence-only recordings are still >1KB so >1000 is safe).
        """
        path = self.a_path(request_id)
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if path.exists() and path.stat().st_size > 1000:
                    return path
            except OSError:
                pass
            await asyncio.sleep(0.5)
        return None

    async def has_recording(self, request_id: str) -> bool:
        """Cheap non-blocking check; used to distinguish NOANSWER quickly."""
        path = self.a_path(request_id)
        try:
            return path.exists() and path.stat().st_size > 1000
        except OSError:
            return False

    async def transcribe(self, path: Path) -> str:
        return await asyncio.to_thread(self._transcribe_sync, str(path))

    def _transcribe_sync(self, path: str) -> str:
        model = self._get_whisper()
        segments, _ = model.transcribe(path, language="en", beam_size=1)
        return " ".join(seg.text.strip() for seg in segments).strip()

    async def cleanup(self, request_id: str) -> None:
        """Delete both WAVs for a request unless the debug flag is set."""
        if self.cfg.debug_keep_audio:
            return
        await asyncio.to_thread(self._cleanup_sync, request_id)

    def _cleanup_sync(self, request_id: str) -> None:
        for p in (self.q_path(request_id), self.a_path(request_id)):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
