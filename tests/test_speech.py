"""Speech out: ElevenLabs with the macOS voice as the fallback.

No network and no real key: the HTTP call and the fallback voice are fakes.
"""

import json

import pytest

from bridge.speech import ElevenLabsTextToSpeech, TextToSpeech, make_text_to_speech


class FakeSay:
    available = True

    def __init__(self):
        self.spoken: list[str] = []

    async def synthesize(self, text: str):
        self.spoken.append(text)
        return b"WAV", "audio/wav"


def recorder(reply=b"MP3", error: Exception | None = None):
    calls = []

    def post(url, headers, body, timeout):
        calls.append({"url": url, "headers": headers, "body": json.loads(body), "timeout": timeout})
        if error:
            raise error
        return reply

    return post, calls


@pytest.mark.asyncio
async def test_speaks_with_elevenlabs():
    post, calls = recorder()
    say = FakeSay()
    tts = ElevenLabsTextToSpeech("key-123", "voice-abc", "model-x", fallback=say, post=post)

    audio, media_type = await tts.synthesize("Tests pass.")

    assert (audio, media_type) == (b"MP3", "audio/mpeg")
    assert say.spoken == []
    (call,) = calls
    assert "/text-to-speech/voice-abc" in call["url"]
    assert call["headers"]["xi-api-key"] == "key-123"
    assert call["body"] == {"text": "Tests pass.", "model_id": "model-x"}


@pytest.mark.asyncio
async def test_long_text_is_cut_to_1000_characters():
    post, calls = recorder()
    tts = ElevenLabsTextToSpeech("k", "v", "m", fallback=FakeSay(), post=post)
    await tts.synthesize("a" * 5000)
    assert len(calls[0]["body"]["text"]) == 1000


@pytest.mark.parametrize("error", [TimeoutError(), OSError("no network"), ValueError("bad key")])
@pytest.mark.asyncio
async def test_any_failure_falls_back_to_the_mac_voice(error):
    post, _ = recorder(error=error)
    say = FakeSay()
    tts = ElevenLabsTextToSpeech("k", "v", "m", fallback=say, post=post)

    audio, media_type = await tts.synthesize("Still heard.")

    assert (audio, media_type) == (b"WAV", "audio/wav")
    assert say.spoken == ["Still heard."]


@pytest.mark.asyncio
async def test_empty_reply_falls_back():
    post, _ = recorder(reply=b"")
    say = FakeSay()
    tts = ElevenLabsTextToSpeech("k", "v", "m", fallback=say, post=post)
    assert await tts.synthesize("Hello.") == (b"WAV", "audio/wav")


def test_key_is_not_in_the_repr_of_the_config(tmp_path):
    from bridge.config import Config

    cfg = Config(token="t" * 30, worktree=tmp_path, elevenlabs_api_key="secret-key-value")
    assert "secret-key-value" not in repr(cfg)


def test_make_picks_the_engine():
    assert isinstance(make_text_to_speech("say", "", "k", "v", "m"), TextToSpeech)
    # Asked for ElevenLabs but no key: plain macOS voice rather than a broken engine.
    assert isinstance(make_text_to_speech("elevenlabs", "", "", "v", "m"), TextToSpeech)
    assert isinstance(make_text_to_speech("elevenlabs", "", "k", "v", "m"), ElevenLabsTextToSpeech)
