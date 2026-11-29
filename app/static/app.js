const byId = (id) => document.getElementById(id);
const camera = byId("camera");
const viewfinder = byId("viewfinder");
const canvas = document.createElement("canvas");
const context = canvas.getContext("2d");
const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
const voicePlayer = byId("voice-player");
const guidance = byId("guidance");
const spokenRows = new Map();
const captureLabels = { shelf: "row", objects: "items", floor: "floor", wall: "wall" };
const framingByMode = { shelf: "wide", objects: "full", floor: "full", wall: "full" };
const wideAspect = 16 / 9;
const sceneGuidance = {
  shelf: "Frame the full shelf row from the front with both inside edges visible.",
  objects: "Frame a group of non-book items. Use one zone per distinct view.",
  floor: "Show all four floor corners and a flat sheet of known size, short edge to the top.",
  wall: "Show a full wall from floor to ceiling with the sheet flat against it, short edge up.",
};
let sweepId = null;
let stream = null;
let captureTimer = null;
let stateTimer = null;
let pendingScan = null;
let captureBatch = 0;
let frameBusy = false;
let lastAccepted = null;
let busyCaptures = new Set();
let capturing = false;
let stateBusy = false;
let voiceActive = false;
let recognitionAvailable = Boolean(Recognition);
let voicePrompt = null;
let queuedCue = null;
let startupEvents = null;
let lastCue = "";
let speechTime = 0;
let summaryAudioURL = null;
let lastInventory = "";
let offerTarget = null;
let automaticPrices = false;
let geometryTarget = null;
let geometryPoints = [];
const cornerNames = ["top left", "top right", "bottom right", "bottom left"];

async function request(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === "string" ? error.detail : `Request failed (${response.status}).`);
  }
  return response.json();
}

function postJson(path, value) {
  return request(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(value) });
}

function browserEvent(event, cue, details = {}) {
  const payload = { event, cue, ...details };
  if (!sweepId) {
    startupEvents?.push(payload);
    return;
  }
  void fetch(`/api/sweeps/${sweepId}/browser-events`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  }).catch(() => {});
}

function audioStatus(message) {
  const status = byId("audio-status");
  status.hidden = !message;
  status.textContent = message;
}

function audioSession(type = "playback") {
  try {
    if (navigator.audioSession) navigator.audioSession.type = type;
  } catch {
    // Browsers without audio session control can still play the media element.
  }
}

function clearVoice() {
  const prompt = voicePrompt;
  voicePrompt = null;
  if (prompt) clearTimeout(prompt.timer);
  return prompt;
}

function interruptVoice(reason) {
  const prompt = clearVoice();
  queuedCue = null;
  voicePlayer.pause();
  if (prompt) browserEvent("voice_interrupted", prompt.cue, { player: "media_element", reason });
}

function voiceFailure(prompt, reason) {
  if (voicePrompt !== prompt) return;
  clearVoice();
  queuedCue = null;
  voicePlayer.pause();
  browserEvent("voice_playback_failed", prompt.cue, { player: "media_element", reason });
  if (prompt.usesSummary && reason !== "blocked") {
    playCue("ready", true, false, true);
    return;
  }
  if (prompt.usesSummary && reason === "blocked") {
    audioStatus("Tap Play summary to hear the readback.");
    return;
  }
  audioStatus(reason === "blocked" ? "Safari blocked a prompt. Tap Test voice to re-enable it."
    : "Audio stopped. Tap Test voice to try again.");
}

function watchVoice(prompt, previousTime) {
  prompt.timer = setTimeout(() => {
    if (voicePrompt !== prompt || voicePlayer.ended) return;
    if (voicePlayer.currentTime > previousTime) watchVoice(prompt, voicePlayer.currentTime);
    else voiceFailure(prompt, "stalled");
  }, 3500);
}

