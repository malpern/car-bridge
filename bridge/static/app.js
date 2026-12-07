// Car Bridge – the page that runs in the Tesla browser.
//
// Plain JavaScript, no build step. Sections:
//   1. Mode (drive / parked)        4. Speaking (sentence queue, barge-in)
//   2. Live events                  5. Parked views
//   3. Listening (open mic + VAD)   6. Start-up

const $ = (id) => document.getElementById(id);
// Dev/testing: open /?silent to replace speech with silent, correctly timed pauses.
const SILENT_TTS = new URLSearchParams(location.search).has("silent");
const state = {
  mode: "drive",
  manualParked: false,
  speedMps: null,
  caps: { server_stt: false, server_tts: false },
  running: false,    // the co-driver session is on (mic open)
  paused: false,     // you tapped the wave to mute the mic
  codriver: "idle",  // idle | listening | thinking | speaking (from the server)
};

// ---------------------------------------------------------------------------
// 1. Mode. Parked view only when you said so AND GPS doesn't show motion.
// ---------------------------------------------------------------------------
const MOVING_MPS = 1.5; // about 3 mph

const isMoving = () => state.speedMps !== null && state.speedMps > MOVING_MPS;

function updateMode() {
  if (isMoving()) state.manualParked = false;
  document.body.dataset.moving = isMoving() ? "yes" : "no";
  const next = state.manualParked ? "parked" : "drive";
  if (next !== state.mode) {
    state.mode = next;
    document.body.dataset.mode = next;
    $("mode-badge").textContent = next === "parked" ? "PARKED" : "DRIVE MODE";
    if (next === "parked") { openTab("summary"); loadParkedViews(); }
  }
}

function showMotionWarning() {
  $("motion-warning").hidden = false;
  setTimeout(() => ($("motion-warning").hidden = true), 8000);
}

if ("geolocation" in navigator) {
  navigator.geolocation.watchPosition(
    (pos) => { state.speedMps = pos.coords.speed; updateMode(); },
    showMotionWarning,
    { enableHighAccuracy: true, maximumAge: 2000 },
  );
} else {
  showMotionWarning();
}

$("parked-btn").onclick = () => {
  if (isMoving()) return;
  state.manualParked = true;
  updateMode();
};
$("drive-btn").onclick = () => { state.manualParked = false; updateMode(); };
// The "waiting" badge takes you straight to Approvals, if you're stopped.
$("pending-badge").onclick = () => {
  if (isMoving()) return;
  state.manualParked = true;
  updateMode();
  openTab("approvals");
};

async function api(path, options = {}) {
  const headers = { "X-Car-Mode": state.mode, ...(options.headers || {}) };
  const resp = await fetch(path, { ...options, headers });
  if (resp.status === 401) { location.reload(); throw new Error("logged out"); }
  return resp;
}

const postJSON = (path, body) => api(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
});

// ---------------------------------------------------------------------------
// 2. Live events over a WebSocket, with automatic reconnect.
// ---------------------------------------------------------------------------
let socket = null;
let retryMs = 1000;

function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${proto}://${location.host}/ws`);
  socket.onopen = () => { retryMs = 1000; setConn(true); connectionBack(); };
  socket.onclose = () => { setConn(false); connectionLost(); setTimeout(connect, retryMs); retryMs = Math.min(retryMs * 2, 15000); };
  socket.onmessage = (msg) => handleEvent(JSON.parse(msg.data));
}

function setConn(on) {
  $("conn-dot").classList.toggle("on", on);
  $("conn-text").textContent = on ? "mac mini" : "reconnecting…";
}

setInterval(() => { if (socket && socket.readyState === 1) socket.send("ping"); }, 25000);

function handleEvent(event) {
  switch (event.type) {
    case "say": enqueueSentence(event.utterance_id, event.seq, event.text); break;
    case "say_end": markUtteranceEnd(event.utterance_id, event.count); break;
    case "speech_cancel": cancelUtterance(event.utterance_id); break;
    case "codriver_state": state.codriver = event.state; renderState(); break;
    case "transcript": addMessage(event.who === "driver" ? "you" : "claude", event.text); break;
    case "worker_started":
      setWorker("busy", "Starting");
      addMessage("status", `Claude Code started: ${event.task}`);
      break;
    case "worker_status":
      setWorker(event.text === "Idle" ? "idle" : "busy", event.text);
      break;
    case "worker_done":
      setWorker("idle", "Done");
      addMessage("worker", event.full);
      playCue(event.ok === false ? "failed" : "done");
      break;
    case "approval": playCue("approval"); refreshApprovals(); break;
    case "approval_resolved": refreshApprovals(); break;
  }
}

