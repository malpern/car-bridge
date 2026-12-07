// Mic test: checks, one by one, everything Car Bridge needs from the car's
// browser. It uses the same calls as app.js (same mic settings, the same
// AudioWorklet, the same <audio> playback), so a PASS here means the real
// app's audio path works too. Nothing is sent to the server.
"use strict";

const $ = (id) => document.getElementById(id);
const results = {};          // check name -> "pass" | "fail" | "warn"

function setCheck(name, state, detail) {
  results[name] = state;
  $(`check-${name}`).dataset.state = state;
  if (detail !== undefined) $(`${name}-detail`).textContent = detail;
  updateVerdict();
}

function updateVerdict() {
  const v = $("verdict");
  let state = "pending";
  let text = "Run the tests below.";
  if (results.https === "fail" || results.mic === "fail") {
    state = "fail";
    text = "The microphone doesn't work in this browser. Use your phone instead.";
  } else if (results.worklet === "fail") {
    state = "fail";
    text = "The microphone works, but the audio engine Car Bridge uses is missing. It needs a fallback for this browser.";
  } else if (results.speaker === "fail") {
    state = "fail";
    text = "The microphone works, but you couldn't hear the speakers. Check the volume and the audio source, then try again.";
  } else if (results.mic === "pass" && results.worklet === "pass" && results.speaker === "pass") {
    const caveats = [];
    if (results.loopback === "warn") caveats.push("recordings sound unclear");
    if (results.location && results.location !== "pass") caveats.push("switch between Drive and Parked yourself");
    state = caveats.length ? "warn" : "pass";
    text = caveats.length
      ? `This browser can run Car Bridge, but ${caveats.join(", and ")}.`
      : "This browser can run Car Bridge.";
  } else if (results.mic === "pass") {
    state = "warn";
    text = "The microphone works. Now test the speakers.";
  }
  v.dataset.state = state;
  $("verdict-text").textContent = text;
}

// ---------------------------------------------------------------------------
// 1. HTTPS. Browsers only allow the microphone on secure pages.
// ---------------------------------------------------------------------------
if (window.isSecureContext) {
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  setCheck("https", "pass", local
    ? "This is a local address, which browsers treat as secure. In the car, use your https:// address."
    : `This page is secure (${location.host}).`);
} else {
  setCheck("https", "fail", "This page isn't secure, so the browser will refuse the microphone. Open it through your https:// address.");
}
$("ua").textContent = `Browser: ${navigator.userAgent}`;

// ---------------------------------------------------------------------------
// 2 + 3. Microphone and AudioWorklet, with a live level meter.
// ---------------------------------------------------------------------------
let audioCtx = null;
let stream = null;
let onSamples = null;        // the loopback recorder hooks in here

const MIC_ERRORS = {
  NotAllowedError: "Microphone permission was denied, or this browser blocks it for web pages. Look for a microphone icon near the address bar and allow it, then try again.",
  SecurityError: "The browser blocked the microphone for security reasons.",
  NotFoundError: "The browser can't find a microphone.",
  NotReadableError: "The microphone is busy. Something else, such as the car's own voice commands, may be using it.",
  AbortError: "The microphone started and then stopped. Try again.",
  NotSupportedError: "This browser doesn't support the microphone for web pages.",
  OverconstrainedError: "The microphone can't use the settings Car Bridge asks for (echo cancellation and noise suppression).",
};

$("mic-btn").addEventListener("click", startMic);

