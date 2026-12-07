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

### Starting and ending a drive

- **Welcome back.** When you tap **Start co-driver**, it tells you what finished, failed or is
  waiting for approval since your last drive, then asks what you'd like to work on. Reloading the
  page within 15 minutes counts as the same drive, so you don't hear it twice.
- **Parked summary.** Switch to **Parked** and the **This drive** tab lists each Claude Code task
  from this drive (✓ or ✗ with its spoken result), anything waiting for you, and the changes on
  the branch (uncommitted files and commits).
- **Sound cues**, so you don't need to look: a rising chime when a task is done, a low tone when one
  fails, a double tone when something needs approval, a soft tick every 10 seconds while Claude Code
  is working quietly, and a falling or rising tone when the connection drops (after 4 seconds) or
  comes back. The voice detector ignores the car's own cues.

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
- **Keeping the worker signed in:** an ordinary `claude auth login` expires, and the worker
  stops with it. Run `scripts/save-claude-token.py` once, in a terminal on the Mac: it runs
  `claude setup-token`, you approve the sign-in in the browser, and the long-lived token is
  checked and saved to `~/.config/car-bridge/claude-oauth-token` (mode 600) without being
  shown. `scripts/run.sh` passes it to Claude Code as `CLAUDE_CODE_OAUTH_TOKEN`. Set
  `CAR_BRIDGE_CLAUDE_TOKEN_FILE` to keep it somewhere else.