function setWorker(kind, text) {
  document.body.dataset.worker = kind;
  const t = text.toLowerCase();
  $("worker-text").textContent = t.length > 40 ? t.slice(0, 38) + "…" : t;
}

// Drive mode shows a waveform, one lowercase word and a status bar. Colour and
// motion say what's happening; the words are only there for a passenger.
const STATE_WORDS = { off: "", paused: "paused", you: "hearing you", listening: "listening", thinking: "thinking", speaking: "speaking" };

function renderState() {
  let s;
  if (!state.running) s = "off";
  else if (state.paused) s = "paused";
  else if (vad.inSpeech) s = "you";
  else s = player.active() ? "speaking" : state.codriver === "thinking" ? "thinking" : "listening";
  document.body.dataset.state = s;
  $("state-word").textContent = STATE_WORDS[s];
  $("hint").textContent = s === "off" ? "" : s === "paused" ? "tap the wave to resume" : "tap the wave to pause";
}

// The waveform: thin bars that follow your voice while listening, ripple while the
// co-driver speaks, and sweep while it thinks.
const WAVE_BARS = 56;
const wave = { bars: [], levels: new Array(WAVE_BARS).fill(0) };

function buildWave() {
  const box = $("wave");
  for (let i = 0; i < WAVE_BARS; i++) {
    const bar = document.createElement("span");
    box.appendChild(bar);
    wave.bars.push(bar);
  }
  requestAnimationFrame(drawWave);
}

function pushLevel(rms) {
  // Above the road-noise floor, compressed so quiet speech still shows.
  const level = Math.sqrt(Math.max(0, rms - vad.noiseFloor) / 0.12);
  wave.levels.push(Math.min(1, level));
  wave.levels.shift();
}

function drawWave(now) {
  const s = document.body.dataset.state;
  const n = wave.bars.length;
  for (let i = 0; i < n; i++) {
    const x = i / (n - 1);
    const taper = 0.3 + 0.7 * Math.sin(Math.PI * x); // calmer at the edges
    let h;
    if (s === "you" || s === "listening") {
      h = 0.05 + 0.95 * wave.levels[i];
    } else if (s === "speaking") {
      h = 0.12 + 0.55 * Math.abs(Math.sin(now / 170 + i * 0.5)) * (0.55 + 0.45 * Math.sin(now / 430 + i * 0.23));
    } else if (s === "thinking") {
      const head = ((now / 1100) % 1.5) - 0.25;
      h = 0.05 + 0.45 * Math.exp(-((x - head) ** 2) / 0.006);
    } else {
      h = 0.03;
    }
    wave.bars[i].style.transform = `scaleY(${Math.max(0.03, h * taper).toFixed(3)})`;
  }
  requestAnimationFrame(drawWave);
}

// ---------------------------------------------------------------------------
// 3. Listening: the mic stays open. A simple voice detector finds where you
//    start and stop talking; each utterance goes to the Mac as a small WAV.
// ---------------------------------------------------------------------------
const vad = {
  inSpeech: false,
  noiseFloor: 0.01,   // adapts to road noise
  loudFrames: 0,
  quietMs: 0,
  speechMs: 0,
  preRoll: [],        // last ~400 ms, so the first syllable isn't cut off
  frames: [],         // the current utterance
  pending: [],        // samples waiting to fill a 20 ms frame
};
let audioCtx = null;

$("start").onclick = startCoDriver;
buildWave();
$("orb").onclick = () => { state.paused = !state.paused; if (state.paused) endUtterance(true); renderState(); };