async function startMic() {
  if (stream) return;
  $("mic-btn").disabled = true;
  setCheck("mic", "running", "Waiting for microphone permission…");

  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    setCheck("mic", "fail", "This browser doesn't let web pages use the microphone at all.");
    setCheck("worklet", "pending", "Not tested, because there's no microphone.");
    return;
  }
  try {
    // Same settings as app.js.
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch (err) {
    const why = MIC_ERRORS[err.name] || `${err.name}: ${err.message}`;
    setCheck("mic", "fail", why);
    setCheck("worklet", "pending", "Not tested, because there's no microphone.");
    $("mic-btn").disabled = false;
    $("mic-btn").textContent = "Try again";
    return;
  }

  const track = stream.getAudioTracks()[0];
  setCheck("mic", "running", "The microphone is on. Say something at a normal volume…");
  audioCtx = new AudioContext();
  await audioCtx.resume();
  const source = audioCtx.createMediaStreamSource(stream);

  // Prefer the app's own path: the mic-tap AudioWorklet.
  let usingWorklet = false;
  try {
    if (!audioCtx.audioWorklet) throw new Error("AudioWorklet isn't available");
    await audioCtx.audioWorklet.addModule("/static/mic-worklet.js");
    const tap = new AudioWorkletNode(audioCtx, "mic-tap");
    tap.port.onmessage = (e) => handleSamples(e.data);
    source.connect(tap);
    usingWorklet = true;
    setCheck("worklet", "pass", `Works. Audio runs at ${audioCtx.sampleRate} Hz.`);
  } catch (err) {
    setCheck("worklet", "fail", `Not available (${err.message}). The meter below uses a simpler method instead.`);
  }
  if (!usingWorklet) {
    // Fallback so the meter still shows whether the mic hears anything.
    const analyser = audioCtx.createAnalyser();
    analyser.fftSize = 1024;
    source.connect(analyser);
    const buf = new Float32Array(analyser.fftSize);
    setInterval(() => { analyser.getFloatTimeDomainData(buf); handleSamples(buf); }, 20);
  }

  const s = track.getSettings ? track.getSettings() : {};
  const label = track.label || "unnamed microphone";
  showStats = () => {
    $("mic-stats").textContent =
      `Mic: ${label} · echo cancellation ${fmt(s.echoCancellation)} · noise suppression ${fmt(s.noiseSuppression)}` +
      ` · background noise ${noiseFloor.toFixed(4)} · loudest ${peak.toFixed(3)}`;
  };
  $("loop-btn").disabled = false;
}

const fmt = (v) => (v === undefined ? "unknown" : v ? "on" : "off");
let showStats = () => {};

// The same detector as the app: a moving noise floor, and speech counts once
// the level stays above the threshold for 3 frames in a row (about 60 ms).
let noiseFloor = 0.004;
let peak = 0;
let loudFrames = 0;
let heard = false;
let lastStats = 0;

function handleSamples(samples) {
  if (onSamples) onSamples(samples);
  let sum = 0;
  for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
  const rms = Math.sqrt(sum / samples.length);
  const threshold = Math.max(0.012, noiseFloor * 3);
  if (rms < threshold) noiseFloor = noiseFloor * 0.98 + rms * 0.02;
  peak = Math.max(peak, rms);

  $("meter-fill").style.width = `${toPercent(rms)}%`;
  $("meter-threshold").style.left = `${toPercent(threshold)}%`;

  loudFrames = rms > threshold ? loudFrames + 1 : 0;
  if (!heard && loudFrames >= 3) {
    heard = true;
    setCheck("mic", "pass", "Works. The microphone heard you. The bar should jump when you talk and settle when you stop.");
  }
  const now = performance.now();
  if (now - lastStats > 250) { showStats(); lastStats = now; }
}

// Show loudness on a decibel scale, so quiet speech still moves the bar.
function toPercent(rms) {
  const db = 20 * Math.log10(Math.max(rms, 1e-5));   // about -100 to 0
  return Math.min(100, Math.max(0, ((db + 60) / 60) * 100));
}

// ---------------------------------------------------------------------------
// 4. Speakers: an <audio> element, the same way the co-driver plays speech.
// ---------------------------------------------------------------------------
$("speaker-btn").addEventListener("click", async () => {
  setCheck("speaker", "running", "Playing…");
  const url = URL.createObjectURL(chimeWav());
  const audio = new Audio(url);
  try {
    await audio.play();
    audio.onended = () => URL.revokeObjectURL(url);
    $("speaker-answer").hidden = false;
    setCheck("speaker", "running", "You should have heard a rising three-note chime.");
  } catch (err) {
    setCheck("speaker", "fail", `The browser refused to play sound (${err.name}).`);
  }
});

$("speaker-answer").addEventListener("click", (e) => {
  const answer = e.target.dataset.heard;
  if (!answer) return;
  $("speaker-answer").hidden = true;
  if (answer === "yes") setCheck("speaker", "pass", "Works.");
  else setCheck("speaker", "fail", "The sound played, but you didn't hear it. Check the volume and that the car isn't playing from another source, then try again.");
});