- **A natural voice:** set `CAR_BRIDGE_TTS=elevenlabs` to speak with
  [ElevenLabs](https://elevenlabs.io). It needs `ELEVENLABS_API_KEY`, either in the service's
  environment or in a sops-encrypted dotenv file named by `CAR_BRIDGE_SECRETS_FILE`.
  `CAR_BRIDGE_ELEVENLABS_VOICE` picks the voice (default "River"). If ElevenLabs fails (no
  network, a bad key, a usage limit), that reply is spoken with the macOS voice instead.
- **The macOS voice** (`CAR_BRIDGE_TTS=say`, also the fallback): System Settings →
  Accessibility → Spoken Content → System voice → Manage Voices, download a Premium voice, and
  set `CAR_BRIDGE_VOICE`. The default voice is robotic.
- **State folder:** sign-in keys and the drive journal are kept in `~/.local/state/car-bridge`
  (set `CAR_BRIDGE_STATE_DIR` to move it). `session-key` (mode 600) signs the 90-day sign-in
  cookies; delete it, or change the access token, to sign every device out. `journal.jsonl`
  (mode 600) records drive starts and finished tasks for "welcome back" and the summary.
- **Model:** the co-driver uses `claude-opus-5-5` at low effort, so replies stay quick. If replies
  feel slow, try `CAR_BRIDGE_CODRIVER_MODEL=claude-haiku-5-5`. Refusal fallbacks are switched on
  (`fallbacks: "default"`), so a rare policy refusal gets retried on another model instead of going silent.

## Reaching the Mac from the car

The Tesla can't install apps, so its browser can't join your tailnet. The Mac needs an HTTPS
address the car can reach. There are two good ways to get one. Neither opens a port on your
router.

| | Tailscale Funnel | Cloudflare Tunnel |
|---|---|---|
| Best if | You already use Tailscale | You want a second lock in front of the login |
| You need | Tailscale on the Mac | A domain on Cloudflare |
| Address | `https://<mac-name>.<tailnet>.ts.net` | `https://car.<your-domain>` |
| Locks | The Car Bridge token | The token, plus Cloudflare Access (email PIN) |

### Option 1: Tailscale Funnel

Funnel publishes one port on the Mac at your tailnet's public HTTPS address. Tailscale handles
the certificate.

1. In the [Tailscale admin console](https://login.tailscale.com/admin/dns), make sure
   **MagicDNS** and **HTTPS Certificates** are on.
2. On the Mac, with Car Bridge running on port 8787:

   ```bash
   tailscale funnel --bg 8787
   tailscale funnel status          # shows the public https:// address
   ```

   The first time, the command prints a link to allow Funnel for this Mac in your tailnet
   policy. Open it, approve, and run the command again. A new address can take a few minutes to
   appear in public DNS.

   If `tailscale` isn't found, turn on the command-line tool in the Tailscale app's settings,
   or install it with `brew install tailscale`.
3. In the car, open `https://<mac-name>.<tailnet>.ts.net/mic-test` first, then the main page.

To stop publishing it:

```bash
tailscale funnel reset
```

**What to know:** a Funnel address is on the public internet. Anyone who finds it sees the
login page, and the long `CAR_BRIDGE_TOKEN` is the only lock. Repeated wrong tokens lock
*everyone* out for 10 minutes, so a stranger guessing can block you, but can't get in. If that
trade-off bothers you, run Funnel only while you drive (`--bg` keeps it running; `reset` turns it
off), or use Cloudflare below.

### Option 2: Cloudflare Tunnel and Access

```bash
brew install cloudflared
cloudflared tunnel login
cloudflared tunnel create car-bridge
cloudflared tunnel route dns car-bridge car.<your-domain>
cloudflared tunnel run --url http://127.0.0.1:8787 car-bridge
```

Then add a Cloudflare **Access** policy (one-time email PIN) in front of it. Strangers never
reach the Car Bridge login page at all.

### Why not a phone hotspot with Tailscale?

Devices on a phone's hotspot don't go through the phone's VPN, on iPhone or on Android. A travel
router in the car that runs Tailscale could work, but it's another box to power and set up.

## Safety model

| Layer | What it does |
|---|---|
| Worktree | Claude Code only works in `KeyPath-car` on a `car/…` branch. |
| Never push | `git push`, `rm -rf`, `sudo` and network tools are refused outright. |
| Approval queue | Anything else not on the safe list waits for you, approved on screen when parked. |
| Drive mode | Code is hidden while GPS shows motion, and the server refuses code views unless parked. |
| Login | Long shared token, HttpOnly signed cookie (90 days), rate limiting. Cloudflare Access adds a second factor; Funnel has none, so the token is the only lock. |
| Phone pairing | The car shows a QR code and a 4-digit check code. Only a phone that is already signed in can approve it, the codes must match, and each code expires in 5 minutes and works once. |

## First drive: what to test (parked first!)

Open `/mic-test` on your address (Funnel or Cloudflare) in the car first. It needs no login and sends nothing
to the Mac. It checks, one at a time, that the browser gives the page the microphone, runs the
audio engine, plays sound, and reports location, then tells you whether Car Bridge will work there.
If the microphone fails, use your phone's browser instead.

**Signing the car in.** The car's sign-in page shows a QR code. Scan it with your phone: if the phone
isn't signed in yet, it asks once for the access token (your password manager can fill it), then shows
a 4-digit code. Check it matches the car's and tap **Sign in the car**. The car stays signed in for
90 days, renewed each time you use it. **Type the access token instead** is still there as a fallback.

- [ ] Tap **Start co-driver**: the browser asks for the microphone, and you hear a chime.
- [ ] Say something: the orb grows while you talk, turns amber while thinking, and you hear a reply through the car speakers.
- [ ] **Echo:** with the radio off, does the co-driver's own voice trigger "you're talking"? (If so, the orb flickers and it cuts itself off. Tell me and I'll tune the detector.)
- [ ] **Road noise:** at highway speed, does it still notice when you start and stop talking?
- [ ] **Barge-in:** talk over it. It should stop within a fraction of a second.
- [ ] The parked view flips back to drive mode as you pull away (GPS speed).
- [ ] The browser stays usable while moving.

## Development

```bash
pytest       # 69 tests, run in parallel and random order (pytest-xdist, pytest-randomly)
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
| `bridge/sessions.py` | Signed 90-day sign-in cookies and phone pairing |
| `bridge/journal.py` | The drive journal behind "welcome back" and the parked summary |
| `bridge/sim.py`, `scripts/simulate_drive.py` | Scripted drives |
| `bridge/static/` | The car UI: open-mic voice detection, sentence playback, parked views |

New to some of this? [LEARNING.md](LEARNING.md) walks through the ideas the simple way first,
side by side with Swift.