async function startCoDriver() {
  // One tap is required: browsers only allow mic and audio after a gesture.
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    audioCtx = new AudioContext();
    await audioCtx.audioWorklet.addModule("/static/mic-worklet.js");
    const tap = new AudioWorkletNode(audioCtx, "mic-tap");
    audioCtx.createMediaStreamSource(stream).connect(tap);
    tap.port.onmessage = (e) => onSamples(e.data);
  } catch (err) {
    if (!startBrowserRecognition()) {
      $("hint").textContent = "This browser won't share the microphone.";
      return;
    }
  }
  state.running = true;
  $("start").hidden = true;
  $("orb").hidden = false;
  $("state-line").hidden = false;
  $("worker-strip").hidden = false;
  chime(880);
  renderState();
  postJSON("/api/drive/start", {}); // "welcome back": the co-driver says where things stand
}

function onSamples(samples) {
  // Group the audio thread's 128-sample chunks into 20 ms frames.
  vad.pending.push(samples);
  const frameSize = Math.round(audioCtx.sampleRate * 0.02);
  let total = vad.pending.reduce((n, c) => n + c.length, 0);
  while (total >= frameSize) {
    const frame = new Float32Array(frameSize);
    let filled = 0;
    while (filled < frameSize) {
      const chunk = vad.pending[0];
      const take = Math.min(chunk.length, frameSize - filled);
      frame.set(chunk.subarray(0, take), filled);
      filled += take;
      if (take === chunk.length) vad.pending.shift(); else vad.pending[0] = chunk.subarray(take);
    }
    total -= frameSize;
    onFrame(frame);
  }
}

function onFrame(frame) {
  if (state.paused) return;
  const rms = Math.sqrt(frame.reduce((s, x) => s + x * x, 0) / frame.length);
  pushLevel(rms);
  // Our own sound cues are not the driver talking.
  if (!vad.inSpeech && performance.now() < cueQuietUntil) return;
  // Be harder to trigger while we're talking, in case the car speakers leak into the mic.
  const factor = player.active() ? 4.5 : 3.0;
  const threshold = Math.max(0.012, vad.noiseFloor * factor);
  const loud = rms > threshold;

  if (!vad.inSpeech) {
    vad.noiseFloor = 0.95 * vad.noiseFloor + 0.05 * rms;
    vad.preRoll.push(frame);
    if (vad.preRoll.length > 20) vad.preRoll.shift();
    vad.loudFrames = loud ? vad.loudFrames + 1 : 0;
    if (vad.loudFrames >= 3) startUtterance();
    return;
  }

  vad.frames.push(frame);
  vad.speechMs += 20;
  vad.quietMs = loud ? 0 : vad.quietMs + 20;
  if (vad.quietMs >= 800 || vad.speechMs >= 30000) endUtterance(false);
}

function startUtterance() {
  vad.inSpeech = true;
  vad.frames = vad.preRoll.slice();
  vad.preRoll = [];
  vad.quietMs = 0;
  vad.speechMs = 0;
  // Barge-in: stop talking the instant the driver starts.
  const interrupted = player.stopAll();
  postJSON("/api/speaking", interrupted || {});
  renderState();
}

async function endUtterance(discard) {
  if (!vad.inSpeech) return;
  vad.inSpeech = false;
  const frames = vad.frames;
  vad.frames = [];
  renderState();
  const spokeMs = vad.speechMs - vad.quietMs;
  if (discard || spokeMs < 250) {
    postJSON("/api/text", { text: "" }); // just noise: release the "driver is talking" state
    return;
  }
  const form = new FormData();
  form.append("audio", encodeWav(frames, audioCtx.sampleRate), "utterance.wav");
  try {
    const resp = await api("/api/utterance", { method: "POST", body: form });
    if (!resp.ok) throw new Error(resp.status);
  } catch (err) {
    player.sayLocal("Sorry, that didn't go through.");
  }
}

