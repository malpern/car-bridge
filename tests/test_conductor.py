"""The rules for WHEN the co-driver talks."""

import asyncio

import pytest

from bridge.codriver.brain import Input
from bridge.codriver.conductor import Conductor, SentenceSplitter, TalkPolicy

FAST = TalkPolicy(settle_s=0.05, min_gap_s=0.3, max_speech_s=5, max_user_speech_s=5)


class RecordingBrain:
    """Remembers what it was asked; answers with fixed sentences, slowly."""

    def __init__(self, reply="First sentence. Second sentence.", delay=0.0):
        self.calls: list[list[Input]] = []
        self.reply = reply
        self.delay = delay

    async def respond(self, inputs):
        self.calls.append(inputs)
        for word in self.reply.split(" "):
            await asyncio.sleep(self.delay)
            yield word + " "


async def make(brain, policy=FAST):
    events = []

    async def publish(e):
        events.append(e)

    c = Conductor(brain, publish, policy)
    c.start()
    return c, events


async def settle(seconds=0.1):
    await asyncio.sleep(seconds)


def says(events):
    return [e["text"] for e in events if e["type"] == "say"]


def test_sentence_splitter_streams_complete_sentences():
    s = SentenceSplitter()
    assert s.feed("Hello there. How") == ["Hello there."]
    assert s.feed(" are you? I'm") == ["How are you?"]
    assert s.flush() == ["I'm"]


@pytest.mark.asyncio
async def test_answers_the_driver_sentence_by_sentence():
    brain = RecordingBrain()
    c, events = await make(brain)
    await c.on_user_utterance("Fix the flicker")
    await settle()
    assert says(events) == ["First sentence.", "Second sentence."]
    assert any(e["type"] == "say_end" and e["count"] == 2 for e in events)
    assert brain.calls[0] == [Input("driver", "Fix the flicker")]
    await c.stop()


@pytest.mark.asyncio
async def test_worker_news_waits_while_the_driver_is_talking():
    brain = RecordingBrain()
    c, events = await make(brain)
    await c.on_user_started_speaking()
    await c.on_worker_event({"type": "worker_done", "task": "t", "spoken": "done", "full": "done"})
    await settle(0.2)
    assert says(events) == []  # never talk over the driver

    await c.on_user_utterance("")  # it was just noise
    await settle(0.2)
    assert says(events)  # now it's a good moment
    assert brain.calls[0][0].kind == "worker"
    await c.stop()


@pytest.mark.asyncio
async def test_progress_steps_are_never_announced():
    brain = RecordingBrain()
    c, events = await make(brain)
    await c.on_worker_event({"type": "worker_status", "text": "Running tests"})
    await settle(0.2)
    assert brain.calls == []
    await c.stop()


@pytest.mark.asyncio
async def test_unprompted_updates_are_spaced_out_and_batched():
    brain = RecordingBrain(reply="Update.")
    c, events = await make(brain)
    done = {"type": "worker_done", "task": "t", "spoken": "s", "full": "f"}
    await c.on_worker_event(done)
    await settle(0.1)
    await c.on_played(1)
    await c.on_worker_event(done)
    await c.on_worker_event({"type": "approval", "approval": {"summary": "x", "detail": "y"}})
    await settle(0.1)
    assert len(brain.calls) == 1  # too soon after the last unprompted update
    await settle(0.4)
    assert len(brain.calls) == 2
    assert len(brain.calls[1]) == 2  # both pending updates in one turn
    await c.stop()


@pytest.mark.asyncio
async def test_barge_in_stops_speech_and_tells_the_brain_what_was_heard():
    brain = RecordingBrain()
    c, events = await make(brain)
    await c.on_user_utterance("Explain the change")
    await settle()
    utt = events[-1]["utterance_id"] if events[-1].get("utterance_id") else 1

    await c.on_user_started_speaking(utterance_id=utt, heard=1)
    assert any(e["type"] == "speech_cancel" for e in events)
    await c.on_user_utterance("Wait, which file?")
    await settle()

    second = brain.calls[1]
    assert second[0].kind == "note" and "First sentence." in second[0].text
    assert "Second sentence." not in second[0].text
    assert second[1] == Input("driver", "Wait, which file?")
    await c.stop()


@pytest.mark.asyncio
async def test_barge_in_while_thinking_cancels_the_reply():
    brain = RecordingBrain(reply="This is a slow answer.", delay=0.05)
    c, events = await make(brain)
    await c.on_user_utterance("Question one")
    await asyncio.sleep(0.02)
    await c.on_user_started_speaking()
    await settle(0.3)
    assert says(events) == []
    await c.stop()


@pytest.mark.asyncio
async def test_scripted_brain_forgets_an_offer_the_driver_never_heard(tmp_path):
    from bridge.approvals import ApprovalQueue
    from bridge.codriver.brain import ScriptedBrain
    from bridge.codriver.tools import CoDriverTools
    from bridge.worker import Worker

    async def ignore(_):
        pass

    brain = ScriptedBrain(CoDriverTools(Worker(ignore), ApprovalQueue(), tmp_path), pause=0)
    brain.offered = "commit"
    note = Input("note", 'You were interrupted. The driver only heard: "Claude Code is done."')
    out = [t async for t in brain.respond([note, Input("driver", "yes")])]
    assert brain.offered is None
    assert "commit" not in "".join(out)
