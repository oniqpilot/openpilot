import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const root = new URL("../", import.meta.url);
const source = readFileSync(new URL("js/shared/ui/navigation.js", root), "utf8");
const html = readFileSync(new URL("index.html", root), "utf8");
const startState = readFileSync(new URL("src/features/tools/web_settings/state.js", root), "utf8");

function functionSource(text, name) {
  const start = text.search(new RegExp(`^(?:async )?function ${name}\\(`, "m"));
  assert.notEqual(start, -1);
  return text.slice(start, text.indexOf("\n}", start) + 2);
}

function navigationContext(allowed = false) {
  const calls = [];
  const context = vm.createContext({
    PAGE_ELEMENTS: Object.fromEntries(["setting", "tools", "logs", "terminal", "carrot"].map(page => [page, { style: {} }])),
    terminalNavigationAllowed: allowed,
    terminalNavigationPermissionKnown: false,
    pendingTerminalStartPage: false,
    CURRENT_PAGE: "branch",
    window: {},
    document: { body: {}, documentElement: { dataset: {} } },
    pageTransitionTimer: null,
    syncPageDataset: () => {}, syncNavActivePage: () => {}, syncSettingSplitLayoutClass: () => {},
    shouldUseSettingSplitLayout: () => false,
    commitPageChange: page => { calls.push(page); context.CURRENT_PAGE = page; },
    closeSettingSearchPanel: () => {},
  });
  vm.runInContext(functionSource(source, "normalizeConsolePage"), context);
  vm.runInContext(functionSource(source, "showPage"), context);
  return { context, calls };
}

test("legacy Drive routes enter Settings without starting Drive page work", () => {
  const { context, calls } = navigationContext();
  vm.runInContext('showPage("carrot"); showPage("home");', context);
  assert.deepEqual(calls, ["setting"]);
});

test("terminal navigation opens only after the device permission is granted", () => {
  const { context, calls } = navigationContext();
  vm.runInContext('showPage("terminal"); terminalNavigationAllowed = true; showPage("terminal");', context);
  assert.deepEqual(calls, ["tools", "terminal"]);
});

test("revoking terminal permission hides the entry and leaves the terminal", () => {
  const attributes = {};
  const terminal = { hidden: false, setAttribute: (key, value) => { attributes[key] = value; } };
  const calls = [];
  const context = vm.createContext({
    terminalNavigationAllowed: true, terminalNavigationPermissionKnown: false, pendingTerminalStartPage: false,
    CURRENT_PAGE: "terminal", btnTerminal: terminal,
    showPage: page => calls.push(page),
  });
  vm.runInContext(functionSource(source, "applyTerminalNavigationPermission"), context);
  vm.runInContext("applyTerminalNavigationPermission(false)", context);
  assert.equal(terminal.hidden, true);
  assert.equal(attributes["aria-hidden"], "true");
  assert.deepEqual(calls, ["tools"]);
});

test("the first paint falls back from saved Drive and Terminal pages to Settings", () => {
  const inline = html.match(/<script>\s*\(function \(\) \{([\s\S]*?)\}\)\(\);\s*<\/script>/)?.[0]
    .replace(/^<script>|<\/script>$/g, "");
  assert.ok(inline);
  for (const setting of ["carrot", "terminal", "last", "setting", "logs"]) {
    const document = { documentElement: { dataset: {} } };
    vm.runInNewContext(inline, {
      window: { __CARROT_BOOTSTRAP__: { webSettings: { start_page: setting } } },
      localStorage: { getItem: () => "carrot" }, document, URLSearchParams,
      location: { search: setting === "logs" ? "?theme=light" : "" },
    });
    assert.equal(document.documentElement.dataset.carrotStartPage, setting === "logs" ? "logs" : "setting");
    assert.equal(document.documentElement.dataset.theme, setting === "logs" ? "light" : undefined);
  }
});

test("the shell has task navigation and a locale-ready brand lockup", () => {
  assert.match(html, /id="btnHome"[^>]*\bhidden\b/);
  assert.doesNotMatch(html, /id="btnStartVision"/);
  assert.match(html, /id="btnTerminal"[^>]*\bhidden\b/);
  assert.match(html, /id="oniqpilotLockup"[^>]*lockup-ko-dark\.svg/);
  assert.match(html, /id="btnLogs"[\s\S]*?<span>기록<\/span>/);
  const constants = readFileSync(new URL("js/shared/constants.js", root), "utf8");
  assert.match(constants, /SWIPE_PAGES = \["setting", "tools", "logs", "terminal"\]/);
});

test("persisted Drive start values migrate to Settings", () => {
  const context = vm.createContext({
    WEB_PRIMARY_PAGES: new Set(["setting", "tools", "logs", "terminal"]),
    getWebStartPageSetting: () => "carrot", localStorage: { getItem: () => "carrot" },
    WEB_LAST_PAGE_KEY: "last",
  });
  vm.runInContext(functionSource(startState, "getWebStartPage"), context);
  assert.equal(vm.runInContext("getWebStartPage()", context), "setting");
});