// 16 kHz mono 16-bit WAV: small to upload, exactly what Whisper wants.
function encodeWav(frames, inputRate) {
  const rate = 16000;
  const input = new Float32Array(frames.reduce((n, f) => n + f.length, 0));
  let offset = 0;
  for (const f of frames) { input.set(f, offset); offset += f.length; }
  const ratio = inputRate / rate;
  const length = Math.floor(input.length / ratio);
  const buffer = new ArrayBuffer(44 + length * 2);
  const view = new DataView(buffer);
  const write = (o, s) => [...s].forEach((c, i) => view.setUint8(o + i, c.charCodeAt(0)));
  write(0, "RIFF"); view.setUint32(4, 36 + length * 2, true); write(8, "WAVE");
  write(12, "fmt "); view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, rate, true); view.setUint32(28, rate * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  write(36, "data"); view.setUint32(40, length * 2, true);
  for (let i = 0; i < length; i++) {
    const s = Math.max(-1, Math.min(1, input[Math.floor(i * ratio)]));
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buffer], { type: "audio/wav" });
}

// Fallback when the Mac has no speech-to-text: the browser's own recognizer.
function startBrowserRecognition() {
  const Recognizer = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognizer) return false;
  const rec = new Recognizer();
  rec.lang = "en-US";
  rec.continuous = true;
  rec.onspeechstart = () => postJSON("/api/speaking", player.stopAll() || {});
  rec.onresult = (e) => {
    const result = e.results[e.results.length - 1];
    if (result.isFinal) postJSON("/api/text", { text: result[0].transcript });
  };
  rec.onend = () => { if (state.running && !state.paused) rec.start(); };
  rec.start();
  return true;
}

// ---------------------------------------------------------------------------
// 4. Speaking. Sentences arrive one at a time; each plays as soon as it's
//    ready while the next is fetched. Barge-in stops everything instantly and
//    tells the Mac how many sentences you actually heard.
// ---------------------------------------------------------------------------
const player = {
  queue: [],            // [{utt, seq, clip}]
  current: null,        // {utt, seq, clip}
  heard: new Map(),     // utt -> sentences fully played
  ends: new Map(),      // utt -> total sentences (from say_end)
  cancelled: new Set(),

  active() { return this.current !== null || this.queue.length > 0; },

  stopAll() {
    const item = this.current || this.queue[0];
    if (!item) return null;
    const info = { utterance_id: item.utt, heard: this.heard.get(item.utt) || 0 };
    if (this.current) this.current.clip.stop();
    this.queue.forEach((q) => q.clip.stop());
    this.cancelled.add(item.utt);
    this.queue = [];
    this.current = null;
    renderState();
    return info;
  },

  sayLocal(text) { makeClip(text).play(); },
};

function enqueueSentence(utt, seq, text) {
  if (player.cancelled.has(utt) || !state.running) return;
  player.queue.push({ utt, seq, clip: makeClip(text) }); // starts fetching audio now
  playNext();
}

function markUtteranceEnd(utt, count) {
  player.ends.set(utt, count);
  maybeReportPlayed(utt);
}

function cancelUtterance(utt) {
  player.cancelled.add(utt);
  if (player.current && player.current.utt === utt) player.current.clip.stop();
  player.queue = player.queue.filter((q) => q.utt !== utt);
}

async function playNext() {
  if (player.current || !player.queue.length) return;
  const item = player.queue.shift();
  player.current = item;
  renderState();
  const finished = await item.clip.play();
  if (finished && !player.cancelled.has(item.utt)) {
    player.heard.set(item.utt, (player.heard.get(item.utt) || 0) + 1);
    maybeReportPlayed(item.utt);
  }
  if (player.current === item) player.current = null;
  renderState();
  playNext();
}

function maybeReportPlayed(utt) {
  const total = player.ends.get(utt);
  if (total !== undefined && (player.heard.get(utt) || 0) >= total && !player.cancelled.has(utt)) {
    player.cancelled.add(utt); // report once
    postJSON("/api/played", { utterance_id: utt });
  }
}