// Three short notes, built in memory as a WAV file.
function chimeWav() {
  const rate = 22050;
  const notes = [523.25, 659.25, 783.99];
  const noteLen = Math.round(rate * 0.18);
  const samples = new Float32Array(noteLen * notes.length);
  notes.forEach((freq, n) => {
    for (let i = 0; i < noteLen; i++) {
      const fade = Math.min(1, i / 200) * Math.exp(-3 * i / noteLen);
      samples[n * noteLen + i] = 0.4 * fade * Math.sin(2 * Math.PI * freq * i / rate);
    }
  });
  return encodeWav(samples, rate);
}

// ---------------------------------------------------------------------------
// 5. Loopback: record a few seconds and play them back.
// ---------------------------------------------------------------------------
$("loop-btn").addEventListener("click", () => {
  if (!audioCtx) return;
  const chunks = [];
  let count = 0;
  const wanted = audioCtx.sampleRate * 4;
  $("loop-btn").disabled = true;
  $("speaker-answer").hidden = true;
  setCheck("loopback", "running", "Recording… talk now.");
  onSamples = (s) => {
    chunks.push(new Float32Array(s));
    count += s.length;
    if (count >= wanted) {
      onSamples = null;
      const all = new Float32Array(count);
      let at = 0;
      for (const c of chunks) { all.set(c, at); at += c.length; }
      playBack(all);
    }
  };
});

async function playBack(samples) {
  setCheck("loopback", "running", "Playing back what the car heard…");
  const url = URL.createObjectURL(encodeWav(samples, audioCtx.sampleRate));
  const audio = new Audio(url);
  audio.onended = () => {
    URL.revokeObjectURL(url);
    $("loop-btn").disabled = false;
    $("loop-btn").textContent = "Record again";
    askClear();
  };
  try {
    await audio.play();
  } catch (err) {
    setCheck("loopback", "fail", `Couldn't play the recording back (${err.name}).`);
    $("loop-btn").disabled = false;
  }
}

function askClear() {
  const detail = $("loopback-detail");
  detail.textContent = "Could you understand yourself clearly? ";
  for (const [label, state, msg] of [
    ["Yes", "pass", "Clear enough for speech recognition."],
    ["No", "warn", "Unclear. Speech recognition will struggle. Try again with the fan lower, or sit closer to the microphone in the headliner."],
  ]) {
    const b = document.createElement("button");
    b.className = "secondary";
    b.textContent = label;
    b.addEventListener("click", () => setCheck("loopback", state, msg));
    detail.appendChild(b);
  }
}

// ---------------------------------------------------------------------------
// 6. Location and speed.
// ---------------------------------------------------------------------------
$("geo-btn").addEventListener("click", () => {
  if (!("geolocation" in navigator)) {
    setCheck("location", "warn", "This browser doesn't offer location. Use the Drive and Parked buttons to switch modes yourself.");
    return;
  }
  setCheck("location", "running", "Asking for location…");
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      const speed = pos.coords.speed;
      const speedText = speed === null || Number.isNaN(speed)
        ? "Speed isn't reported yet, which is normal while parked."
        : `Speed: ${(speed * 2.237).toFixed(0)} mph.`;
      setCheck("location", "pass", `Works, accurate to about ${Math.round(pos.coords.accuracy)} m. ${speedText}`);
    },
    (err) => {
      const why = err.code === 1 ? "Location permission was denied." : `Location failed (${err.message || "timeout"}).`;
      setCheck("location", "warn", `${why} Car Bridge still works, but you'll need to switch between Drive and Parked yourself.`);
    },
    { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 },
  );
});

// ---------------------------------------------------------------------------
// 16-bit mono WAV, the same format the app sends for speech recognition.
// ---------------------------------------------------------------------------
function encodeWav(samples, rate) {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const text = (at, s) => { for (let i = 0; i < s.length; i++) view.setUint8(at + i, s.charCodeAt(i)); };
  text(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  text(8, "WAVE");
  text(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);          // PCM
  view.setUint16(22, 1, true);          // mono
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  text(36, "data");
  view.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buffer], { type: "audio/wav" });
}
