/* The worker is the only component that receives artwork; it never posts it to a server. */
const PYODIDE_URL = "https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";
let runtimePromise;
let queue = Promise.resolve();

async function checkedFetch(path) {
  const response = await fetch(new URL(path, self.location.href));
  if (!response.ok) throw new Error(`Could not load ${path} (${response.status}).`);
  return response;
}

async function initialize() {
  self.postMessage({type: "progress", message: "Loading the local conversion engine (about 14 MB on first use)…"});
  try {
    importScripts(`${PYODIDE_URL}pyodide.js`);
    const [py, manifestResponse, bridgeResponse] = await Promise.all([
      loadPyodide({indexURL: PYODIDE_URL}), checkedFetch("engine/manifest.json"), checkedFetch("bridge.py")
    ]);
    const manifest = await manifestResponse.json();
    const names = Array.isArray(manifest) ? manifest : manifest.files;
    if (!Array.isArray(names) || names.some(name => !/^[A-Za-z_][A-Za-z0-9_]*\.py$/.test(name))) {
      throw new Error("The engine manifest is invalid.");
    }
    py.FS.mkdirTree("/app/engine");
    await Promise.all(names.map(async name => {
      const text = await (await checkedFetch(`engine/${name}`)).text();
      py.FS.writeFile(`/app/engine/${name}`, text, {encoding: "utf8"});
    }));
    py.FS.writeFile("/app/bridge.py", await bridgeResponse.text(), {encoding: "utf8"});
    await py.runPythonAsync("import sys\nsys.path[:0] = ['/app', '/app/engine']\nimport bridge");
    return py;
  } catch (error) {
    runtimePromise = null;
    throw new Error(`The conversion engine could not start. Check your internet connection and reload the page. ${error.message}`);
  }
}

async function processRequest(message) {
  try {
    if (!runtimePromise) runtimePromise = initialize();
    const py = await runtimePromise;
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
  queue = queue.then(() => processRequest(event.data), () => processRequest(event.data));
};
