# Car Bridge

A co-driver for working on KeyPath while you drive. You talk with it like a colleague in the
passenger seat, and Claude Code does the coding on your Mac Mini in the background.

- **Drive mode:** tap once when you get in, then just talk. No buttons per sentence, nothing to read.
- **Parked mode:** the full conversation, the git diff, and anything waiting for your approval.

| Listening | You're talking | Co-driver speaking |
|---|---|---|
| ![](docs/screenshots/codriver-listening.png) | ![](docs/screenshots/codriver-you.png) | ![](docs/screenshots/codriver-speaking.png) |

## The experience (what it is designed to feel like)

```
You:        "When I switch layers fast, KeyPath flickers. Can you fix that?"
Co-driver:  "Got it. I've handed that to Claude Code and I'll tell you when it's done."
            … a minute of quiet while Claude Code reads, edits and runs tests …
Co-driver:  "Claude Code is done. It added a fifty millisecond debounce and all 42 tests pass.
             Want me to have it commit that?"
You:        "Wait, why fifty?"          ← you can cut in at any time
Co-driver:  "That's about the fastest a person can deliberately double-tap…"
```

Two roles:

- **The co-driver** (`bridge/codriver/`) is a fast conversation with Claude. It listens, thinks out
  loud with you, answers questions about the work, and decides what to hand off.
- **The worker** (`bridge/worker.py`) is a long-running Claude Code session in a separate git
  worktree of KeyPath. It never talks to you directly.

### When the co-driver talks (`bridge/codriver/conductor.py`)

1. **You always go first.** While you're talking, it never talks.
2. **Barge-in.** Start talking while it's speaking and it stops instantly. It's told exactly which
   sentences you heard, so it doesn't assume you heard the rest.
3. **News waits for a quiet moment.** When Claude Code finishes, the co-driver waits until nobody
   has spoken for 2 seconds, and never speaks up unprompted more than once every 20 seconds.
   Updates that pile up are delivered together.
4. **Progress steps are never announced.** "Running tests" shows on the screen strip; ask
   "how's it going?" if you want to hear it.
5. **Short and speakable.** One or two sentences, no code read aloud, one yes-or-no question at a time.
6. **Speech starts fast.** Replies stream sentence by sentence; the first plays while the rest is
   being written.

## Try it without a car

**Scripted drive** (no microphone, no API calls, runs in seconds):

```bash
python scripts/simulate_drive.py docs/drives/commute.txt
```

It prints a timeline in drive time: who spoke when, when Claude Code worked, when the co-driver
chose to speak up, and where you cut it off. See `docs/drives/commute-scripted-run.txt` for a run.
Write your own drives in the same format, e.g. one where you interrupt a lot.

**With the real co-driver and real Claude Code**, on your Mac (costs tokens, runs in real time):

```bash
python scripts/simulate_drive.py docs/drives/commute.txt \
    --brain claude --agent claude --worktree ~/code/KeyPath-car
```

This is the best test of whether the conversation actually feels right, before you're in the car.

**In a browser** with the fake brain and worker:

```bash
CAR_BRIDGE_SECURE_COOKIES=0 scripts/run.sh     # then open http://127.0.0.1:8787
```

## Setup on the Mac Mini

```bash
git clone <this repo> ~/code/car-bridge && cd ~/code/car-bridge
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[claude,speech,dev]'
brew install ffmpeg

scripts/make-worktree.sh ~/code/KeyPath     # creates ~/code/KeyPath-car on car/<date>
cp .env.example .env                         # fill in the token and worktree
```

In `.env`, set `CAR_BRIDGE_BRAIN=claude` and `CAR_BRIDGE_AGENT=claude` for the real thing.

- **Claude credentials:** run `ant auth login` (or set `ANTHROPIC_API_KEY`). Both the co-driver and the worker use it.
- **A natural voice:** System Settings → Accessibility → Spoken Content → System voice → Manage
  Voices, download a Premium voice, and set `CAR_BRIDGE_VOICE`. The default voice is robotic.
- **Model:** the co-driver uses `claude-opus-5-5` at low effort, so replies stay quick. If replies
  feel slow, try `CAR_BRIDGE_CODRIVER_MODEL=claude-haiku-5-5`. Refusal fallbacks are switched on
  (`fallbacks: "default"`), so a rare policy refusal gets retried on another model instead of going silent.

## Reaching the Mac from the car

The Tesla browser can't run Tailscale, so the Mac needs a public HTTPS address. Cloudflare Tunnel
is free and opens no ports on your router:

```bash
brew install cloudflared
cloudflared tunnel login
cloudflared tunnel create car-bridge
cloudflared tunnel route dns car-bridge car.<your-domain>
cloudflared tunnel run --url http://127.0.0.1:8787 car-bridge
```

Add a Cloudflare **Access** policy (one-time email PIN) in front of it as a second lock.

## Safety model

| Layer | What it does |
|---|---|
| Worktree | Claude Code only works in `KeyPath-car` on a `car/…` branch. |
| Never push | `git push`, `rm -rf`, `sudo` and network tools are refused outright. |
| Approval queue | Anything else not on the safe list waits for you, approved on screen when parked. |
| Drive mode | Code is hidden while GPS shows motion, and the server refuses code views unless parked. |
| Login | Long shared token, HttpOnly cookie, rate limiting; add Cloudflare Access for a second factor. |

## First drive: what to test (parked first!)

Open `https://car.<your-domain>/mic-test` in the car first. It needs no login and sends nothing
to the Mac. It checks, one at a time, that the browser gives the page the microphone, runs the
audio engine, plays sound, and reports location, then tells you whether Car Bridge will work there.
If the microphone fails, use your phone's browser instead.


- [ ] Tap **Start co-driver**: the browser asks for the microphone, and you hear a chime.
- [ ] Say something: the orb grows while you talk, turns amber while thinking, and you hear a reply through the car speakers.
- [ ] **Echo:** with the radio off, does the co-driver's own voice trigger "you're talking"? (If so, the orb flickers and it cuts itself off. Tell me and I'll tune the detector.)
- [ ] **Road noise:** at highway speed, does it still notice when you start and stop talking?
- [ ] **Barge-in:** talk over it. It should stop within a fraction of a second.
- [ ] The parked view flips back to drive mode as you pull away (GPS speed).
- [ ] The browser stays usable while moving.

## Development

```bash
pytest       # 29 tests: conductor timing, Claude brain history, server, permissions
```

Dev helpers: `CAR_BRIDGE_FAKE_STT="line one|line two"` replaces speech recognition with scripted
lines, and opening `/?silent` replaces speech output with silent, correctly timed pauses.

| File | What it is |
|---|---|
| `bridge/codriver/conductor.py` | **When** to talk: turn-taking, barge-in, quiet moments |
| `bridge/codriver/brain.py` | **What** to say: `ClaudeBrain` (real) and `ScriptedBrain` (offline) |
| `bridge/codriver/tools.py` | What the co-driver can do: start/stop tasks, check progress, describe changes |
| `bridge/worker.py` | Runs Claude Code tasks in the background and reports events |
| `bridge/agent.py` | `ClaudeAgent` (Claude Agent SDK) and `FakeAgent` |
| `bridge/policy.py`, `approvals.py` | What Claude Code may do unattended; the parked approval queue |
| `bridge/sim.py`, `scripts/simulate_drive.py` | Scripted drives |
| `bridge/static/` | The car UI: open-mic voice detection, sentence playback, parked views |

New to some of this? [LEARNING.md](LEARNING.md) walks through the ideas the simple way first,
side by side with Swift.