// A clip plays one sentence. play() resolves true if it finished, false if stopped.
// A safety timer resolves it anyway if the browser never reports the end
// (some speech engines silently do nothing), so the queue can't get stuck.
function makeClip(text) {
  const expectedMs = (text.split(/\s+/).length / 2.6) * 1000 + 2500;
  let resolve = null;
  let timer = null;
  const done = (value) => {
    clearTimeout(timer);
    if (resolve) { const r = resolve; resolve = null; r(value); }
  };
  const begin = (r) => { resolve = r; timer = setTimeout(() => done(true), expectedMs); };

  if (SILENT_TTS) {  // dev mode: "speak" silently for as long as the sentence would take
    return {
      play() { return new Promise((r) => { resolve = r; timer = setTimeout(() => done(true), expectedMs - 2500); }); },
      stop() { done(false); },
    };
  }

  if (state.caps.server_tts) {
    const audio = new Audio(`/api/tts?text=${encodeURIComponent(text)}`);
    audio.preload = "auto";
    return {
      play() {
        return new Promise((r) => {
          begin(r);
          audio.onended = () => done(true);
          audio.onerror = () => done(true);
          audio.play().catch(() => done(true));
        });
      },
      stop() { audio.pause(); done(false); },
    };
  }
  return {
    play() {
      return new Promise((r) => {
        begin(r);
        if (!("speechSynthesis" in window)) return;
        const u = new SpeechSynthesisUtterance(text);
        u.rate = 1.05;
        u.onend = () => done(true);
        u.onerror = () => done(true);
        speechSynthesis.speak(u);
      });
    },
    stop() { if ("speechSynthesis" in window) speechSynthesis.cancel(); done(false); },
  };
}

// Short tones so you know the session started without looking.
function chime(freq = 740) {
  try {
    const ctx = audioCtx || new AudioContext();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.15, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.18);
    osc.connect(gain).connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.2);
  } catch (_) { /* audio not allowed yet */ }
}

// Sound cues: you know what Claude Code is doing without looking or listening
// to words. Quiet, short, and only once the co-driver is on.
const CUES = {
  done:     { wave: "sine",     gain: 0.12, notes: [[660, 0, 0.14], [880, 0.13, 0.22]] },
  failed:   { wave: "triangle", gain: 0.14, notes: [[440, 0, 0.18], [311, 0.17, 0.3]] },
  approval: { wave: "sine",     gain: 0.10, notes: [[740, 0, 0.1], [740, 0.16, 0.12]] },
  lost:     { wave: "triangle", gain: 0.12, notes: [[262, 0, 0.4]] },
  back:     { wave: "sine",     gain: 0.10, notes: [[523, 0, 0.1], [784, 0.09, 0.16]] },
  tick:     { wave: "sine",     gain: 0.035, notes: [[1320, 0, 0.035]] },
};
let cueQuietUntil = 0;

function playCue(name) {
  const cue = CUES[name];
  if (!cue || !audioCtx || !state.running) return;
  const t0 = audioCtx.currentTime + 0.02;
  let end = 0;
  for (const [freq, at, dur] of cue.notes) {
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.type = cue.wave;
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.0001, t0 + at);
    gain.gain.exponentialRampToValueAtTime(cue.gain, t0 + at + 0.012);
    gain.gain.exponentialRampToValueAtTime(0.0001, t0 + at + dur);
    osc.connect(gain).connect(audioCtx.destination);
    osc.start(t0 + at);
    osc.stop(t0 + at + dur + 0.02);
    end = Math.max(end, at + dur);
  }
  cueQuietUntil = performance.now() + end * 1000 + 200;
}

// A soft tick every 10 s while Claude Code works and nobody is talking, so
// silence never leaves you wondering whether it stalled.
setInterval(() => {
  const quiet = state.codriver === "idle" && !vad.inSpeech && !player.active();
  if (document.body.dataset.worker === "busy" && quiet && !state.paused) playCue("tick");
}, 10000);

// Connection: a low tone if the Mac is unreachable for 4 s (a dead zone), and a
// bright one when it's back. Short blips stay silent.
let lostTimer = null;
let lostCuePlayed = false;
function connectionLost() {
  if (lostTimer || lostCuePlayed) return;
  lostTimer = setTimeout(() => { lostTimer = null; lostCuePlayed = true; playCue("lost"); }, 4000);
}
function connectionBack() {
  clearTimeout(lostTimer);
  lostTimer = null;
  if (lostCuePlayed) playCue("back");
  lostCuePlayed = false;
}

// ---------------------------------------------------------------------------
// 5. Parked views. Everything uses textContent, never innerHTML.
// ---------------------------------------------------------------------------
const LABELS = { claude: "Co-driver", worker: "Claude Code" };

