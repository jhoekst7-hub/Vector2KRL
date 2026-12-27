"use strict";

const $ = id => document.getElementById(id);
const form = $("settings-form");
const fields = $("settings-fields");
const svg = $("preview-svg");
let worker;
const NS = "http://www.w3.org/2000/svg";
const state = {file: null, text: "", source: null, inspection: null, result: null, id: 0, selection: 0, view: null, fit: null, inFlight: false};

function startWorker() {
  worker = new Worker(new URL("worker.js?v=4", document.baseURI));
  worker.onmessage = handleWorkerMessage;
  worker.onerror = handleWorkerError;
  worker.postMessage({type: "warmup"});
}
function stopWork() {
  if (!state.inFlight) return;
  worker.terminate();
  state.inFlight = false;
  $("cancel-job").hidden = true;
  startWorker();
}

function announce(message) { $("live-status").textContent = message; }
function setStatus(message, kind = "") {
  $("preview-status").textContent = message;
  $("preview-status").className = `status-tag ${kind}`;
  announce(message);
}
function number(value, places = 2) {
  return Number.isFinite(Number(value)) ? Number(value).toLocaleString(undefined, {maximumFractionDigits: places}) : "—";
}
function showSitePreset(motion) {
  if (!motion) return;
  const value = n => number(n, 6);
  $("motion-summary").textContent =
    "Travel " + value(motion.travel_speed_pct) + "%; lift " + value(Math.min(40, motion.travel_speed_pct)) +
    "%; draw " + value(motion.draw_speed_ms) + " m/s; approach " + value(motion.plunge_speed_ms) +
    " m/s; retract " + value(motion.retract_speed_ms) + " m/s; axis acceleration " +
    value(motion.axis_acceleration_pct) + "%.";
  const home = [1,2,3,4,5,6].map(i => "A" + i + " " + value(motion["home_a" + i]) + "°").join(", ");
  $("cell-summary").textContent = "HOME: " + home + "; payload " + value(motion.payload_kg) +
    " kg; tool orientation A " + value(motion.orientation_a) + "°, B " + value(motion.orientation_b) +
    "°, C " + value(motion.orientation_c) + "°.";
}
function sizeText(width, height) { return `${number(width)} × ${number(height)} mm`; }
function setWarnings(warnings, pending = false) {
  const list = $("warning-list");
  list.replaceChildren();
  const messages = warnings && warnings.length ? warnings : [pending ? "Import an SVG to see file and conversion warnings." : "No additional conversion warnings."];
  for (const warning of messages) {
    const item = document.createElement("li");
    item.textContent = typeof warning === "string" ? warning : String(warning.message || warning);
    list.append(item);
  }
  $("warning-count").textContent = pending ? "Waiting for artwork" : `${warnings?.length || 0} ${(warnings?.length || 0) === 1 ? "warning" : "warnings"}`;
}
function clearOutput() {
  state.result = null;
  $("output-select").replaceChildren();
  $("file-select-label").hidden = true;
  $("code-status").textContent = "Generate paths to review output.";
  $("code-preview").textContent = "Your generated program will appear here.";
  $("download-buttons").replaceChildren();
  $("download-hint").textContent = "Output files become available after generation.";
}
function invalidate(previewChanged = false) {
  if (!state.inspection) return;
  const hadResult = Boolean(state.result);
  stopWork();
  state.id++;
  clearOutput();
  $("metrics").hidden = true;
  setWarnings(state.inspection.warnings || []);
  setStatus("Settings changed · regenerate", "changed");
  if (hadResult || previewChanged) showArtworkPreview();
}
function post(action, settings = {}) {
  const id = ++state.id;
  state.inFlight = true;
  $("cancel-job").hidden = false;
  setStatus(action === "inspect" ? "Inspecting artwork…" : "Generating paths…");
  worker.postMessage({id, request: {action, svg: state.text, filename: state.file.name, settings}});
}

