const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../web/app.js'), 'utf8');

// SVG elements do not reflect a .hidden property to their hidden attribute.
class FakeNode {
  constructor(tag = '') { this.tagName = tag.toUpperCase(); this.attributes = new Map(); this.children = []; this.value = ''; this.textContent = ''; }
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  removeAttribute(name) { this.attributes.delete(name); }
  hasAttribute(name) { return this.attributes.has(name); }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  addEventListener() {}
  querySelector(tag) { if (!this.nested) this.nested = {}; return this.nested[tag] ||= new FakeHtml(tag); }
}
class FakeHtml extends FakeNode {
  get hidden() { return this.hasAttribute('hidden'); }
  set hidden(value) { if (value) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); }
}
class FakeSvg extends FakeNode {}

function makeApp() {
  const elements = new Map();
  const preview = new FakeSvg('svg');
  preview.setAttribute('hidden', '');
  elements.set('preview-svg', preview);
  const document = {
    baseURI: 'http://localhost/Vector2KRL/',
    getElementById(id) { if (!elements.has(id)) elements.set(id, new FakeHtml()); return elements.get(id); },
    createElement(tag) { return new FakeHtml(tag); },
    createElementNS(_ns, tag) { return new FakeSvg(tag); },
  };
  class Worker { postMessage() {} terminate() {} }
  const context = vm.createContext({document, Worker, URL, setTimeout, console});
  vm.runInContext(source, context);
  return {context, elements, preview};
}

test('imported and generated paths make the SVG preview visible', () => {
  const app = makeApp();
  vm.runInContext(`
    state.id = 1;
    state.inFlight = true;
    handleWorkerMessage({data: {type: 'result', id: 1, response: {
      ok: true, source: {width_mm: 100, height_mm: 50, units: 'mm'},
      artwork: {width_mm: 100, height_mm: 50},
      contours: [[[0, 0], [100, 0], [100, 50]]], warnings: []
    }}});
  `, app.context);
  assert.equal(app.preview.hasAttribute('hidden'), false, 'imported paths should be shown');
  assert.equal(app.elements.get('preview-empty').hidden, true);
  assert.ok(app.preview.children.some(node => node.tagName === 'PATH'));

  vm.runInContext(`
    state.id = 2;
    handleWorkerMessage({data: {type: 'result', id: 2, response: {
      ok: true, artwork: {width_mm: 100, height_mm: 50},
      strokes: [{points: [[0, 0], [100, 0], [100, 50]]}], moves: [],
      report: {stroke_count: 1}, warnings: [], files: [{name: 'DRAW.src', content: 'END'}]
    }}});
  `, app.context);
  assert.equal(app.preview.hasAttribute('hidden'), false, 'generated paths should be shown');

  vm.runInContext(`loadArtwork('new.svg', () => new Promise(() => {}));`, app.context);
  assert.equal(app.preview.hasAttribute('hidden'), true, 'old paths should hide when loading new artwork');
});

test('an empty preview hides the SVG and shows the empty state', () => {
  const app = makeApp();
  app.preview.removeAttribute('hidden');
  vm.runInContext(`showPreview({contours: []}, false);`, app.context);
  assert.equal(app.preview.hasAttribute('hidden'), true);
  assert.equal(app.elements.get('preview-empty').hidden, false);
});
