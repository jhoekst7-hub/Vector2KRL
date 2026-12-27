const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../web/app.js'), 'utf8');
const page = fs.readFileSync(path.join(__dirname, '../web/index.html'), 'utf8');
const motion = JSON.parse(fs.readFileSync(path.join(__dirname, '../web/lite-settings.json'), 'utf8'));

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
  for (const [id, value] of Object.entries({'rotation-deg': '0', 'offset-x-mm': '0', 'offset-y-mm': '0', origin: 'Bottom left'})) {
    document.getElementById(id).value = value;
  }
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

test('robot presets are displayed without editable speed, HOME, payload, or orientation inputs', () => {
  const app = makeApp();
  app.context.testMotion = motion;
  vm.runInContext("handleWorkerMessage({data: {type: 'engine-ready', accelerated: true, sitePreset: testMotion}})", app.context);
  const summary = app.elements.get('motion-summary').textContent;
  assert.ok(summary.includes('Travel ' + motion.travel_speed_pct + '%'));
  assert.ok(summary.includes('draw ' + motion.draw_speed_ms + ' m/s'));
  assert.ok(summary.includes('axis acceleration ' + motion.axis_acceleration_pct + '%'));
  assert.ok(app.elements.get('cell-summary').textContent.includes('payload ' + motion.payload_kg + ' kg'));
  assert.doesNotMatch(page, /name="(?:travel_speed_pct|draw_speed_ms|plunge_speed_ms|retract_speed_ms|home_a[1-6]|orientation_[abc]|payload_kg)"/);
  assert.match(page, /name="rotation_deg"/);
});

test('rotation preview preserves original size and places rotated bounds at the selected origin', () => {
  const app = makeApp();
  const coords = vm.runInContext(`
    state.inspection = {artwork: {width_mm: 60, height_mm: 30},
      contours: [[[0,0],[60,0],[60,30],[0,30],[0,0]]]};
    $('width-mm').value = '120'; $('height-mm').value = '60';
    $('rotation-deg').value = '90'; $('origin').value = 'Center';
    $('offset-x-mm').value = '10'; $('offset-y-mm').value = '-5';
    currentArtworkPreview().contours[0];
  `, app.context);
  const expected = [[40,-65],[40,55],[-20,55],[-20,-65],[40,-65]];
  for (let i = 0; i < expected.length; i++) {
    assert.ok(Math.abs(coords[i][0] - expected[i][0]) < 1e-9);
    assert.ok(Math.abs(coords[i][1] - expected[i][1]) < 1e-9);
  }
});