async function loadArtwork(name, readText) {
  stopWork();
  const token = ++state.selection;
  state.id++;
  state.file = null;
  state.text = "";
  state.inspection = null;
  fields.disabled = true;
  clearOutput();
  $("source-meta").hidden = true;
  $("metrics").hidden = true;
  $("file-label").textContent = name;
  svg.setAttribute("hidden", "");
  $("bounds-readout").hidden = true;
  $("preview-empty").hidden = false;
  $("preview-empty").querySelector("strong").textContent = "Inspecting your artwork";
  $("preview-empty").querySelector("p").textContent = "The SVG is being read on your computer.";
  setWarnings([], true);
  if (!/\.svg$/i.test(name)) {
    setStatus("Choose an SVG file", "changed");
    setWarnings(["Only SVG files are supported. Choose a file ending in .svg."]);
    return;
  }
  try {
    const text = await readText();
    if (token !== state.selection) return;
    state.file = {name};
    state.text = text;
    post("inspect");
  } catch (error) {
    if (token !== state.selection) return;
    setStatus("Could not read file", "changed");
    setWarnings([`The file could not be read: ${error.message}`]);
  }
}

$("svg-file").addEventListener("change", event => {
  const file = event.target.files?.[0];
  if (!file) return;
  event.target.value = "";
  loadArtwork(file.name, () => file.text());
});

$("load-sample").addEventListener("click", () => {
  const name = $("artwork-sample").value;
  if (!["tennessee-power-t.svg", "ut-applied-engineering.svg", "motion-lab.svg"].includes(name)) return;
  loadArtwork(name, async () => {
    const response = await fetch(new URL(`samples/${name}`, document.baseURI));
    if (!response.ok) throw new Error(`Built-in artwork could not be loaded (${response.status}).`);
    return response.text();
  });
});

function updateDimensions(changed) {
  if (!state.inspection) return;
  const width = Number(state.inspection.artwork.width_mm);
  const height = Number(state.inspection.artwork.height_mm);
  if (width > 0 && height > 0) {
    if (changed === "width-mm") $("height-mm").value = String(Number(($("width-mm").value * height / width).toPrecision(10)));
    else $("width-mm").value = String(Number(($("height-mm").value * width / height).toPrecision(10)));
  }
}
function currentArtworkPreview() {
  if (!state.inspection) return null;
  const sourceWidth = Number(state.inspection.artwork.width_mm);
  const sourceHeight = Number(state.inspection.artwork.height_mm);
  const inputs = ["width-mm", "height-mm", "rotation-deg", "offset-x-mm", "offset-y-mm"];
  if (inputs.some(id => $(id).value === "" || !Number.isFinite(Number($(id).value)))) return null;
  const width = Number($("width-mm").value), height = Number($("height-mm").value);
  const rotation = Number($("rotation-deg").value);
  if (Math.abs(rotation) > 360 || width < 0 || height < 0 ||
      (sourceWidth > 1e-12 && width <= 0) || (sourceHeight > 1e-12 && height <= 0)) return null;
  const scale = sourceWidth > 1e-12 ? width / sourceWidth : height / sourceHeight;
  if (!Number.isFinite(scale) || scale <= 0) return null;
  const angle = rotation * Math.PI / 180, cosine = Math.cos(angle), sine = Math.sin(angle);
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  const rotated = (state.inspection.contours || []).map(contour => contour.filter(validPoint).map(point => {
    const x = Number(point[0]) * scale, y = Number(point[1]) * scale;
    const rx = cosine * x - sine * y, ry = sine * x + cosine * y;
    x0 = Math.min(x0, rx); y0 = Math.min(y0, ry);
    x1 = Math.max(x1, rx); y1 = Math.max(y1, ry);
    return [rx, ry];
  }));
  if (!Number.isFinite(x0)) return null;
  const origin = $("origin").value;
  const anchorX = origin.endsWith("left") ? x0 : origin.endsWith("right") ? x1 : (x0 + x1) / 2;
  const anchorY = origin.startsWith("Bottom") ? y0 : origin.startsWith("Top") ? y1 : (y0 + y1) / 2;
  const dx = Number($("offset-x-mm").value) - anchorX, dy = Number($("offset-y-mm").value) - anchorY;
  return {...state.inspection, contours: rotated.map(contour => contour.map(([x, y]) => [x + dx, y + dy]))};
}
function showArtworkPreview() {
  const preview = currentArtworkPreview();
  if (preview) showPreview(preview, false);
}
const artworkInputs = new Set(["width-mm", "height-mm", "rotation-deg", "origin", "offset-x-mm", "offset-y-mm"]);
form.addEventListener("input", event => {
  if (event.target.id === "width-mm" || event.target.id === "height-mm") updateDimensions(event.target.id);
  invalidate(artworkInputs.has(event.target.id));
});
form.addEventListener("change", event => {
  if (event.target.tagName === "SELECT") invalidate(true);
});
form.addEventListener("submit", event => {
  event.preventDefault();
  if (!state.file || !state.inspection) return;
  if (!form.checkValidity()) {
    const invalid = form.querySelector("input:invalid, select:invalid");
    if (invalid) { invalid.closest("details")?.setAttribute("open", ""); invalid.reportValidity(); }
    return;
  }
  const data = new FormData(form);
  const settings = {};
  for (const [key, value] of data.entries()) settings[key] = ["origin", "program_name"].includes(key) ? String(value) : Number(value);
  if (Object.values(settings).some(value => typeof value === "number" && !Number.isFinite(value))) {
    setWarnings(["All numerical settings must be finite numbers."]); return;
  }
  if (!(settings.width_mm > 0 || settings.height_mm > 0)) {
    setWarnings(["The artwork must have a positive width or height."]); return;
  }
  if (settings.draw_z_mm >= settings.standoff_z_mm || settings.standoff_z_mm >= settings.clearance_z_mm) {
    setWarnings(["Approach Z must be above drawing Z, and clearance Z must be above approach Z."]); return;
  }
  clearOutput();
  post("generate", settings);
});

