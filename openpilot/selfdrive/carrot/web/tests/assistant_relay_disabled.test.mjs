import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { ASSISTANT_RELAY, ASSISTANT_SESSION_KEY, sessionValid } from '../src/features/tools/assistant_policy.js';

function memoryStorage(entries) {
  const stored = new Map(entries);
  return { stored, getItem: key => stored.get(key) ?? null, setItem: (key, value) => stored.set(key, value), removeItem: key => stored.delete(key) };
}

function fakeDocument() {
  const byId = new Map(), created = [], listeners = [];
  function element(tag) {
    const node = { tag, children: [], style: {}, hidden: false, disabled: false, textContent: '', value: '', html: '',
      append(...nodes) { this.children.push(...nodes); }, prepend(...nodes) { this.children.unshift(...nodes); }, after() {},
      setAttribute() {}, addEventListener() {}, querySelector: selector => byId.get(selector.slice(1)) ?? null,
      set innerHTML(value) { this.html = value; register(value); }, get innerHTML() { return this.html; } };
    created.push(node);
    return node;
  }
  function register(html) {
    for (const [, id] of html.matchAll(/id="([^"]+)"/g)) byId.set(id, element('markup'));
  }
  return { byId, created, listeners, register, createElement: element, getElementById: id => byId.get(id) ?? null,
    querySelector: () => null, addEventListener: (type, handler) => listeners.push({ type, handler }), hidden: false, activeElement: null };
}

test('a saved pairing from an upgraded device is discarded and no relay request is ever scheduled', async () => {
  const saved = JSON.stringify({ browser_token: 'b'.repeat(43), expires_at: Date.now() + 3_600_000, connected: true, account_linked: true });
  assert.equal(sessionValid(JSON.parse(saved)), true);
  assert.equal(ASSISTANT_RELAY, '');
  const local = memoryStorage([[ASSISTANT_SESSION_KEY, saved]]);
  const tab = memoryStorage([[ASSISTANT_SESSION_KEY, saved]]);
  const document = fakeDocument(), requests = [], timers = [];
  const realSetTimeout = globalThis.setTimeout;
  globalThis.localStorage = local;
  globalThis.sessionStorage = tab;
  globalThis.document = document;
  globalThis.fetch = async url => { requests.push(String(url)); return { ok: true, json: async () => ({}) }; };
  globalThis.setTimeout = (handler, delay) => { timers.push(delay); return 0; };
  globalThis.appAlert = async (_message, options) => document.register(options.messageHtml);
  try {
    const assistant = await import('../src/features/tools/assistant.js');
    assert.equal(local.stored.has(ASSISTANT_SESSION_KEY), false);
    assert.equal(tab.stored.has(ASSISTANT_SESSION_KEY), false);

    assistant.openAssistantDialog();
    const details = document.created.filter(node => node.tag === 'details');
    const pairing = details.find(node => node.html.includes('assistantAccountPair'));
    const approval = details.find(node => node.children.some(child => child.href?.includes('plugins-settings')));
    assert.equal(pairing.hidden, true);
    assert.equal(approval.hidden, true);
    assert.equal(document.byId.get('assistantDisconnect').disabled, true);
    assert.match(document.byId.get('assistantStatus').textContent, /no relay server/);

    const visibility = document.listeners.filter(entry => entry.type === 'visibilitychange');
    assert.ok(visibility.length >= 1);
    for (const { handler } of visibility) handler();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(requests, []);
    assert.deepEqual(timers, []);
  } finally {
    globalThis.setTimeout = realSetTimeout;
  }
});

test('the configured assistant dialog names the registered plugin when translations are unavailable', () => {
  const source = readFileSync(new URL('../src/features/tools/assistant.js', import.meta.url), 'utf8');
  const fallback = source.match(/^const text = .*$/m)?.[0];
  const start = source.indexOf('export function openAssistantDialog()');
  const end = source.indexOf("\ndocument.addEventListener('visibilitychange'", start);
  assert.ok(fallback && start >= 0 && end > start);

  const document = fakeDocument();
  const context = vm.createContext({
    document, ASSISTANT_RELAY: 'https://relay.invalid', CHATGPT_INSTALL_URL: 'https://install.invalid',
    session: null, state: '',
    getUIText: () => undefined,
    appAlert: async (_message, options) => document.register(options.messageHtml),
    mountSettingAccess() {}, mountDriveAccess() {}, mountToolsAccess() {},
  });
  vm.runInContext(fallback, context);
  vm.runInContext(source.slice(start, end).replace(/^export /, ''), context);
  context.openAssistantDialog();

  const details = document.created.filter(node => node.tag === 'details');
  const pairing = details.find(node => node.html.includes('assistantAccountPair'));
  const approval = details.find(node => node.children.some(child => child.href?.includes('plugins-settings')));
  assert.equal(pairing.hidden, false);
  assert.equal(approval.hidden, false);
  const reconnect = pairing.children.find(child => child.textContent.startsWith('Already installed:'));
  const approvalHelp = approval.children.find(child => child.textContent.startsWith('ONIQPILOT device access'));
  const approvalRefresh = approval.children.find(child => child.textContent.startsWith('If old confirmation'));
  assert.match(reconnect.textContent, /Installed > your connected plugin > Reconnect/);
  assert.match(document.byId.get('assistantAccountHelp').textContent, /Name it ONIQPILOT/);
  assert.match(approvalHelp.textContent, /your connected plugin > Permissions/);
  assert.match(approvalRefresh.textContent, /refresh tools in the settings for your connected plugin/);
});
