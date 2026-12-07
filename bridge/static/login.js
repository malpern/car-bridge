// Sign-in page. On the car it shows a QR code to scan with a signed-in phone;
// on the phone (arriving from that QR code) it asks for the access token.
const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
const next = params.get("next") || "";
let pairId = null;
let pollTimer = null;
let renewTimer = null;

function showToken(intro) {
  stopPairing();
  $("pair").hidden = true;
  $("token-form").hidden = false;
  if (intro) $("token-intro").textContent = intro;
  $("token-form").querySelector("input[name=token]").focus();
}

function showPair() {
  $("token-form").hidden = true;
  $("pair").hidden = false;
  startPairing();
}

function stopPairing() {
  clearTimeout(pollTimer);
  clearTimeout(renewTimer);
  pairId = null;
}

async function startPairing() {
  stopPairing();
  $("pair-status").textContent = "getting a code…";
  try {
    const resp = await fetch("/pair/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ origin: location.origin }),
    });
    if (!resp.ok) throw new Error((await resp.json()).detail || resp.statusText);
    const data = await resp.json();
    pairId = data.pair_id;
    $("pair-qr").src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(data.qr_svg);
    $("pair-qr").hidden = false;
    $("pair-check").textContent = data.check;
    $("pair-status").textContent = "waiting for your phone";
    // A fresh code shortly before this one expires, so a car left on this page keeps working.
    renewTimer = setTimeout(startPairing, (data.expires_in - 20) * 1000);
    poll();
  } catch (err) {
    $("pair-status").textContent = `couldn't get a code: ${err.message}`;
    renewTimer = setTimeout(startPairing, 15000);
  }
}

async function poll() {
  if (!pairId) return;
  const id = pairId;
  try {
    const resp = await fetch(`/pair/status?id=${encodeURIComponent(id)}`, { cache: "no-store" });
    const data = await resp.json();
    if (id !== pairId) return;
    if (data.status === "approved") {
      $("pair-status").textContent = "signed in";
      location.replace("/");
      return;
    }
    if (data.status === "expired") { startPairing(); return; }
  } catch (_) { /* a dead zone; keep asking */ }
  pollTimer = setTimeout(poll, 2000);
}

$("use-token").onclick = () => showToken();
$("use-pair").onclick = showPair;
$("next").value = next;
if (params.has("error")) { $("error").hidden = false; showToken(); }
else if (next) showToken("Sign this phone in once. Your password manager can fill in the access token.");
else showPair();