function handleWorkerMessage(event) {
  const message = event.data;
  if (message.type === "engine-progress") {
    $("engine-status").textContent = message.message;
    return;
  }
  if (message.type === "engine-ready") {
    $("engine-status").textContent = message.accelerated ? "Fast local engine ready." : "Local engine ready; faster geometry tools could not be loaded.";
    showSitePreset(message.sitePreset);
    return;
  }
  if (message.type === "engine-unavailable") {
    $("engine-status").textContent = "Engine unavailable. It will retry when you choose artwork.";
    $("motion-summary").textContent = "The engine must load to display the preset speeds.";
    $("cell-summary").textContent = "The engine must load to display HOME and payload.";
    return;
  }
  if (message.type === "progress") {
    if (!message.id || message.id === state.id) announce(message.message);
    return;
  }
  if (message.id !== state.id) return;
  state.inFlight = false;
  $("cancel-job").hidden = true;
  if (message.type === "error" || !message.response?.ok) {
    const error = message.error || message.response?.error || "An unknown conversion error occurred.";
    setStatus("Action failed", "changed");
    setWarnings([error]);
    return;
  }
  const result = message.response;
  if (!state.inspection) {
    state.inspection = result;
    state.source = result.source;
    const artwork = result.artwork;
    $("source-frame").textContent = result.source.width_mm != null && result.source.height_mm != null ? sizeText(result.source.width_mm, result.source.height_mm) : "Not specified";
    $("source-units").textContent = result.source.units || "Not specified";
    $("source-bounds").textContent = sizeText(artwork.width_mm, artwork.height_mm);
    $("source-meta").hidden = false;
    $("width-mm").value = String(Number(Number(artwork.width_mm).toPrecision(10)));
    $("height-mm").value = String(Number(Number(artwork.height_mm).toPrecision(10)));
    $("width-mm").readOnly = Number(artwork.width_mm) === 0;
    $("height-mm").readOnly = Number(artwork.height_mm) === 0;
    fields.disabled = false;
    setWarnings(result.warnings || []);
    setStatus("Artwork ready", "ready");
    showArtworkPreview();
  } else {
    state.result = result;
    setWarnings(result.warnings || []);
    setStatus("Paths generated", "ready");
    showPreview(result, true);
    showOutput(result);
  }
}
function handleWorkerError() {
  state.inFlight = false;
  $("cancel-job").hidden = true;
  setStatus("Engine unavailable", "changed");
  setWarnings(["The browser could not start the conversion worker. Reload the page and check your connection."]);
}
$("cancel-job").addEventListener("click", () => {
  stopWork();
  state.id++;
  if (state.inspection) {
    setWarnings(state.inspection.warnings || []);
    setStatus("Generation cancelled", "changed");
    showArtworkPreview();
  } else {
    setStatus("Inspection cancelled", "changed");
    $("preview-empty").querySelector("strong").textContent = "Inspection cancelled";
    $("preview-empty").querySelector("p").textContent = "Choose an SVG when you are ready to try again.";
  }
});
startWorker();