function addMessage(kind, text, follow = false) {
  if (!text) return;
  const el = document.createElement("div");
  el.className = `msg ${kind}`;
  if (kind === "status") {
    el.appendChild(taskLine(text));
  } else {
    if (LABELS[kind]) {
      const label = document.createElement("div");
      label.className = "label";
      label.textContent = LABELS[kind];
      el.appendChild(label);
    }
    const body = document.createElement("div");
    body.className = "body";
    if (kind === "you") body.textContent = text;
    else { body.classList.add("md"); body.appendChild(renderMarkdown(text)); }
    el.appendChild(body);
  }
  const box = $("conversation");
  const empty = $("conv-empty");
  if (empty) empty.remove();
  // Only follow new messages if you're already at the bottom, so reading
  // something further up isn't yanked away.
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  box.appendChild(el);
  if (atBottom || follow) box.scrollTop = box.scrollHeight;
}

// "Claude Code started: <long task>" as one short line; tap to see all of it.
function taskLine(text) {
  const prefix = "Claude Code started: ";
  const task = text.startsWith(prefix) ? text.slice(prefix.length) : text;
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  const what = document.createElement("span");
  what.className = "what";
  what.textContent = text.startsWith(prefix) ? "Sent to Claude Code" : "Note";
  const body = document.createElement("span");
  body.className = "task";
  body.textContent = task;
  summary.append(what, body);
  details.appendChild(summary);
  return details;
}

// A small, safe Markdown renderer: paragraphs, headings, lists, tables, code,
// **bold** and `code`. It builds DOM nodes with textContent, never innerHTML.
function renderMarkdown(text) {
  const frag = document.createDocumentFragment();
  const lines = text.replace(/\r/g, "").split("\n");
  const LIST = /^\s*([-*•]|\d+[.)])\s+(.*)$/;
  const isRow = (l) => /^\s*\|.*\|\s*$/.test(l);
  const isRule = (l) => /^\s*\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{0,}:?\s*\|?\s*$/.test(l);
  const blockStart = (l, next) =>
    /^\s*```/.test(l) || /^#{1,6}\s/.test(l) || LIST.test(l) || (isRow(l) && next !== undefined && isRule(next));
  const node = (tag, cls) => { const n = document.createElement(tag); if (cls) n.className = cls; return n; };
  const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());

  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }

    if (/^\s*```/.test(line)) {
      const buf = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) buf.push(lines[i++]);
      i++;
      const pre = node("pre");
      pre.textContent = buf.join("\n");
      frag.appendChild(pre);
      continue;
    }

    const heading = line.match(/^#{1,6}\s+(.*)$/);
    if (heading) {
      const h = node("div", "md-h");
      appendInline(h, heading[1]);
      frag.appendChild(h);
      i++;
      continue;
    }

    if (isRow(line) && i + 1 < lines.length && isRule(lines[i + 1])) {
      const wrap = node("div", "table-wrap");
      const table = node("table");
      const head = node("tr");
      for (const c of cells(line)) { const th = node("th"); appendInline(th, c); head.appendChild(th); }
      table.appendChild(head);
      i += 2;
      while (i < lines.length && isRow(lines[i])) {
        const tr = node("tr");
        for (const c of cells(lines[i])) { const td = node("td"); appendInline(td, c); tr.appendChild(td); }
        table.appendChild(tr);
        i++;
      }
      wrap.appendChild(table);
      frag.appendChild(wrap);
      continue;
    }

    const item = line.match(LIST);
    if (item) {
      const ordered = /\d/.test(item[1]);
      const list = node(ordered ? "ol" : "ul");
      while (i < lines.length) {
        const m = lines[i].match(LIST);
        if (m && /\d/.test(m[1]) === ordered) {
          const li = node("li");
          li.dataset.text = m[2];
          list.appendChild(li);
          i++;
        } else if (lines[i].trim() && /^\s{2,}/.test(lines[i]) && list.lastChild) {
          list.lastChild.dataset.text += " " + lines[i].trim(); // wrapped item
          i++;
        } else break;
      }
      for (const li of list.children) { appendInline(li, li.dataset.text); delete li.dataset.text; }
      frag.appendChild(list);
      continue;
    }

    const para = [];
    while (i < lines.length && lines[i].trim() && !(para.length && blockStart(lines[i], lines[i + 1]))) {
      para.push(lines[i].trim());
      i++;
    }
    const p = node("p");
    appendInline(p, para.join(" "));
    frag.appendChild(p);
  }
  return frag;
}

