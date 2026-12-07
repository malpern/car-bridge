"""Speech in and out, done on the Mac Mini.

Why on the Mac and not in the car's browser? We don't know which speech APIs
the Tesla browser supports, and the Mac gives the same results every time.
Both parts are optional: if they aren't available, the web page falls back to
the browser's own speech features (if it has them).

* Speech-to-text: faster-whisper (pip install faster-whisper). Runs locally.
* Text-to-speech: ElevenLabs (natural, needs an API key and the internet), or
  macOS's built-in `say` command (robotic, but always there). If ElevenLabs
  fails for any reason, the reply is spoken with `say` instead.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import tempfile
import urllib.request
from functools import lru_cache
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)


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

    async def synthesize(self, text: str) -> tuple[bytes, str]:
        """Return (audio, media type)."""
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
            return out.read_bytes(), "audio/wav"


# (url, headers, body, timeout) -> audio bytes. Replaced by a fake in tests.
Post = Callable[[str, dict, bytes, float], bytes]


def _http_post(url: str, headers: dict, body: bytes, timeout: float) -> bytes:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


class ElevenLabsTextToSpeech:
    """Natural speech from ElevenLabs, with `say` as the fallback.

    Whatever goes wrong (no network, a bad key, a usage limit), the driver still
    hears the reply: it is spoken by the fallback voice instead.
    """

    API = "https://api.elevenlabs.io/v1/text-to-speech"

    def __init__(
        self,
        api_key: str,
        voice_id: str,
        model: str,
        fallback: TextToSpeech,
        post: Post = _http_post,
        timeout: float = 10.0,
    ) -> None:
        self._api_key = api_key
        self.voice_id = voice_id
        self.model = model
        self.fallback = fallback
        self._post = post
        self.timeout = timeout

    @property
    def available(self) -> bool:
        return bool(self._api_key and self.voice_id) or self.fallback.available

    def _request(self, text: str) -> bytes:
        url = f"{self.API}/{self.voice_id}?output_format=mp3_44100_128"
        headers = {
            "xi-api-key": self._api_key,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        }
        body = json.dumps({"text": text[:1000], "model_id": self.model}).encode()
        return self._post(url, headers, body, self.timeout)

    async def synthesize(self, text: str) -> tuple[bytes, str]:
        if self._api_key and self.voice_id:
            try:
                audio = await asyncio.to_thread(self._request, text)
                if audio:
                    return audio, "audio/mpeg"
                log.warning("ElevenLabs returned no audio; using the fallback voice")
            except Exception as error:  # any failure: speak with the fallback instead
                log.warning("ElevenLabs failed (%s); using the fallback voice", type(error).__name__)
        return await self.fallback.synthesize(text)


def make_text_to_speech(
    engine: str, voice: str, api_key: str, elevenlabs_voice: str, elevenlabs_model: str
) -> TextToSpeech | ElevenLabsTextToSpeech:
    say = TextToSpeech(voice)
    if engine != "elevenlabs":
        return say
    if not api_key:
        log.warning("CAR_BRIDGE_TTS=elevenlabs but ELEVENLABS_API_KEY is empty; using `say`")
        return say
    return ElevenLabsTextToSpeech(api_key, elevenlabs_voice, elevenlabs_model, fallback=say)
