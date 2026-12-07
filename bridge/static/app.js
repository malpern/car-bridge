// Car Bridge – the page that runs in the Tesla browser.
//
// Plain JavaScript, no build step, so you can edit it and reload.
// Sections: mode (drive/parked), live events, talking, speaking, parked views.

const $ = (id) => document.getElementById(id);
const state = {
  mode: "drive",          // "drive" or "parked"
  manualParked: false,    // you tapped "I'm parked"
  speedMps: null,         // from GPS; null = unknown
  caps: { server_stt: false, server_tts: false },
  listening: false,
  busy: false,
};

// ---------------------------------------------------------------------------
// Mode: the parked view (code, diffs, approvals) is only shown when you've said
// you're parked AND the GPS doesn't show the car moving. Moving always wins.
// ---------------------------------------------------------------------------
const MOVING_MPS = 1.5; // about 3 mph

function isMoving() {
  return state.speedMps !== null && state.speedMps > MOVING_MPS;
}

function updateMode() {
  if (isMoving()) state.manualParked = false;
  const next = state.manualParked ? "parked" : "drive";
  if (next !== state.mode) {
    state.mode = next;
    document.body.dataset.mode = next;
    $("mode-badge").textContent = next === "parked" ? "PARKED" : "DRIVE MODE";
    if (next === "parked") loadParkedViews();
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
  if (isMoving()) return speak("Parked view is available when the car is stopped.");
  state.manualParked = true;
  updateMode();
};
$("drive-btn").onclick = () => { state.manualParked = false; updateMode(); };

// Every API call says which mode we're in; the server refuses code views in drive mode.
async function api(path, options = {}) {
  const headers = { "X-Car-Mode": state.mode, ...(options.headers || {}) };
  const resp = await fetch(path, { ...options, headers });
  if (resp.status === 401) { location.reload(); throw new Error("logged out"); }
  return resp;
}

// ---------------------------------------------------------------------------
// Live events over a WebSocket, with automatic reconnect.
// ---------------------------------------------------------------------------
let socket = null;
let retryMs = 1000;

function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${proto}://${location.host}/ws`);
  socket.onopen = () => { retryMs = 1000; setConn(true); };
  socket.onclose = () => { setConn(false); setTimeout(connect, retryMs); retryMs = Math.min(retryMs * 2, 15000); };
  socket.onmessage = (msg) => handleEvent(JSON.parse(msg.data));
}

function setConn(on) {
  $("conn-dot").classList.toggle("on", on);
  $("conn-text").textContent = on ? "Mac Mini connected" : "Reconnecting…";
}

setInterval(() => { if (socket && socket.readyState === 1) socket.send("ping"); }, 25000);

function handleEvent(event) {
  switch (event.type) {
    case "turn_started":
      setBusy(true);
      addMessage("you", event.text);
      break;
    case "status":
      setStatus(event.text);
      if (event.text === "Ready") setBusy(false);
      else addMessage("status", event.text);
      break;
    case "reply":
      addMessage("claude", event.full, event.spoken);
      speak(event.spoken);
      break;
    case "approval":
      chime();
      speak("One item needs your OK when you're parked.");
      refreshApprovals();
      break;
    case "approval_resolved":
      refreshApprovals();
      break;
  }
}

function setStatus(text) {
  // Drive mode shows only a few words: anything longer is cut.
  $("big-status").textContent = text.length > 40 ? text.slice(0, 38) + "…" : text;
}

function setBusy(busy) {
  state.busy = busy;
  document.body.dataset.busy = String(busy);
}

// ---------------------------------------------------------------------------
// Talking. Tap once to start; recording stops by itself after you pause.
// The Mac transcribes it (server_stt). If the Mac can't, we try the browser's
// own speech recognition, if this browser has one.
// ---------------------------------------------------------------------------
let recorder = null;

$("talk").onclick = () => (state.listening ? stopListening() : startListening());

// A Bluetooth macropad or keyboard can trigger talk with Space or Enter.
document.addEventListener("keydown", (e) => {
  if (state.mode !== "drive") return;
  if (e.code === "Space" || e.code === "Enter" || e.code === "F13") {
    e.preventDefault();
    $("talk").click();
  }
});

function setListening(on) {
  state.listening = on;
  document.body.dataset.listening = String(on);
  $("talk-label").textContent = on ? "Listening…" : "Tap to talk";
}

async function startListening() {
  stopSpeaking();
  if (!state.caps.server_stt && browserRecognizer()) return startBrowserRecognition();
  if (!state.caps.server_stt) return speak("Speech recognition isn't set up on the Mac yet.");

  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch (err) {
    return speak("I can't use the microphone in this browser.");
  }

  const chunks = [];
  recorder = new MediaRecorder(stream);
  recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  recorder.onstop = async () => {
    stream.getTracks().forEach((t) => t.stop());
    setListening(false);
    if (recorder.cancelled) return;
    const blob = new Blob(chunks, { type: recorder.mimeType });
    await sendAudio(blob);
  };
  recorder.start();
  setListening(true);
  chime(880);
  watchForSilence(stream, recorder);
}

function stopListening() {
  if (recorder && recorder.state === "recording") recorder.stop();
}

// Simple voice-activity detection: measure loudness 20x a second. After we've
// heard speech, 1.5 s of quiet ends the recording. Give up after 8 s of silence.
function watchForSilence(stream, rec) {
  const ctx = new AudioContext();
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 1024;
  ctx.createMediaStreamSource(stream).connect(analyser);
  const samples = new Float32Array(analyser.fftSize);
  const started = Date.now();
  let heardSpeech = false;
  let lastLoud = Date.now();

  const timer = setInterval(() => {
    if (rec.state !== "recording") { clearInterval(timer); ctx.close(); return; }
    analyser.getFloatTimeDomainData(samples);
    const rms = Math.sqrt(samples.reduce((sum, s) => sum + s * s, 0) / samples.length);
    const now = Date.now();
    if (rms > 0.02) { heardSpeech = true; lastLoud = now; }
    if (heardSpeech && now - lastLoud > 1500) rec.stop();
    else if (!heardSpeech && now - started > 8000) { rec.cancelled = true; rec.stop(); }
    else if (now - started > 45000) rec.stop();
  }, 50);
}