// Code that may wrap, but only between words: never after the hyphen in "--flag"
// or "rev-list". Each word is a no-wrap span; the spaces stay plain text.
function setCodeWords(el, text) {
  el.textContent = "";
  for (const piece of text.split(/(\s+)/)) {
    if (!piece) continue;
    if (/^\s+$/.test(piece)) { el.appendChild(document.createTextNode(piece)); continue; }
    const w = document.createElement("span");
    w.className = "word";
    w.textContent = piece;
    el.appendChild(w);
  }
}

function appendInline(parent, text) {
  for (const part of text.split(/(`[^`]+`|\*\*[^*]+\*\*)/g)) {
    if (!part) continue;
    if (part.startsWith("`") && part.endsWith("`") && part.length > 1) {
      const code = document.createElement("code");
      const raw = part.slice(1, -1);
      if (raw.length > 36) {
        code.className = "long";
        setCodeWords(code, raw);
      } else {
        code.textContent = raw;
      }
      parent.appendChild(code);
    } else if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      const b = document.createElement("strong");
      b.textContent = part.slice(2, -2);
      parent.appendChild(b);
    } else {
      // Plain links "[text](url)" read as just their text in the car.
      parent.appendChild(document.createTextNode(part.replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")));
    }
  }
}

function openTab(name) {
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  document.querySelectorAll(".panel").forEach((p) => (p.hidden = p.id !== `tab-${name}`));
  if (name === "conversation") requestAnimationFrame(scrollToNewest);
  if (name === "changes") loadChanges();
  if (name === "approvals") refreshApprovals();
  if (name === "summary") loadSummary();
}
document.querySelectorAll(".tab").forEach((tab) => { tab.onclick = () => openTab(tab.dataset.tab); });

$("text-form").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("text-input").value.trim();
  if (!text) return;
  $("text-input").value = "";
  await postJSON("/api/text", { text });
};

$("stop-btn").onclick = () => api("/api/interrupt", { method: "POST" });
$("refresh-changes").onclick = () => loadChanges();

function scrollToNewest() { const box = $("conversation"); box.scrollTop = box.scrollHeight; }
function loadParkedViews() { requestAnimationFrame(scrollToNewest); loadSummary(); loadChanges(); refreshApprovals(); }

// "This drive": what happened since you started the co-driver, first thing when you park.
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

function minutesText(seconds) {
  const m = Math.round(seconds / 60);
  if (m < 60) return `${m} min`;
  return `${Math.floor(m / 60)} h ${m % 60} min`;
}

async function loadSummary() {
  if (state.mode !== "parked") return;
  const resp = await api("/api/drive/summary");
  if (!resp.ok) return;
  const data = await resp.json();
  const box = $("summary");
  box.textContent = "";

  const head = el("div");
  head.append(el("h2", "", "This drive"));
  head.append(el("div", "sum-sub", data.started_at
    ? `Started ${minutesText(data.now - data.started_at)} ago`
    : "Start the co-driver in drive mode, and what happens shows up here."));
  box.appendChild(head);

  const work = el("div", "sum-card");
  work.append(el("div", "label", "Claude Code"));
  if (data.worker_busy) work.append(el("div", "", `Still working on: ${data.worker_task.slice(0, 240)}`));
  for (const t of data.tasks) {
    const row = el("div", "sum-task");
    row.append(el("span", t.ok ? "mark-ok" : "mark-fail", t.ok ? "✓" : "✗"));
    const what = el("div", "what", t.task.length > 200 ? t.task.slice(0, 198) + "…" : t.task);
    if (t.spoken) what.append(el("span", "said", t.spoken));
    row.append(what);
    work.append(row);
  }
  if (!data.worker_busy && !data.tasks.length) work.append(el("div", "muted", "No tasks this drive."));
  box.appendChild(work);

  if (data.approvals.length) {
    const wait = el("div", "sum-card waiting");
    wait.append(el("div", "label", "Waiting for you"));
    for (const a of data.approvals.slice(0, 5)) wait.append(el("div", "", a.summary));
    const go = el("button", "", `Review ${data.approvals.length} approval${data.approvals.length === 1 ? "" : "s"}`);
    go.onclick = () => openTab("approvals");
    wait.append(go);
    box.appendChild(wait);
  }

  if (data.git) {
    const ch = el("div", "sum-card changes");
    ch.append(el("div", "label", `Changes on ${data.git.branch}`));
    ch.append(el("div", "", data.git.uncommitted ? `Uncommitted: ${data.git.uncommitted}` : "Nothing uncommitted."));
    if (data.git.commits.length) {
      const list = el("ul", "sum-commits");
      for (const c of data.git.commits.slice(0, 8)) list.append(el("li", "", c));
      ch.append(el("div", "muted", `${data.git.commits.length} commit${data.git.commits.length === 1 ? "" : "s"} this drive`), list);
    }
    const see = el("button", "", "See the diff");
    see.onclick = () => openTab("changes");
    ch.append(see);
    box.appendChild(ch);
  }
}

async function loadChanges() {
  if (state.mode !== "parked") return;
  const resp = await api("/api/changes");
  const diff = $("diff");
  diff.textContent = "";
  if (!resp.ok) { diff.textContent = (await resp.json()).detail; return; }
  const data = await resp.json();
  $("branch").textContent = data.branch;
  const lines = data.stat.trim().split("\n");
  $("stat-summary").textContent = lines[lines.length - 1] || "no uncommitted changes";
  $("log").textContent = data.log;
  for (const line of data.patch.split("\n")) {
    const span = document.createElement("span");
    if (line.startsWith("diff --git")) span.className = "file";
    else if (line.startsWith("@@")) span.className = "hunk";
    else if (line.startsWith("+") && !line.startsWith("+++")) span.className = "add";
    else if (line.startsWith("-") && !line.startsWith("---")) span.className = "del";
    span.textContent = line + "\n";
    diff.appendChild(span);
  }
  if (data.truncated) diff.appendChild(document.createTextNode("\n… diff truncated …"));
}

async function refreshApprovals() {
  const data = await (await api("/api/state")).json();
  renderApprovals(data.approvals);
}

function renderApprovals(items) {
  const count = items.length;
  $("pending-badge").hidden = count === 0;
  $("pending-badge").textContent = `${count} waiting`;
  $("pending-badge").title = "Show approvals";
  $("approvals-count").textContent = count ? `(${count})` : "";
  const box = $("approvals");
  box.textContent = "";
  if (!count) {
    const e = document.createElement("div");
    e.className = "empty-state";
    const t = document.createElement("div");
    t.className = "empty-title";
    t.textContent = "Nothing waiting";
    e.append(t, "Anything Claude Code holds back for you shows up here.");
    box.appendChild(e);
    return;
  }
  for (const item of items) {
    const card = document.createElement("div");
    card.className = "approval";
    const title = document.createElement("strong");
    title.textContent = item.summary;
    const code = document.createElement("code");
    setCodeWords(code, item.detail);
    const yes = document.createElement("button");
    yes.className = "yes";
    yes.textContent = "Approve & run";
    yes.onclick = () => decide(item.id, true);
    const no = document.createElement("button");
    no.className = "no";
    no.textContent = "Deny";
    no.onclick = () => decide(item.id, false);
    card.append(title, code, yes, no);
    box.appendChild(card);
  }
}

async function decide(id, approve) {
  await postJSON(`/api/approvals/${id}`, { approve });
  refreshApprovals();
}

// ---------------------------------------------------------------------------
// 6. Start-up: load state, replay recent history, connect live events.
// ---------------------------------------------------------------------------
(async function init() {
  const data = await (await api("/api/state")).json();
  state.caps = data.capabilities;
  state.codriver = data.codriver_state;
  setWorker(data.worker_busy ? "busy" : "idle", data.worker_status);
  for (const event of data.history) {
    if (event.type === "transcript") addMessage(event.who === "driver" ? "you" : "claude", event.text, true);
    if (event.type === "worker_started") addMessage("status", `Claude Code started: ${event.task}`, true);
    if (event.type === "worker_done") addMessage("worker", event.full, true);
  }
  renderApprovals(data.approvals);
  renderState();
  connect();
})();
