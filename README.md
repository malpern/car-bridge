# Car Bridge

Run a Claude Code session on your Mac Mini and drive it from your Tesla's browser.

- **Drive mode:** one big "Tap to talk" button and a few words of status. Claude answers out loud. No code on screen.
- **Parked mode:** the full conversation, the git diff, and the actions Claude held back for your approval.

This is a prototype of **option B** from the in-car research: the car's own screen and microphones, with all the work done on the Mac.

![Drive mode](docs/screenshots/2-drive-working.png)
![Parked: changes](docs/screenshots/5-parked-changes.png)

## How it works

```
 Tesla browser  ──HTTPS──▶  Cloudflare Tunnel  ──▶  Mac Mini: car-bridge (FastAPI)
   │  tap to talk (mic)                                   │  faster-whisper  (speech → text)
   │  hears replies (speakers)                            │  Claude Agent SDK (Claude Code in a worktree)
   │  live status (WebSocket)                             │  macOS `say`     (text → speech)
   └─ GPS speed → hides code while moving                 └─ git diff for the parked review
```

1. You tap the button and talk. The page records until you pause, then sends the audio to the Mac.
2. The Mac transcribes it. "Status", "repeat" and "stop" are answered instantly without Claude.
3. Anything else goes to a long-running Claude Code session in a **separate git worktree** of KeyPath.
4. While Claude works you hear nothing and see a few words ("Running tests"). When it finishes it ends its reply with a two-sentence `<spoken>` summary, which the Mac reads aloud.
5. Risky actions (anything not on the safe list in `bridge/policy.py`) are not run. They're queued, Claude carries on with the rest, and you approve them later on the parked screen. `git push`, `rm -rf`, `sudo` and network tools are always refused.

## Safety model

| Layer | What it does |
|---|---|
| Worktree | Claude only works in `KeyPath-car` on a `car/…` branch, never your main checkout. |
| Never push | `git push` is refused outright; you push from your desk. |
| Approval queue | Unknown or chained shell commands wait for you, when parked. |
| Drive mode | Code views are hidden while GPS shows motion, and the server refuses them unless the page says it's parked. |
| Login | A long shared token, a 30-day HttpOnly cookie and rate limiting. Put Cloudflare Access in front for a second factor. |

The parked check comes from the browser, so it's a guard rail for the UI, not a security boundary.

## Setup on the Mac Mini

```bash
git clone <this repo> ~/code/car-bridge && cd ~/code/car-bridge
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[claude,speech,dev]'
brew install ffmpeg          # faster-whisper uses it to read browser audio

scripts/make-worktree.sh ~/code/KeyPath     # creates ~/code/KeyPath-car on car/<date>
cp .env.example .env                         # fill in CAR_BRIDGE_TOKEN and CAR_BRIDGE_WORKTREE
```

Claude credentials: the Agent SDK uses an Anthropic API key. Run `ant auth login` (or set `ANTHROPIC_API_KEY`). See the [Agent SDK docs](https://code.claude.com/docs/en/agent-sdk).

Try it locally first with the fake agent (no tokens used):

```bash
CAR_BRIDGE_AGENT=fake CAR_BRIDGE_SECURE_COOKIES=0 scripts/run.sh
open http://127.0.0.1:8787
```

Then set `CAR_BRIDGE_AGENT=claude` and `CAR_BRIDGE_SECURE_COOKIES=1`.

## Reaching the Mac from the car

The Tesla browser can't run Tailscale, so the Mac needs a public HTTPS address. Cloudflare Tunnel is free and opens no ports on your router:

```bash
brew install cloudflared
cloudflared tunnel login
cloudflared tunnel create car-bridge
cloudflared tunnel route dns car-bridge car.<your-domain>
cloudflared tunnel run --url http://127.0.0.1:8787 car-bridge
```

Strongly recommended: in the Cloudflare dashboard, add an **Access application** for `car.<your-domain>` with a one-time email PIN. Then a stranger would need your email *and* the token.

## First drive: what to test (parked first!)

These are the unknowns this prototype is meant to answer. Try each one parked, then on a short, familiar route:

- [ ] The page loads in the Tesla browser and stays logged in after the car sleeps.
- [ ] The browser asks for **microphone** permission and recording works (a "Listening…" pulse, then "On it").
- [ ] Replies play through the **car speakers**, even with music on.
- [ ] **Geolocation** reports speed: the parked view should flip back to drive mode as you pull away.
- [ ] The browser stays usable while moving (if Tesla blanks it while driving, we fall back to option A or C).
- [ ] The WebSocket survives LTE handoffs (the dot in the top-left should go green again on its own).

Write down what happens; that tells us whether option B is viable or whether we move to the phone or a Pi.

## Development

```bash
pytest                       # 15 tests, uses the fake agent and a temporary git repo
```

| File | What it is |
|---|---|
| `bridge/app.py` | FastAPI routes, login, WebSocket events, voice commands |
| `bridge/agent.py` | `FakeAgent` and `ClaudeAgent` (Claude Agent SDK) |
| `bridge/policy.py` | What Claude may do unattended |
| `bridge/approvals.py` | The "wait until I'm parked" queue |
| `bridge/speech.py` | Speech in (faster-whisper) and out (macOS `say`) |
| `bridge/review.py` | Git diff for the parked screen |
| `bridge/static/` | The car UI: plain HTML, CSS and JS, no build step |

New to some of this? See [LEARNING.md](LEARNING.md) for Python ↔ Swift comparisons and the "beginner first, then advanced" path.