function playCue(cue, force = false, direct = false, fallback = false) {
  if (voiceActive) {
    if (cue === "test") audioStatus("Finish speaking before testing voice.");
    return;
  }
  if (direct) interruptVoice("user_action");
  if (!force && (cue === lastCue || Date.now() - speechTime < 6500 || voicePrompt)) return;
  if (voicePrompt) {
    if (cue !== voicePrompt.cue && (queuedCue !== "ready" || cue === "ready")) queuedCue = cue;
    return;
  }
  audioSession();
  const usesSummary = cue === "ready" && Boolean(summaryAudioURL) && !fallback;
  const file = cue === "start" ? `start_${byId("market").value.toLowerCase()}` : cue;
  const prompt = { cue, usesSummary, started: performance.now(), timer: null };
  voicePrompt = prompt;
  voicePlayer.src = usesSummary ? summaryAudioURL : `/static/voice/${file}.m4a`;
  voicePlayer.muted = false;
  if (cue === "test") audioStatus("Playing the voice test…");
  prompt.timer = setTimeout(() => voiceFailure(prompt, "stalled"), 3500);
  voicePlayer.play().then(() => {
    if (voicePrompt !== prompt) return;
    clearTimeout(prompt.timer);
    lastCue = cue;
    speechTime = Date.now();
    browserEvent("voice_played", cue, { player: "media_element" });
    if (cue !== "test") audioStatus("");
    watchVoice(prompt, voicePlayer.currentTime);
  }).catch((error) => voiceFailure(prompt, error.name === "NotAllowedError" ? "blocked" : "media_error"));
}

voicePlayer.addEventListener("ended", () => {
  if (!voicePlayer.ended) return;
  const prompt = clearVoice();
  if (!prompt) return;
  browserEvent("voice_finished", prompt.cue, { player: "media_element",
    elapsed_ms: Math.min(60000, Math.round(performance.now() - prompt.started)) });
  if (prompt.cue === "test") audioStatus("If the test was silent, turn up media volume and check the audio output.");
  const next = queuedCue;
  queuedCue = null;
  if (next) playCue(next, true);
});

navigator.audioSession?.addEventListener("statechange", () => {
  if (voicePrompt && navigator.audioSession.state === "interrupted") {
    interruptVoice("audio_session");
    audioStatus("Audio was interrupted. Tap Test voice to resume.");
  }
});

function say(message, force = false, cue = null) {
  guidance.textContent = message;
  if (cue) void playCue(cue, force);
}

function captureKey(kind, zone, unit, row) {
  if (kind === "shelf") return `shelf:${Number(unit)}:${Number(row)}`;
  return `${kind}:${kind === "objects" ? Number(zone) : 1}`;
}

function selectedCaptureKey() {
  return captureKey(byId("capture-kind").value, byId("zone").value, byId("unit").value, byId("row").value);
}

function captureStatus(message, state = "saved") {
  const status = byId("capture-status");
  status.hidden = !message;
  status.dataset.state = state;
  if (status.textContent !== message) status.textContent = message;
}

function updateFraming() {
  const framing = framingByMode[byId("capture-kind").value];
  byId("framing").value = framing;
  viewfinder.dataset.framing = framing;
}

function updateCameraAspect() {
  if (camera.videoWidth && camera.videoHeight) {
    viewfinder.style.setProperty("--camera-aspect", camera.videoWidth / camera.videoHeight);
  }
}

function frameCrop(width, height, framing) {
  if (framing === "full") return { x: 0, y: 0, width, height };
  const cropWidth = Math.min(width, height * wideAspect);
  const cropHeight = Math.min(height, width / wideAspect);
  return { x: (width - cropWidth) / 2, y: (height - cropHeight) / 2, width: cropWidth, height: cropHeight };
}

camera.addEventListener("loadedmetadata", updateCameraAspect);
camera.addEventListener("resize", updateCameraAspect);

function controls() {
  const mode = byId("capture-kind").value;
  const selected = selectedCaptureKey();
  const processing = busyCaptures.has(selected) || lastAccepted?.key === selected;
  byId("start").hidden = capturing;
  byId("scan").hidden = !capturing;
  byId("scan").textContent = pendingScan?.label || (processing ? "Processing…" : `Scan ${captureLabels[mode]}`);
  byId("finish").hidden = !capturing;
  byId("scan").disabled = !capturing || Boolean(pendingScan) || processing;
  byId("finish").disabled = !capturing || Boolean(pendingScan);
  byId("camera-settings").hidden = !capturing;
  byId("capture-kind").disabled = Boolean(pendingScan);
  byId("framing").disabled = Boolean(pendingScan);
  for (const id of ["unit", "row", "width", "zone", "paper"]) byId(id).disabled = Boolean(pendingScan);
  byId("scene-settings").hidden = !capturing || mode === "shelf";
  byId("object-zone").hidden = mode !== "objects";
  byId("shelf-settings").hidden = mode !== "shelf";
  byId("shelf-correction").hidden = mode !== "shelf";
  byId("send").disabled = !capturing;
  byId("talk").hidden = !recognitionAvailable;
  byId("talk").disabled = !capturing || voiceActive;
}

