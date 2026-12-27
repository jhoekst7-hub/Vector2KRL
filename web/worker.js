/* The worker is the only component that receives artwork; it never posts it to a server. */
const PYODIDE_URL = "https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";
let runtimePromise;
let queue = Promise.resolve();

async function checkedFetch(path) {
  // Revalidate the bundle so publisher changes reach returning visitors.
  const response = await fetch(new URL(path, self.location.href), {cache: "no-cache"});
  if (!response.ok) throw new Error(`Could not load ${path} (${response.status}).`);
  return response;
}

async function initialize() {
  self.postMessage({type: "engine-progress", message: "Preparing the local conversion engine…"});
  try {
    importScripts(`${PYODIDE_URL}pyodide.js`);
    const [py, bundleResponse] = await Promise.all([
      loadPyodide({indexURL: PYODIDE_URL}), checkedFetch("engine/bundle.json?v=3")
    ]);
    const bundle = await bundleResponse.json();
    const entries = Object.entries(bundle.modules || {});
    if (typeof bundle.bridge !== "string" || !bundle.motion_preset ||
      typeof bundle.motion_preset !== "object" || Array.isArray(bundle.motion_preset) ||
      !entries.length || entries.some(([name, text]) =>
      !/^[A-Za-z_][A-Za-z0-9_]*\.py$/.test(name) || typeof text !== "string")) {
      throw new Error("The engine bundle is invalid.");
    }
    py.FS.mkdirTree("/app/engine");
    for (const [name, text] of entries) {
      py.FS.writeFile(`/app/engine/${name}`, text, {encoding: "utf8"});
    }
    py.FS.writeFile("/app/bridge.py", bundle.bridge, {encoding: "utf8"});
    py.FS.writeFile("/app/lite-settings.json", JSON.stringify(bundle.motion_preset), {encoding: "utf8"});
    let accelerated = false;
    try {
      self.postMessage({type: "engine-progress", message: "Loading the faster geometry engine…"});
      await py.loadPackage(["numpy", "shapely"]);
      await py.runPythonAsync("import numpy, shapely");
      accelerated = true;
    } catch (_) {
      // The same geometry checks remain available in the standard library.
    }
    await py.runPythonAsync("import sys\nsys.path[:0] = ['/app', '/app/engine']\nimport bridge\nbridge._motion_settings()");
    return {py, accelerated, motionPreset: bundle.motion_preset};
  } catch (error) {
    throw new Error(`The conversion engine could not start. Check your internet connection and reload the page. ${error.message}`);
  }
}

function getRuntime() {
  if (!runtimePromise) {
    runtimePromise = initialize().then(runtime => {
      self.postMessage({type: "engine-ready", accelerated: runtime.accelerated, motionPreset: runtime.motionPreset});
      return runtime;
    }).catch(error => {
      runtimePromise = null;
      self.postMessage({type: "engine-unavailable"});
      throw error;
    });
  }
  return runtimePromise;
}

async function processRequest(message) {
  try {
    const {py} = await getRuntime();
    self.postMessage({type: "progress", id: message.id, message: message.request.action === "inspect" ? "Inspecting SVG locally…" : "Generating paths and KRL locally…"});
    py.globals.set("_web_request", JSON.stringify(message.request));
    try {
      const json = await py.runPythonAsync("import json\njson.dumps(bridge.run(json.loads(_web_request)), allow_nan=False)");
      self.postMessage({type: "result", id: message.id, response: JSON.parse(json)});
    } finally {
      py.globals.delete("_web_request");
    }
  } catch (error) {
    self.postMessage({type: "error", id: message.id, error: error.message || String(error)});
  }
}
self.onmessage = event => {
  if (event.data.type === "warmup") {
    getRuntime().catch(() => {});
    return;
  }
  queue = queue.then(() => processRequest(event.data), () => processRequest(event.data));
};
