"""Speech in and out, done on the Mac Mini.

Why on the Mac and not in the car's browser? We don't know which speech APIs
the Tesla browser supports, and the Mac gives the same results every time.
Both parts are optional: if they aren't available, the web page falls back to
the browser's own speech features (if it has them).

* Speech-to-text: faster-whisper (pip install faster-whisper). Runs locally.
* Text-to-speech: macOS's built-in `say` command. No install needed on a Mac.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path


class SpeechToText:
    def __init__(self, model_size: str) -> None:
        self.model_size = model_size

    @property
    def available(self) -> bool:
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            return False
        return True

    @lru_cache(maxsize=1)
    def _model(self):
        from faster_whisper import WhisperModel

        # int8 keeps it fast on a Mac Mini CPU. First call downloads the model.
        return WhisperModel(self.model_size, device="cpu", compute_type="int8")

    def _transcribe_sync(self, audio: bytes, suffix: str) -> str:
        with tempfile.NamedTemporaryFile(suffix=suffix) as f:
            f.write(audio)
            f.flush()
            segments, _info = self._model().transcribe(f.name, beam_size=1, vad_filter=True)
            return " ".join(s.text.strip() for s in segments).strip()

    async def transcribe(self, audio: bytes, suffix: str = ".webm") -> str:
        # Whisper is slow, blocking code; run it on a worker thread so the
        # server keeps answering other requests meanwhile.
        return await asyncio.to_thread(self._transcribe_sync, audio, suffix)


class FakeSpeechToText:
    """For development without a microphone or Whisper: returns scripted lines in order.

    Set CAR_BRIDGE_FAKE_STT="first line|second line|..." to use it.
    """

    available = True

    def __init__(self, lines: list[str]) -> None:
        self.lines = lines
        self.index = 0

    async def transcribe(self, audio: bytes, suffix: str = ".wav") -> str:
        line = self.lines[self.index % len(self.lines)]
        self.index += 1
        return line


class TextToSpeech:
    def __init__(self, voice: str = "") -> None:
        # Download a natural voice in System Settings > Accessibility > Spoken Content,
        # then set CAR_BRIDGE_VOICE, e.g. "Ava (Premium)". The default voice sounds robotic.
        self.voice = voice

    @property
    def available(self) -> bool:
        return shutil.which("say") is not None

    async def synthesize(self, text: str) -> bytes:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "speech.wav"
            voice = ["-v", self.voice] if self.voice else []
            proc = await asyncio.create_subprocess_exec(
                "say", *voice, "--data-format=LEI16@22050", "-o", str(out), "--", text[:1000],
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            )
            _, err = await proc.communicate()
            if proc.returncode != 0:
                raise RuntimeError(err.decode(errors="replace"))
            return out.read_bytes()
