# Learning notes

The code is written the straightforward way first. Each section below shows
the idea, how it looks in Swift, and the more advanced version to try next.

## 1. Async code: Python `async`/`await` ↔ Swift concurrency

```python
# Python (bridge/review.py)
async def changes(worktree):
    branch = await _git(worktree, "rev-parse", "--abbrev-ref", "HEAD")
```

```swift
// Swift
func changes(worktree: URL) async throws -> Changes {
    let branch = try await git(worktree, "rev-parse", "--abbrev-ref", "HEAD")
}
```

Same keywords, same meaning: the function can pause while waiting (for git,
the network or Claude) without freezing everything else.

| Python | Swift |
|---|---|
| `asyncio.create_task(run(prompt))` | `Task { await run(prompt) }` |
| `await asyncio.to_thread(slow_fn)` | `await Task.detached { slowFn() }.value` |
| `async for msg in client.receive_response()` | `for await msg in stream` |
| `asyncio.Event` | `AsyncStream` / a continuation |

**Advanced next step:** cancel a running Claude turn when you say "stop" by
cancelling the `asyncio.Task` too, not just calling `interrupt()`.

## 2. Data shapes: dataclass / Pydantic ↔ struct / Codable

```python
@dataclass(frozen=True)          # like a Swift struct with `let` properties
class Config:
    token: str
    worktree: Path

class Turn(BaseModel):            # Pydantic: validates incoming JSON
    text: str
```

```swift
struct Config { let token: String; let worktree: URL }
struct Turn: Codable { let text: String }
```

FastAPI turns JSON into `Turn` for you, the way `JSONDecoder().decode(Turn.self, from: data)` does.

**Advanced next step:** replace `Config.from_env` with `pydantic-settings`, which reads `.env` and validates types automatically.

## 3. Protocols: `typing.Protocol` ↔ Swift `protocol`

`AgentBackend` in `bridge/agent.py` is a protocol with two conforming types,
`FakeAgent` and `ClaudeAgent`. It's the same pattern as SwiftUI previews
using a mock service. The difference is that Python only checks conformance
if you run a type checker (`pip install mypy && mypy bridge`).

## 4. Live updates: polling → WebSocket

**Beginner version:** the page could call `GET /api/state` every 2 seconds.
Simple, and good enough to start.

**What we use:** a WebSocket (`/ws`). The server pushes each event the moment
it happens. In SwiftUI this is like an `@Observable` model that updates the
view on its own, rather than a timer that re-fetches.

## 5. Callbacks that decide things: `can_use_tool`

The Agent SDK calls `ClaudeAgent._can_use_tool(tool, input, context)` before
every tool use, and we return Allow or Deny. It's a delegate method, like
`webView(_:decidePolicyFor:decisionHandler:)` in WebKit.

**Advanced next step:** instead of denying and re-asking later, keep the call
waiting (`await` an `asyncio.Future`) until you approve it. Better for short
waits, worse for a 40-minute drive, which is why it isn't the default.

## 6. Speech

- **Speech-to-text:** faster-whisper runs on the Mac's CPU. On Apple Silicon,
  `mlx-whisper` is faster. A good later swap, behind the same `SpeechToText` class.
- **Text-to-speech:** macOS `say`. That's the same engine behind `AVSpeechSynthesizer` in Swift.
- **Voice activity detection:** `watchForSilence` in `app.js` measures
  loudness (RMS) 20 times a second. In Swift you'd read the same numbers from an
  `AVAudioEngine` input tap.

## 7. Where a SwiftUI app would fit (option A later)

Everything in `bridge/` stays the same. A SwiftUI client would:

1. Record with `AVAudioRecorder`, POST each utterance to `/api/utterance` with `URLSession`.
2. Open `URLSessionWebSocketTask` to `/ws` and decode events with `Codable`.
3. Use `.onKeyPress` so a Bluetooth macropad can pause the mic or stop Claude Code.

The web page is the first client; a phone app would be the second, sharing the same server.

## 8. The co-driver: streams and cancellation

**Streams.** A brain's `respond()` is an *async generator*: it `yield`s text while Claude is still
writing, and the conductor consumes it with `async for`.

```python
# Python (bridge/codriver/brain.py)
async def respond(self, inputs):
    async for event in stream:
        if event.type == "text":
            yield event.text
```

```swift
// Swift: the same shape with AsyncStream
func respond(_ inputs: [Input]) -> AsyncStream<String> {
    AsyncStream { continuation in
        Task {
            for await event in stream where event.type == .text { continuation.yield(event.text) }
            continuation.finish()
        }
    }
}
```

**Cancellation is barge-in.** When you start talking, the conductor calls `task.cancel()` on the
reply in progress. Python raises `asyncio.CancelledError` at whatever `await` the task is paused on;
`ClaudeBrain` catches it, repairs its history, and re-raises. Swift's `task.cancel()` is the same
idea, except Swift code checks `Task.isCancelled` (or `try Task.checkCancellation()`) instead of
getting an exception thrown into it.

**Beginner version first.** The conductor started as "reply after every utterance". The
"quiet moment" rule (`_good_moment`) is what turns it from a walkie-talkie into a co-driver.
Try changing `TalkPolicy` values and rerunning `scripts/simulate_drive.py` to hear the difference
in the timeline.

## 9. Voice activity detection in the browser

`onFrame` in `static/app.js` is a small state machine:

1. **Not speaking:** measure loudness (RMS) every 20 ms and slowly learn the road-noise level.
   Three loud frames in a row (60 ms) means you started talking.
2. **Speaking:** keep the audio, including 400 ms from *before* the trigger (the "pre-roll"), so
   the first syllable isn't lost. 800 ms of quiet means you're done.
3. **Send** the clip as a 16 kHz WAV, which is the format Whisper expects.

In SwiftUI you'd do the same with an `AVAudioEngine` input tap. Apple's `SFSpeechRecognizer` can
also do the end-of-speech detection for you; that's the advanced version.