function element(name, attrs = {}) {
  const el = document.createElementNS(NS, name);
  for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, String(value));
  return el;
}
function validPoint(point) { return Array.isArray(point) && point.length >= 2 && Number.isFinite(Number(point[0])) && Number.isFinite(Number(point[1])); }
function polylinePath(points) {
  return points.filter(validPoint).map((point, i) => `${i ? "L" : "M"}${Number(point[0])},${-Number(point[1])}`).join(" ");
}
function showPreview(result, generated) {
  const paths = generated ? (result.strokes || []).map(stroke => stroke.points || []) : (result.contours || []);
  const pts = paths.flat().filter(validPoint);
  svg.replaceChildren();
  if (!pts.length) {
    svg.setAttribute("hidden", ""); $("preview-empty").hidden = false;
    $("bounds-readout").hidden = true;
    $("preview-empty").querySelector("strong").textContent = "No preview available";
    $("preview-empty").querySelector("p").textContent = "Review the messages below, then choose or adjust your artwork.";
    return;
  }
  svg.removeAttribute("hidden"); $("preview-empty").hidden = true;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const [x, y] of pts) { x0 = Math.min(x0, Number(x)); x1 = Math.max(x1, Number(x)); y0 = Math.min(y0, Number(y)); y1 = Math.max(y1, Number(y)); }
  $("bounds-readout").hidden = false;
  $("bounds-readout").textContent = `${generated ? "BASE" : "IMPORTED"}  X ${number(x0)} to ${number(x1)} · Y ${number(y0)} to ${number(y1)} mm`;
  const span = Math.max(x1 - x0, y1 - y0, 1);
  const pad = span * 0.12;
  state.fit = {x: x0 - pad, y: -y1 - pad, w: Math.max(x1 - x0 + pad * 2, span * 0.35), h: Math.max(y1 - y0 + pad * 2, span * 0.35)};
  state.view = {...state.fit};
  const defs = element("defs");
  const grid = element("pattern", {id:"grid", patternUnits:"userSpaceOnUse", width:span / 10, height:span / 10});
  grid.append(element("path", {d:`M ${span / 10} 0 L 0 0 0 ${span / 10}`, fill:"none", stroke:"#dce9e5", "stroke-width":1, "vector-effect":"non-scaling-stroke"}));
  defs.append(grid); svg.append(defs);
  svg.append(element("rect", {x:x0 - span * 20, y:-y1 - span * 20, width:span * 41, height:span * 41, fill:"url(#grid)"}));
  if (x0 - pad <= 0 && x1 + pad >= 0) svg.append(element("line", {x1:0,y1:-y1-span,x2:0,y2:-y0+span,stroke:"#b8d2ce","stroke-width":1,"vector-effect":"non-scaling-stroke"}));
  if (y0 - pad <= 0 && y1 + pad >= 0) svg.append(element("line", {x1:x0-span,y1:0,x2:x1+span,y2:0,stroke:"#b8d2ce","stroke-width":1,"vector-effect":"non-scaling-stroke"}));
  if (generated) {
    let previous = null;
    for (const move of result.moves || []) {
      if (move.axis) { previous = null; continue; }
      const current = [Number(move.x), Number(move.y)];
      if (!current.every(Number.isFinite)) { previous = null; continue; }
      if (String(move.kind).toLowerCase() === "travel" && previous && (previous[0] !== current[0] || previous[1] !== current[1])) {
        svg.append(element("path", {d:polylinePath([previous,current]),fill:"none",stroke:"#b97838","stroke-width":1.4,"stroke-dasharray":"5 5","vector-effect":"non-scaling-stroke"}));
      }
      previous = current;
    }
  }
  const maxMarkers = 600;
  paths.forEach((points, index) => {
    const valid = points.filter(validPoint);
    if (valid.length < 2) return;
    svg.append(element("path", {d:polylinePath(valid),fill:"none",stroke:generated ? "#087781" : "#71958f","stroke-width":generated ? 2.1 : 1.7,"stroke-linecap":"round","stroke-linejoin":"round","vector-effect":"non-scaling-stroke"}));
    if (!generated || index >= maxMarkers) return;
    const first = valid[0];
    svg.append(element("circle", {cx:first[0],cy:-first[1],r:span * .007,fill:"#fff",stroke:"#087781","stroke-width":1.7,"vector-effect":"non-scaling-stroke"}));
    let best = null, longest = 0;
    for (let i = 1; i < valid.length; i++) {
      const a = valid[i-1], b = valid[i], length = Math.hypot(b[0]-a[0],b[1]-a[1]);
      if (length > longest) { longest = length; best = [a,b]; }
    }
    if (best && longest > span * .005) {
      const [a,b] = best, ux = (b[0]-a[0])/longest, uy = -(b[1]-a[1])/longest;
      const mx = (Number(a[0])+Number(b[0]))/2, my = -(Number(a[1])+Number(b[1]))/2, s = Math.min(span*.012,longest*.22);
      const d = `M ${mx+ux*s} ${my+uy*s} L ${mx-ux*s-uy*s*.65} ${my-uy*s+ux*s*.65} L ${mx-ux*s+uy*s*.65} ${my-uy*s-ux*s*.65} Z`;
      svg.append(element("path", {d,fill:"#075963"}));
    }
  });
  applyView();
  if (generated) {
    const report = result.report || {};
    $("metrics").hidden = false;
    $("metric-size").textContent = sizeText(result.artwork.width_mm, result.artwork.height_mm);
    $("metric-strokes").textContent = number(report.stroke_count ?? paths.length, 0);
    $("metric-draw").textContent = report.draw_length_mm == null ? "—" : `${number(report.draw_length_mm)} mm`;
    $("metric-travel").textContent = report.travel_length_mm == null ? "—" : `${number(report.travel_length_mm)} mm`;
    $("preview-note").textContent = paths.length > maxMarkers ? `Starts and arrows shown for first ${maxMarkers} strokes. Travel is an endpoint illustration.` : "Travel is an endpoint illustration, not robot simulation.";
  }
}
function applyView() { if (state.view) svg.setAttribute("viewBox", `${state.view.x} ${state.view.y} ${state.view.w} ${state.view.h}`); }
function zoom(factor) {
  if (!state.view) return;
  const old = state.view, w = old.w * factor, h = old.h * factor;
  state.view = {x:old.x + (old.w-w)/2,y:old.y+(old.h-h)/2,w,h}; applyView();
}
$("zoom-in").addEventListener("click", () => zoom(.8));
$("zoom-out").addEventListener("click", () => zoom(1.25));
$("zoom-fit").addEventListener("click", () => { if (state.fit) { state.view = {...state.fit}; applyView(); } });