function stopCapture() {
  capturing = false;
  clearTimeout(captureTimer);
  pendingScan = null;
  stream?.getTracks().forEach((track) => track.stop());
  stream = null;
  camera.srcObject = null;
  viewfinder.classList.remove("has-camera");
  byId("camera-label").textContent = "Camera off";
  byId("quality").hidden = true;
  captureStatus("");
  byId("offer").hidden = true;
  offerTarget = null;
  closeGeometry();
  controls();
}

function selectedRow() {
  const unit = byId("unit"), row = byId("row"), width = byId("width");
  if (!unit.value || !row.value || !unit.checkValidity() || !row.checkValidity() || !width.checkValidity()) {
    throw new Error("Enter a unit and row number, plus the inside width if known.");
  }
  return { unit: Number(unit.value), row: Number(row.value), width: width.value };
}

function selectedCapture() {
  const kind = byId("capture-kind").value;
  if (kind === "shelf") return selectedRow();
  const paper = byId("paper").value;
  const zone = byId("zone");
  if (kind !== "objects" && !paper) throw new Error("Choose the size of the paper visible in the frame.");
  if (kind === "objects" && (!zone.value || !zone.checkValidity())) throw new Error("Enter an object zone from 1 to 8.");
  return { kind, paper, zone: kind === "objects" ? zone.value : "1" };
}

async function captureFrame() {
  if (!capturing || frameBusy) return;
  frameBusy = true;
  const scan = pendingScan;
  try {
    if (scan && performance.now() >= scan.deadline) {
      pendingScan = null;
      captureStatus(scan.problem ? `No photo saved. ${scan.problem} Then tap Scan again.`
        : "The camera wasn’t ready. Wait for the preview, then tap Scan again.", "error");
      return;
    }
    if (camera.readyState < HTMLMediaElement.HAVE_CURRENT_DATA || !camera.videoWidth) {
      if (scan) captureStatus("Waiting for the camera preview…", "waiting");
      return;
    }
    const framing = scan?.framing ?? byId("framing").value;
    const crop = frameCrop(camera.videoWidth, camera.videoHeight, framing);
    const scale = Math.min(1, (scan ? 1800 : 720) / Math.max(crop.width, crop.height));
    canvas.width = Math.round(crop.width * scale);
    canvas.height = Math.round(crop.height * scale);
    context.drawImage(camera, crop.x, crop.y, crop.width, crop.height, 0, 0, canvas.width, canvas.height);
    const jpeg = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", scan ? .88 : .72));
    if (!capturing) return;
    if (!jpeg) throw new Error("A camera image could not be read. Try Scan again.");
    const params = new URLSearchParams();
    if (scan) {
      params.set("scan", "true");
      params.set("batch", scan.batch);
      params.set("sample", ++scan.samples);
      params.set("framing", framing);
      if (scan.kind) {
        params.set("scene", scan.kind);
        params.set("zone", scan.zone);
        if (scan.paper) params.set("paper", scan.paper);
      } else {
        params.set("unit", scan.unit);
        params.set("row", scan.row);
        if (scan.width) params.set("width_cm", scan.width);
      }
    }
    const response = await request(`/api/sweeps/${sweepId}/frames?${params}`, {
      method: "POST", headers: { "Content-Type": "image/jpeg" }, body: jpeg,
      signal: typeof AbortSignal.timeout === "function" ? AbortSignal.timeout(5000) : undefined,
    });
    if (!capturing) return;
    const { sharpness, bright_fraction: glare, motion } = response.quality;
    byId("quality").textContent = `Sharpness ${Math.round(sharpness)} · Bright pixels ${(glare * 100).toFixed(0)}% · Motion ${motion?.toFixed(1) ?? "—"}`;
    byId("quality").hidden = false;
    const [issue] = response.quality_issues ?? [];
    const cue = issue === "glare" ? "glare" : issue ? "steady" : null;
    if (response.saved) {
      lastAccepted = { key: scan.key, frameCount: response.frame_count };
      pendingScan = null;
      captureStatus("Photo saved. Processing this view…");
      say(response.guidance, true, scan.kind ? "scene" : "scan");
      void updateState();
    } else if (scan) {
      scan.problem = issue === "blur" ? "Hold steady or move closer to sharpen the image."
        : issue === "glare" ? "Tilt the phone slightly to reduce glare."
        : "Hold the phone still.";
      if (performance.now() >= scan.deadline || scan.samples >= 8) {
        pendingScan = null;
        captureStatus(`No photo saved. ${scan.problem} Then tap Scan again.`, "error");
      } else {
        scan.label = issue === "motion" ? "Hold steady…" : "Waiting…";
        captureStatus(`${scan.problem} The app will scan automatically when the image is clear.`, "waiting");
      }
      if (cue) playCue(cue);
    } else if (issue && !pendingScan && !latestRowProcessing) {
      say(response.guidance, false, cue);
    }
  } catch (error) {
    if (capturing && scan) {
      pendingScan = null;
      const message = error.name === "TimeoutError"
        ? "The upload took too long. Check the inventory before scanning again." : error.message;
      captureStatus(message, "error");
    } else if (capturing && !pendingScan) {
      say(error.message);
    }
  } finally {
    frameBusy = false;
    controls();
    if (capturing) captureTimer = setTimeout(captureFrame, pendingScan ? (scan ? 320 : 180) : 950);
  }
}