test("the console does not poll the retired Drive Vision test", () => {
  const realtime = readFileSync(new URL("js/realtime/app_realtime.js", root), "utf8");
  assert.doesNotMatch(realtime, /\/api\/vision_test\/status/);
});


test("recorded replay start enters its replay surface before preparing the source", async () => {
  const replay = readFileSync(new URL("js/realtime/vision_replay.js", root), "utf8");
  const start = replay.indexOf("  async function start(options = {}) {");
  const end = replay.indexOf("\n  function handleVideoReady()", start);
  assert.ok(start >= 0 && end > start);
  const { context, calls } = navigationContext();
  const navigationReached = new Error("replay navigation reached");
  Object.assign(context, {
    CURRENT_PAGE: "logs", state: { active: false, requestToken: 0, token: 0 },
    stageEl: {}, videoEl: {}, controlsEl: {}, transport: {}, AbortController,
    normalizeSegments: (_segments, segment) => [segment],
    setReplayUiVisible: () => true, syncTransport: () => {},
    text: (_key, fallback) => fallback,
  });
  context.window.CarrotVisionReplay = { isActive: () => context.state.active };
  const showPage = context.showPage;
  context.showPage = (...args) => { showPage(...args); throw navigationReached; };
  vm.runInContext(replay.slice(start, end), context);
  await assert.rejects(context.start({ segment: "route--0" }), error => error === navigationReached);
  assert.deepEqual(calls, ["carrot"]);
});

test("browser history restores the replay surface only while replay is active", async () => {
  const { context, calls } = navigationContext();
  const app = readFileSync(new URL("js/app.js", root), "utf8");
  let onPopState;
  let replayActive = true;
  context.settingSearchPanel = null;
  context.CURRENT_GROUP = null;
  context.CURRENT_MAKER = null;
  context.requestAnimationFrame = () => {};
  context.window.addEventListener = (_event, callback) => { onPopState = callback; };
  context.window.bootstrapWebStartPage = () => {};
  context.window.CarrotVisionReplay = { isActive: () => replayActive };
  vm.runInContext(app, context);
  await onPopState({ state: { page: "carrot" } });
  replayActive = false;
  await onPopState({ state: { page: "carrot" } });
  assert.deepEqual(calls, ["carrot", "setting"]);
});

function terminalBootstrapContext() {
  const { context, calls } = navigationContext();
  let finishPermission;
  const historyStates = [];
  context.bulkGet = () => new Promise(resolve => { finishPermission = resolve; });
  Object.assign(context, {
    btnTerminal: { hidden: true, setAttribute: () => {} },
    history: { replaceState: state => historyStates.push(state), pushState: state => historyStates.push(state) },
    runPageEnter: () => {}, setDisplayedPage: () => {},
    CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options.detail; } },
    shouldUseSettingSplitLayout: () => false,
    CURRENT_GROUP: null,
  });
  context.window.getWebStartPage = () => "terminal";
  context.window.scrollTo = () => {};
  context.window.dispatchEvent = () => {};
  vm.runInContext(functionSource(source, "commitPageChange"), context);
  const commitPageChange = context.commitPageChange;
  context.commitPageChange = (...args) => { calls.push(args[0]); commitPageChange(...args); };
  for (const name of ["requestedWebStartPage", "applyTerminalNavigationPermission",
    "refreshTerminalNavigationPermission", "getPageHistoryState", "markWebStartPageBootstrapped",
    "openFirstVisitIntro", "bootstrapWebStartPage"]) {
    vm.runInContext(functionSource(source, name), context);
  }
  return { context, calls, historyStates, grant: () => finishPermission({ IonpilotWebTerminalAllowed: true }) };
}

test("a saved Terminal start opens when its asynchronous device permission resolves", async () => {
  const { context, calls, historyStates, grant } = terminalBootstrapContext();
  const permission = context.refreshTerminalNavigationPermission();
  assert.equal(context.bootstrapWebStartPage(), "tools");
  grant();
  await permission;
  assert.deepEqual(calls, ["tools", "terminal"]);
  assert.equal(context.window.__CARROT_WEB_INITIAL_PAGE, "terminal");
  assert.equal(context.btnTerminal.hidden, false);
  assert.equal(historyStates.at(-1).page, "terminal");
});

test("late Terminal start permission preserves a user's subsequent navigation", async () => {
  const { context, calls, grant } = terminalBootstrapContext();
  const permission = context.refreshTerminalNavigationPermission();
  context.bootstrapWebStartPage();
  context.showPage("logs", true);
  grant();
  await permission;
  assert.deepEqual(calls, ["tools", "logs"]);
  assert.equal(context.CURRENT_PAGE, "logs");
});


test("an initial permission fetch failure retains saved Terminal for the next successful check", async () => {
  const { context, calls, grant } = terminalBootstrapContext();
  const successfulBulkGet = context.bulkGet;
  context.bulkGet = async () => { throw new Error("temporarily offline"); };
  context.bootstrapWebStartPage();
  await context.refreshTerminalNavigationPermission();
  assert.deepEqual(calls, ["tools"]);
  context.bulkGet = successfulBulkGet;
  const permission = context.refreshTerminalNavigationPermission();
  grant();
  await permission;
  assert.deepEqual(calls, ["tools", "terminal"]);
});
