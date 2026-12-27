const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../web/worker.js'), 'utf8');
const preset = JSON.parse(fs.readFileSync(path.join(__dirname, '../web/lite-settings.json'), 'utf8'));

function createWorker({packageError = false, fetchFailures = 0} = {}) {
  const events = [], files = new Map(), values = new Map(), fetchOptions = [];
  let runtimeLoads = 0, requests = 0, installs = 0;
  const py = {
    FS: {mkdirTree() {}, writeFile(name, text) { files.set(name, text); }},
    globals: {set(name, value) { values.set(name, value); }, delete(name) { values.delete(name); }},
    async loadPackage() { installs++; if (packageError) throw new Error('package unavailable'); },
    async runPythonAsync(code) {
      return code.includes('json.dumps') ? JSON.stringify({ok: true, action: JSON.parse(values.get('_web_request')).action}) : null;
    },
  };
  const scope = {
    URL, Promise, JSON, Object, Error,
    self: {location: {href: 'https://example.invalid/Vector2KRL/worker.js'}, postMessage(message) { events.push(message); }},
    importScripts() {},
    async loadPyodide() { runtimeLoads++; return py; },
    async fetch(_url, options) {
      requests++;
      fetchOptions.push(options);
      if (fetchFailures-- > 0) return {ok: false, status: 503};
      return {ok: true, async json() { return {bridge: '# bridge', modules: {'engine.py': '# engine'}, motion_preset: preset}; }};
    },
  };
  vm.runInNewContext(source, scope);
  return {scope, events, files, fetchOptions, get counts() { return {runtimeLoads, requests, installs}; }};
}

async function waitFor(events, predicate) {
  for (let attempt = 0; attempt < 200; attempt++) {
    const found = events.find(predicate);
    if (found) return found;
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  assert.fail('Expected worker message was not received');
}

test('warmup and an immediate request share one initialization', async () => {
  const worker = createWorker();
  worker.scope.self.onmessage({data: {type: 'warmup'}});
  worker.scope.self.onmessage({data: {id: 7, request: {action: 'inspect'}}});
  const result = await waitFor(worker.events, event => event.type === 'result');
  assert.equal(result.id, 7);
  assert.equal(result.response.action, 'inspect');
  assert.equal(worker.events.find(event => event.type === 'engine-ready').accelerated, true);
  assert.deepEqual(worker.counts, {runtimeLoads: 1, requests: 1, installs: 1});
  assert.equal(worker.files.get('/app/engine/engine.py'), '# engine');
  assert.equal(worker.files.get('/app/bridge.py'), '# bridge');
  assert.deepEqual(JSON.parse(worker.files.get('/app/lite-settings.json')), preset);
  assert.equal(worker.events.find(event => event.type === 'engine-ready').motionPreset.draw_speed_ms, preset.draw_speed_ms);
  assert.equal(worker.fetchOptions[0].cache, 'no-cache');
});

test('conversion remains available when optional acceleration fails', async () => {
  const worker = createWorker({packageError: true});
  worker.scope.self.onmessage({data: {type: 'warmup'}});
  const ready = await waitFor(worker.events, event => event.type === 'engine-ready');
  assert.equal(ready.accelerated, false);
  worker.scope.self.onmessage({data: {id: 9, request: {action: 'generate'}}});
  const result = await waitFor(worker.events, event => event.type === 'result');
  assert.equal(result.response.action, 'generate');
});

test('a failed warmup retries when artwork is selected', async () => {
  const worker = createWorker({fetchFailures: 1});
  worker.scope.self.onmessage({data: {type: 'warmup'}});
  await waitFor(worker.events, event => event.type === 'engine-unavailable');
  worker.scope.self.onmessage({data: {id: 11, request: {action: 'inspect'}}});
  const result = await waitFor(worker.events, event => event.type === 'result');
  assert.equal(result.response.action, 'inspect');
  assert.equal(worker.counts.requests, 2);
});