let latestRowProcessing = false;

function beginOffer(item, isBook) {
  const form = byId("offer");
  const kind = byId("offer-kind");
  form.reset();
  offerTarget = item.id;
  byId("offer-title").textContent = `Offer for ${isBook ? item.title : item.category}`;
  byId("offer-market").textContent = `Use a live listing for ${byId("market").selectedOptions[0].textContent}.`;
  kind.replaceChildren(...(isBook
    ? [new Option("New replacement", "replacement"), new Option("Used copy", "used")]
    : [new Option("New replacement or low end", "item-low"), new Option("New high end of range", "item-high")]));
  if (isBook && item.replacement_cost?.url && !item.used_value?.url) kind.value = "used";
  byId("offer-status").textContent = "";
  byId("offer-condition").value = kind.value === "used" ? "" : "New";
  form.hidden = false;
  form.scrollIntoView({ block: "nearest" });
}

function inventoryButton(label, action) {
  const button = document.createElement("button");
  button.className = "secondary offer-button";
  button.type = "button";
  button.textContent = label;
  button.addEventListener("click", action);
  return button;
}

function priceText(offer, amount) {
  return offer?.url ? `${offer.currency} ${amount.toFixed(2)}${offer.converted ? " (converted)" : ""}` : "";
}

function updateGeometry() {
  const image = byId("geometry-image");
  image.querySelectorAll(".geometry-point").forEach((marker) => marker.remove());
  for (const [index, [x, y]] of geometryPoints.entries()) {
    const marker = document.createElement("span");
    marker.className = index < 4 ? "geometry-point" : "geometry-point surface-point";
    marker.style.left = `${x / 10}%`;
    marker.style.top = `${y / 10}%`;
    marker.textContent = index + 1;
    image.append(marker);
  }
  const count = geometryPoints.length;
  const target = count < 4 ? "paper" : geometryTarget.kind;
  byId("geometry-hint").textContent = count === 8 ? "Review your marks, then tap Use corners."
    : `Tap the ${cornerNames[count % 4]} corner of the ${target}.`;
  byId("save-corners").disabled = count !== 8;
  byId("undo-corner").disabled = count === 0;
}

function openGeometry(scene) {
  geometryTarget = scene;
  geometryPoints = [];
  byId("geometry-title").textContent = `Mark ${scene.kind} corners`;
  byId("geometry-frame").src = `/runs/${sweepId}/${scene.frame_ref}`;
  byId("geometry-editor").hidden = false;
  updateGeometry();
  byId("geometry-editor").scrollIntoView({ block: "start" });
}

