"""ClaudeBrain's history handling, with a stand-in for the Anthropic client.

The real API rejects malformed histories (two user turns in a row, a tool call
without its result), so these tests check the shapes we send.
"""

import asyncio
from types import SimpleNamespace as NS

import pytest

from bridge.codriver.brain import ClaudeBrain, Input, _echo_blocks


def text_block(t):
    return NS(type="text", text=t)


def tool_block(name, args, id="tu_1"):
    return NS(type="tool_use", id=id, name=name, input=args)


class FakeStream:
    def __init__(self, final, hang=False):
        self.final = final
        self.hang = hang

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self._events()

    async def _events(self):
        if self.hang:
            await asyncio.sleep(10)
        for block in self.final.content:
            if block.type == "text":
                yield NS(type="text", text=block.text)

    async def get_final_message(self):
        return self.final


class FakeClient:
    def __init__(self, finals):
        self.finals = list(finals)
        self.requests = []
        self.beta = NS(messages=NS(stream=self._stream))

    def _stream(self, **kwargs):
        self.requests.append({**kwargs, "messages": [dict(m) for m in kwargs["messages"]]})
        final, hang = self.finals.pop(0)
        return FakeStream(final, hang)


class FakeTools:
    def __init__(self):
        self.calls = []

    async def call(self, name, args):
        self.calls.append((name, args))
        return "Started."


async def collect(gen):
    return [t async for t in gen]


@pytest.mark.asyncio
async def test_tool_loop_and_request_settings():
    finals = [
        (NS(content=[tool_block("start_coding_task", {"instructions": "Fix flicker"})], stop_reason="tool_use"), False),
        (NS(content=[text_block("On it. I'll tell you when it's done.")], stop_reason="end_turn"), False),
    ]
    client, tools = FakeClient(finals), FakeTools()
    brain = ClaudeBrain(tools, client=client)
    out = await collect(brain.respond([Input("driver", "fix the flicker")]))

    assert "".join(out) == "On it. I'll tell you when it's done."
    assert tools.calls == [("start_coding_task", {"instructions": "Fix flicker"})]
    req = client.requests[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["output_config"] == {"effort": "low"}
    assert req["fallbacks"] == "default"
    assert [m["role"] for m in brain.messages] == ["user", "assistant", "user", "assistant"]
    assert brain.messages[2]["content"][0]["type"] == "tool_result"


@pytest.mark.asyncio
async def test_invalid_tool_input_is_reported_not_run():
    finals = [
        (NS(content=[tool_block("start_coding_task", {"instructions": ""})], stop_reason="tool_use"), False),
        (NS(content=[text_block("Sorry, say that again?")], stop_reason="end_turn"), False),
    ]
    tools = FakeTools()
    brain = ClaudeBrain(tools, client=FakeClient(finals))
    await collect(brain.respond([Input("driver", "uh")]))
    assert tools.calls == []
    assert brain.messages[2]["content"][0]["is_error"] is True


@pytest.mark.asyncio
async def test_cancel_after_tool_call_keeps_history_valid():
    finals = [
        (NS(content=[tool_block("check_progress", {})], stop_reason="tool_use"), False),
        (NS(content=[text_block("never")], stop_reason="end_turn"), True),  # hangs; we cancel
        (NS(content=[text_block("Sure.")], stop_reason="end_turn"), False),
    ]
    brain = ClaudeBrain(FakeTools(), client=FakeClient(finals))
    task = asyncio.create_task(collect(brain.respond([Input("driver", "status?")])))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # The next turn merges into the pending user message instead of adding a second one.
    await collect(brain.respond([Input("driver", "never mind")]))
    roles = [m["role"] for m in brain.messages]
    assert roles == ["user", "assistant", "user", "assistant"]
    merged = brain.messages[2]["content"]
    assert merged[0]["type"] == "tool_result"
    assert merged[-1] == {"type": "text", "text": "Driver: never mind"}


@pytest.mark.asyncio
async def test_cancel_before_any_reply_merges_driver_turns():
    finals = [
        (NS(content=[text_block("never")], stop_reason="end_turn"), True),
        (NS(content=[text_block("Okay.")], stop_reason="end_turn"), False),
    ]
    brain = ClaudeBrain(FakeTools(), client=FakeClient(finals))
    task = asyncio.create_task(collect(brain.respond([Input("driver", "so the flicker")])))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await collect(brain.respond([Input("driver", "happens on fast switches")]))
    assert [m["role"] for m in brain.messages] == ["user", "assistant"]
    assert len(brain.messages[0]["content"]) == 2


def test_echo_drops_pre_fallback_thinking_and_tool_use():
    content = [
        NS(type="thinking"), NS(type="text"), NS(type="tool_use"),
        NS(type="fallback"), NS(type="thinking"), NS(type="text"),
    ]
    kept = [b.type for b in _echo_blocks(content)]
    assert kept == ["text", "fallback", "thinking", "text"]
    plain = [NS(type="thinking"), NS(type="text")]
    assert _echo_blocks(plain) == plain