async function sendAudio(blob) {
  chime(660);
  setStatus("Transcribing…");
  const form = new FormData();
  form.append("audio", blob, "speech.webm");
  try {
    const resp = await api("/api/voice", { method: "POST", body: form });
    const result = await resp.json();
    if (!resp.ok) throw new Error(result.detail || resp.status);
    afterHeard(result);
  } catch (err) {
    setStatus("Ready");
    speak("Sorry, that didn't go through.");
  }
}

function afterHeard(result) {
  if (!state.busy) setStatus(result.handled === "agent" ? "Starting…" : "Ready");
  if (result.speak) speak(result.speak);
}

function browserRecognizer() {
  return window.SpeechRecognition || window.webkitSpeechRecognition;
}

function startBrowserRecognition() {
  const Recognizer = browserRecognizer();
  const rec = new Recognizer();
  rec.lang = "en-US";
  rec.interimResults = false;
  rec.onresult = async (e) => {
    const text = e.results[0][0].transcript;
    const resp = await api("/api/turn", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }),
    });
    afterHeard(await resp.json());
  };
  rec.onend = () => setListening(false);
  rec.onerror = () => { setListening(false); speak("I didn't catch that."); };
  setListening(true);
  chime(880);
  rec.start();
}

// ---------------------------------------------------------------------------
// Speaking. Prefer the Mac's voice (consistent), fall back to the browser's.
// ---------------------------------------------------------------------------
let currentAudio = null;

function speak(text) {
  if (!text) return;
  stopSpeaking();
  if (state.caps.server_tts) {
    currentAudio = new Audio(`/api/tts?text=${encodeURIComponent(text)}`);
    currentAudio.play().catch(() => browserSpeak(text));
  } else {
    browserSpeak(text);
  }
}

function browserSpeak(text) {
  if (!("speechSynthesis" in window)) return;
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.rate = 1.05;
  speechSynthesis.speak(utterance);
}

function stopSpeaking() {
  if (currentAudio) { currentAudio.pause(); currentAudio = null; }
  if ("speechSynthesis" in window) speechSynthesis.cancel();
}

// A short beep so you know listening started/stopped without looking.
function chime(freq = 740) {
  try {
    const ctx = new AudioContext();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.15, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.18);
    osc.connect(gain).connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.2);
    osc.onended = () => ctx.close();
  } catch (_) { /* audio not allowed yet */ }
}

// ---------------------------------------------------------------------------
// Parked views: conversation, changes (git diff), approvals.
// Everything is inserted with textContent, never innerHTML, so code from the
// repository can't inject anything into the page.
// ---------------------------------------------------------------------------
function addMessage(kind, text, spoken) {
  const el = document.createElement("div");
  el.className = `msg ${kind}`;
  el.textContent = text || "";
  if (spoken && kind === "claude") {
    const s = document.createElement("div");
    s.className = "spoken";
    s.textContent = `🔊 ${spoken}`;
    el.appendChild(s);
  }
  const box = $("conversation");
  box.appendChild(el);
  box.scrollTop = box.scrollHeight;
}

document.querySelectorAll(".tab").forEach((tab) => {
  tab.onclick = () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === tab));
    document.querySelectorAll(".panel").forEach((p) => (p.hidden = p.id !== `tab-${tab.dataset.tab}`));
    if (tab.dataset.tab === "changes") loadChanges();
    if (tab.dataset.tab === "approvals") refreshApprovals();
  };
});

$("text-form").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("text-input").value.trim();
  if (!text) return;
  $("text-input").value = "";
  const resp = await api("/api/turn", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }),
  });
  const result = await resp.json();
  if (result.handled !== "agent") addMessage("status", result.speak);
};

$("stop-btn").onclick = () => api("/api/interrupt", { method: "POST" });
$("refresh-changes").onclick = () => loadChanges();

function loadParkedViews() {
  loadChanges();
  refreshApprovals();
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
  $("stat-summary").textContent = lines[lines.length - 1] || "No changes";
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
  const resp = await api("/api/state");
  const data = await resp.json();
  renderApprovals(data.approvals);
}

function renderApprovals(items) {
  const count = items.length;
  $("pending-badge").hidden = count === 0;
  $("pending-badge").textContent = `${count} waiting`;
  $("approvals-count").textContent = count ? `(${count})` : "";
  const box = $("approvals");
  box.textContent = "";
  if (!count) { box.textContent = "Nothing waiting."; return; }
  for (const item of items) {
    const card = document.createElement("div");
    card.className = "approval";
    const title = document.createElement("strong");
    title.textContent = item.summary;
    const code = document.createElement("code");
    code.textContent = item.detail;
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
  await api(`/api/approvals/${id}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ approve }),
  });
  refreshApprovals();
}

// ---------------------------------------------------------------------------
// Start up: load state, replay recent history, connect live events.
// ---------------------------------------------------------------------------
(async function init() {
  const resp = await api("/api/state");
  const data = await resp.json();
  state.caps = data.capabilities;
  setStatus(data.status);
  setBusy(data.busy);
  for (const event of data.history) {
    if (event.type === "turn_started") addMessage("you", event.text);
    if (event.type === "reply") addMessage("claude", event.full, event.spoken);
  }
  renderApprovals(data.approvals);
  connect();
})();