function closeGeometry() {
  byId("geometry-editor").hidden = true;
  geometryTarget = null;
  geometryPoints = [];
}

function showInventory(state) {
  busyCaptures = new Set([
    ...state.rows.filter((row) => row.status === "processing").map((row) => captureKey("shelf", 1, row.unit, row.row)),
    ...state.scenes.filter((scene) => scene.status === "processing").map((scene) => captureKey(scene.kind, scene.zone)),
  ]);
  latestRowProcessing = busyCaptures.size > 0;
  if (lastAccepted && state.frame_count >= lastAccepted.frameCount) {
    if (!busyCaptures.has(lastAccepted.key) && !pendingScan && lastAccepted.key === selectedCaptureKey()) {
      captureStatus("Scan finished. See the inventory for the result.");
    }
    lastAccepted = null;
  } else if (!lastAccepted && capturing && !pendingScan && byId("capture-status").textContent === "Photo saved. Processing this view…"
             && !busyCaptures.has(selectedCaptureKey())) {
    captureStatus("Scan finished. See the inventory for the result.");
  }
  if (capturing) controls();
  const key = JSON.stringify([state.id, state.stage, state.rows, state.frame_count, state.scenes, state.items, state.room]);
  if (key === lastInventory) return;
  lastInventory = key;
  const items = state.rows.flatMap((row) => row.live_books ?? row.books);
  const verified = items.filter((book) => book.title).length;
  const pending = items.filter((book) => book.status === "checking").length;
  byId("summary").textContent = items.length || state.items.length
    ? `${items.length} spines · ${verified} titles verified · ${state.items.length} other items${pending ? ` · ${pending} checking` : ""}`
    : latestRowProcessing ? "Reading the saved shelf photo…" : "Waiting for the first shelf row.";
  const contents = document.createDocumentFragment();
  for (const scene of state.scenes) {
    const status = document.createElement("p");
    status.className = "detail";
    status.textContent = scene.message;
    if (capturing && scene.kind !== "objects" && scene.status !== "processing") {
      status.append(inventoryButton("Mark corners", () => openGeometry(scene)));
    }
    if (scene.status !== "processing") {
      const trace = document.createElement("a");
      const frame = scene.frame_ref.split("/").pop().replace(".jpg", "");
      trace.href = `/runs/${state.id}/vision/${frame}/live/index.html`;
      trace.target = "_blank";
      trace.rel = "noopener";
      trace.textContent = "Inspect scan";
      status.append(" ", trace);
    }
    contents.append(status);
    const sceneKey = `${scene.frame_ref}:${scene.status}`;
    if (capturing && scene.status !== "processing" && spokenRows.get(`${scene.kind}:${scene.zone}`) !== sceneKey) {
      spokenRows.set(`${scene.kind}:${scene.zone}`, sceneKey);
      say(scene.message, true, scene.status === "review" ? "scene_retry" : scene.kind === "objects" ? "items" : "measurement");
    }
  }
  if (state.items.length) {
    const heading = document.createElement("h3");
    heading.textContent = "Non-book items";
    const list = document.createElement("ul");
    for (const item of state.items) {
      const line = document.createElement("li");
      const price = item.replacement_cost;
      const amount = priceText(price, price.low);
      const high = price.high_offer ? priceText(price.high_offer, price.high) : "";
      line.textContent = [item.category, item.material, item.brand_model,
        item.confirmed_print ? "print confirmed" : "", amount && (high ? `${amount}–${high}` : amount),
        item.status === "needs_appraisal" ? "needs appraisal" : ""].filter(Boolean).join(" · ");
      if (capturing && item.status === "needs_appraisal") {
        line.append(inventoryButton("Confirm print", async () => {
          try {
            const response = await postJson(`/api/sweeps/${sweepId}/items/${item.id}/print`, {});
            say(response.message);
            await updateState();
          } catch (error) {
            say(error.message);
          }
        }));
      } else if (capturing) {
        line.append(inventoryButton("Add offer", () => beginOffer(item, false)));
      }
      list.append(line);
    }
    contents.append(heading, list);
  }
  const room = state.room;
  if (room.floor_area_ft2 !== null || room.height_m) {
    const heading = document.createElement("h3");
    heading.textContent = "Room estimates";
    const areas = document.createElement("p");
    areas.textContent = [
      room.floor_area_ft2 !== null && `Floor ${room.floor_area_m2} m²`,
      room.height_m && `Height ${room.height_m} m`,
      room.wall_area_ft2 !== null && `Walls ${room.wall_area_m2} m²`,
    ].filter(Boolean).join(" · ");
    contents.append(heading, areas);
  }
  for (const row of state.rows) {
    const group = document.createElement("div");
    const title = document.createElement("h3");
    title.textContent = `Unit ${row.unit}, row ${row.row}`;
    const note = document.createElement("p");
    note.className = "detail";
    note.textContent = row.message;
    group.append(title, note);
    if (row.measurement_note && (row.status !== "processing" || row.live_books)) {
      const measurements = document.createElement("p");
      measurements.className = "detail";
      measurements.textContent = row.measurement_note;
      group.append(measurements);
    }
    const scanRef = row.vision_ref || row.diagnostics_ref;
    if (scanRef) {
      const diagnostics = document.createElement("a");
      diagnostics.href = `/runs/${state.id}/${scanRef}`;
      diagnostics.target = "_blank";
      diagnostics.rel = "noopener";
      diagnostics.textContent = "Inspect scan";
      group.append(diagnostics);
    }
    const visibleBooks = row.live_books ?? row.books;
    const books = document.createElement("ol");
    for (const book of visibleBooks) {
      const item = document.createElement("li");
      const flag = book.status === "needs_appraisal" ? " · needs appraisal" : "";
      item.value = book.position;
      item.textContent = `${book.title || (book.status === "checking" ? "Checking title…" : "Unidentified")}${flag}`;
      if (book.spine_height_cm && book.spine_thickness_cm) {
        const size = document.createElement("span");
        size.className = "spine-size";
        size.textContent = `${book.spine_height_cm} × ${book.spine_thickness_cm} cm`;
        item.append(size);
      }
      const prices = [priceText(book.replacement_cost, book.replacement_cost?.amount),
        priceText(book.used_value, book.used_value?.amount)].filter(Boolean);
      if (prices.length) item.append(` · ${prices.join(" / ")}`);
      if (capturing && !row.live_books && row.status !== "processing" && book.status === "identified") {
        item.append(inventoryButton("Add offer", () => beginOffer(book, true)));
      }
      if (book.status === "checking") item.className = "checking";
      books.append(item);
    }
    if (visibleBooks.length) group.append(books);
    contents.append(group);
    const cue = row.status === "processing" ? (row.live_books?.length ? "checking" : null)
      : row.status === "review" ? "retry" : "row";
    const cueKey = `${scanRef}:${cue}`;
    if (capturing && cue && spokenRows.get(row.id) !== cueKey) {
      spokenRows.set(row.id, cueKey);
      say(`Unit ${row.unit}, row ${row.row}. ${row.message}`, true, cue);
    }
  }
  byId("inventory").replaceChildren(contents);
}

