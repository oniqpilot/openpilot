import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const source = readFileSync(new URL('../js/realtime/carrot_map.js', import.meta.url), 'utf8');

// Every display prerequisite is met; only kmap_url differs between runs.
function startMap(kmapUrl) {
  const navigations = [];
  const classes = new Set();
  const classList = { add: name => classes.add(name), remove: name => classes.delete(name), toggle() {}, contains: name => classes.has(name) };
  const dock = { hidden: true, dataset: {}, classList, style: { setProperty() {} }, querySelector: () => null,
    setAttribute() {}, removeAttribute() {}, addEventListener() {} };
  const attributes = new Map();
  const frame = { contentWindow: null, addEventListener() {}, getAttribute: name => attributes.get(name) ?? null,
    setAttribute(name, value) { attributes.set(name, value); if (name === 'src') navigations.push(value); },
    removeAttribute: name => attributes.delete(name) };
  const window = {
    location: { href: 'http://192.168.0.10:4561/', hostname: '192.168.0.10', search: '' },
    localStorage: { length: 0, getItem: () => null, setItem() {}, removeItem() {}, key: () => null },
    CarrotWebSettingsState: { kmap_url: kmapUrl, kmap_enabled: true },
    CarrotLayout: { isWide: () => true },
    CarrotVisionState: { active: true, controlState: 'live' },
    addEventListener() {}, setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {},
    requestAnimationFrame: () => 1,
  };
  const document = { readyState: 'complete', visibilityState: 'visible', body: { dataset: { page: 'carrot' } },
    getElementById: id => ({ carrotMapDock: dock, carrotMapFrame: frame })[id] ?? null,
    querySelector: () => null, addEventListener() {} };
  vm.runInNewContext(source, { window, document, URL, URLSearchParams, console });
  window.CarrotMap.sync();
  return { map: window.CarrotMap, navigations, visible: () => classes.has('is-visible') };
}

test('without a configured KMap URL the overlay never navigates its iframe', () => {
  const { map, navigations, visible } = startMap('');
  assert.equal(map.shouldRun(), false);
  assert.deepEqual(navigations, []);
  assert.equal(visible(), false);
});

test('a configured KMap URL loads that frame', () => {
  const { navigations, visible } = startMap('https://map.invalid/kmap/');
  assert.equal(navigations.length, 1);
  assert.match(navigations[0], /^https:\/\/map\.invalid\/kmap\/\?/);
  assert.equal(visible(), true);
});