function showOutput(result) {
  const files = result.files || [];
  const select = $("output-select");
  select.replaceChildren();
  $("download-buttons").replaceChildren();
  files.forEach((file, index) => {
    const option = document.createElement("option"); option.value = String(index); option.textContent = file.name; select.append(option);
    const button = document.createElement("button"); button.type = "button"; button.className = "button button-download"; button.textContent = `Download ${file.name}`;
    button.addEventListener("click", () => download(file)); $("download-buttons").append(button);
  });
  $("file-select-label").hidden = files.length < 2;
  $("code-status").textContent = files.length ? "Review the generated file before downloading." : "The conversion produced no files.";
  $("download-hint").textContent = files.length ? "Review and simulate before robot operation." : "Check the warnings above.";
  function showSelected() { $("code-preview").textContent = files[Number(select.value)]?.content || "No program was generated."; }
  select.onchange = showSelected;
  showSelected();
}
function download(file) {
  let bytes;
  if (file.bytes_base64) {
    const binary = atob(file.bytes_base64);
    bytes = Uint8Array.from(binary, character => character.charCodeAt(0));
  } else {
    bytes = new TextEncoder().encode(file.content);
  }
  const url = URL.createObjectURL(new Blob([bytes], {type:"application/octet-stream"}));
  const anchor = document.createElement("a"); anchor.href = url; anchor.download = file.name; anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