async function updateState() {
  if (!sweepId || stateBusy) return;
  stateBusy = true;
  try {
    const state = await request(`/api/sweeps/${sweepId}`);
    showInventory(state);
    if (state.stage === "ready") {
      clearInterval(stateTimer);
      const base = `/runs/${sweepId}`;
      byId("packet").href = `${base}/claim_packet.json`;
      byId("report").href = `${base}/claim_report.html`;
      summaryAudioURL = state.summary_audio_ready ? `${base}/summary.wav` : null;
      byId("play-summary").hidden = !summaryAudioURL;
      byId("artifacts").hidden = false;
      byId("start").disabled = false;
      byId("market").disabled = false;
      const books = state.rows.flatMap((row) => row.books);
      const identified = books.filter((book) => book.title).length;
      say(`Packet ready. Logged ${books.length} books, ${identified} identified, and ${state.items.length} other items.`, true, "ready");
      byId("artifacts").scrollIntoView({ block: "nearest" });
    } else if (state.stage === "failed") {
      clearInterval(stateTimer);
      byId("finish").hidden = false;
      byId("finish").disabled = false;
      say("Packet export failed. Select End sweep to retry.", true);
    }
  } catch (error) {
    say(error.message);
  } finally {
    stateBusy = false;
  }
}

async function correct(text, inputMode = "field") {
  if (!capturing || !text.trim()) return;
  try {
    const { unit, row } = selectedRow();
    const result = await postJson(`/api/sweeps/${sweepId}/corrections`, { unit, row, text, input_mode: inputMode });
    byId("command").value = "";
    say(result.message, true, "correction");
    await updateState();
  } catch (error) {
    say(error.message, true);
  }
}

