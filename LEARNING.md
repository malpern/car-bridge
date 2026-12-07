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

1. Record with `AVAudioRecorder`, POST to `/api/voice` with `URLSession`.
2. Open `URLSessionWebSocketTask` to `/ws` and decode events with `Codable`.
3. Use `.onKeyPress` to make a Bluetooth macropad trigger "talk".

The web page is the first client; a phone app would be the second, sharing the same server.