byId("start").addEventListener("click", async () => {
  sweepId = null;
  startupEvents = [];
  playCue("start", true, true);
  byId("start").disabled = true;
  byId("market").disabled = true;
  try {
    if (!navigator.mediaDevices) throw new Error("Open this app on localhost or HTTPS to use the camera.");
    stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: { ideal: "environment" }, width: { ideal: 1920 }, height: { ideal: 1080 } },
      audio: false,
    });
    camera.srcObject = stream;
    viewfinder.classList.add("has-camera");
    const market = byId("market");
    const state = await postJson("/api/sweeps", {
      country: market.value, device: navigator.userAgent.slice(0, 200),
    });
    sweepId = state.id;
    for (const { event, cue, ...details } of startupEvents) browserEvent(event, cue, details);
    startupEvents = null;
    browserEvent("camera_ready");
    byId("run-debug").href = `/runs/${sweepId}/debug.html`;
    byId("run-debug").textContent = "Debug this run";
    spokenRows.clear();
    lastInventory = "";
    captureBatch = 0;
    lastAccepted = null;
    byId("capture-kind").value = "shelf";
    updateFraming();
    summaryAudioURL = null;
    byId("artifacts").hidden = true;
    byId("camera-label").textContent = "Camera on";
    capturing = true;
    controls();
    showInventory(state);
    say(`${market.selectedOptions[0].textContent.replace(" · ", ", ")}. Frame each shelf row from the front and pause with both ends in view. Tap Scan row to log it.`, true);
    captureFrame();
    stateTimer = setInterval(updateState, 1150);
  } catch (error) {
    interruptVoice("user_action");
    startupEvents = null;
    stopCapture();
    byId("start").disabled = false;
    byId("market").disabled = false;
    say(error.message, true);
  }
});

byId("play-summary").addEventListener("click", () => playCue("ready", true, true));

byId("scan").addEventListener("click", () => {
  if (!capturing || pendingScan || byId("scan").disabled) return;
  try {
    pendingScan = { ...selectedCapture(), framing: byId("framing").value, key: selectedCaptureKey(), batch: ++captureBatch,
      samples: 0, deadline: performance.now() + 4500, label: "Checking…" };
    captureStatus("Checking the frame. Hold the phone steady…", "waiting");
    controls();
    if (!frameBusy) {
      clearTimeout(captureTimer);
      captureTimer = setTimeout(captureFrame, 180);
    }
  } catch (error) {
    captureStatus(error.message, "error");
  }
});

byId("finish").addEventListener("click", async () => {
  playCue("finish", true, true);
  stopCapture();
  try {
    await request(`/api/sweeps/${sweepId}/finish`, { method: "POST" });
    say(automaticPrices ? "Finishing the inventory, checking prices and preparing the packet."
      : "Finishing the inventory and preparing the packet.", true);
    clearInterval(stateTimer);
    stateTimer = setInterval(updateState, 1150);
    await updateState();
  } catch (error) {
    byId("finish").hidden = false;
    byId("finish").disabled = false;
    say(error.message, true);
  }
});

byId("capture-kind").addEventListener("change", () => {
  updateFraming();
  captureStatus("");
  controls();
  say(sceneGuidance[byId("capture-kind").value]);
});

byId("framing").addEventListener("change", () => {
  framingByMode[byId("capture-kind").value] = byId("framing").value;
  updateFraming();
  captureStatus("");
});

for (const id of ["unit", "row", "zone"]) {
  byId(id).addEventListener("input", () => {
    captureStatus("");
    controls();
  });
}

byId("geometry-frame").addEventListener("click", (event) => {
  if (!geometryTarget || geometryPoints.length >= 8 || !event.currentTarget.naturalWidth) return;
  const bounds = event.currentTarget.getBoundingClientRect();
  geometryPoints.push([Math.round(1000 * (event.clientX - bounds.left) / bounds.width),
    Math.round(1000 * (event.clientY - bounds.top) / bounds.height)]);
  updateGeometry();
});

byId("undo-corner").addEventListener("click", () => {
  if (!geometryTarget) return;
  geometryPoints.pop();
  updateGeometry();
});

byId("close-corners").addEventListener("click", closeGeometry);

byId("save-corners").addEventListener("click", async () => {
  if (!capturing || !geometryTarget || geometryPoints.length !== 8) return;
  const target = geometryTarget;
  const frame = target.frame_ref.split("/").pop().replace(".jpg", "");
  byId("save-corners").disabled = true;
  try {
    const result = await postJson(`/api/sweeps/${sweepId}/geometry/${target.kind}/${frame}`, {
      reference: geometryPoints.slice(0, 4), surface: geometryPoints.slice(4),
    });
    if (geometryTarget === target) closeGeometry();
    say(result.message);
    await updateState();
  } catch (error) {
    if (geometryTarget === target) {
      byId("geometry-hint").textContent = error.message;
      byId("save-corners").disabled = geometryPoints.length !== 8;
    }
  }
});

byId("offer-kind").addEventListener("change", () => {
  byId("offer-condition").value = byId("offer-kind").value === "used" ? "" : "New";
});

byId("close-offer").addEventListener("click", () => {
  byId("offer").hidden = true;
  offerTarget = null;
});

byId("offer").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!capturing || !offerTarget) return;
  const save = byId("save-offer");
  save.disabled = true;
  try {
    const result = await postJson(`/api/sweeps/${sweepId}/offers`, {
      ref_id: offerTarget, kind: byId("offer-kind").value, amount: Number(byId("offer-amount").value),
      url: byId("offer-url").value, condition: byId("offer-condition").value,
    });
    byId("offer-status").textContent = result.message;
    await updateState();
  } catch (error) {
    byId("offer-status").textContent = error.message;
  } finally {
    save.disabled = false;
  }
});

byId("voice-check").addEventListener("click", () => {
  playCue("test", true, true);
});

byId("correction").addEventListener("submit", (event) => {
  event.preventDefault();
  correct(byId("command").value);
});

function showDictationFallback() {
  recognitionAvailable = false;
  const note = byId("voice-input-status");
  note.textContent = "Use the microphone on your keyboard to dictate a correction, then tap Send.";
  note.hidden = false;
  controls();
}

byId("talk").addEventListener("click", () => {
  if (!recognitionAvailable || voiceActive) return;
  interruptVoice("user_action");
  const mic = new Recognition();
  mic.lang = byId("market").value === "GB" ? "en-GB" : "en-US";
  let transcript = "";
  let hadError = false;
  mic.onresult = (event) => { transcript = event.results[0][0].transcript; };
  mic.onerror = (event) => {
    hadError = true;
    const noSpeech = event.error === "no-speech";
    browserEvent("voice_input_error", undefined, { reason: noSpeech ? "no_speech" : "recognition_error" });
    if (noSpeech) say("I didn’t hear a correction. Tap Speak and try again.");
    else showDictationFallback();
  };
  mic.onend = () => {
    voiceActive = false;
    audioSession();
    controls();
    if (transcript) {
      browserEvent("voice_input_result");
      correct(transcript, "browser_voice");
    } else if (!hadError) {
      say("I didn’t hear a correction. Tap Speak and try again.");
    }
  };
  try {
    audioSession("play-and-record");
    mic.start();
    voiceActive = true;
    browserEvent("voice_input_started");
    guidance.textContent = "Listening for a correction…";
    controls();
  } catch {
    voiceActive = false;
    audioSession();
    browserEvent("voice_input_error", undefined, { reason: "recognition_error" });
    showDictationFallback();
  }
});

request("/api/health").then(({ vision_configured: vision, pricing_configured: pricing }) => {
  automaticPrices = pricing;
  const note = byId("configuration");
  const messages = [];
  if (!vision) messages.push("Set GEMINI_API_KEY in .env and restart to enable book recognition.");
  note.textContent = messages.join(" ");
  note.hidden = !messages.length;
}).catch((error) => { guidance.textContent = error.message; });

if (recognitionAvailable) controls();
else showDictationFallback();
