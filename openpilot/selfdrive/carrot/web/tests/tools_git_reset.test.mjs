import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../src/features/tools/runtime.js", import.meta.url), "utf8");

function functionSource(name) {
  const start = source.search(new RegExp(`^(?:async )?function ${name}\\(`, "m"));
  assert.notEqual(start, -1, `missing production function ${name}`);
  return source.slice(start, source.indexOf("\n}", start) + 2);
}

function resetButton({ branches, confirmReset = true }) {
  const button = { dataset: {} };
  const requests = [];
  const confirmations = [];
  const notices = [];
  const errors = [];
  const jobs = new Map();
  const context = vm.createContext({
    document: {
      body: { dataset: {} },
      getElementById: id => id === "btnGitResetRepo" ? button : null,
      querySelectorAll: () => [],
      querySelector: () => null,
      addEventListener() {},
    },
    window: { setTimeout() {} },
    activeToolRunToken: 0,
    toolsRunQueueTail: Promise.resolve(),
    toolsRunQueueLength: 0,
    LANG: "en",
    UI_STRINGS: { en: { confirm_reboot: "Reboot now?", reboot: "Reboot" } },
    getUIText: (_key, fallback, vars = {}) => fallback.replace(/\{(\w+)\}/g, (_match, key) => vars[key] ?? ""),
    getActionLabel: action => ({ running: action, done: action, failed: action }),
    getToolCommandPreview: action => action,
    postJson: async (url, body) => {
      requests.push({ url, body: JSON.parse(JSON.stringify(body)) });
      const jobId = String(jobs.size + 1);
      jobs.set(jobId, body.action === "git_reset_repo_fetch" ? { ok: true, branches } : { ok: true });
      return { job_id: jobId };
    },
    getJson: async url => {
      const jobId = new URL(url, "http://device.test").searchParams.get("id");
      assert.ok(jobs.has(jobId));
      return { done: true, result: jobs.get(jobId) };
    },
    appConfirm: async (message, options) => {
      confirmations.push({ message, options });
      if (confirmations.length === 1) {
        assert.equal(requests.length, 0, "reset confirmation precedes every tool request");
        return confirmReset;
      }
      return false;
    },
    toolsLogNotice: message => notices.push(message),
    showError: (action, error) => errors.push({ action, error }),
    toolsMetaSet() {},
    toolsProgressSet() {},
    renderToolsShortcuts() {},
    renderToolsOut() {},
    refreshToolsMetaInfo: async () => {},
    refreshGitPullStatus: async () => {},
    refreshToolsNotificationJobs: async () => {},
    bindToolsLogHistoryDismiss() {},
    setToolsLogExpanded() {},
    openAssistantDialog() {},
    upsertToolNotificationJob() {},
    pulseToolsLogPanel() {},
    friendlyError: result => result.error,
  });
  for (const name of ["runTool", "runToolNow", "initToolsPage"]) {
    vm.runInContext(functionSource(name), context);
  }
  context.initToolsPage();
  assert.equal(button.dataset.bound, "1");
  assert.equal(typeof button.onclick, "function");
  return { button, requests, confirmations, notices, errors };
}

test("repository reset sends the exact release checkout after an accepted confirmation and successful fetch", async () => {
  const app = resetButton({ branches: ["carrot-wip", "release", "test"] });
  await app.button.onclick();

  assert.deepEqual(app.requests, [
    { url: "/api/tools/start", body: { action: "git_reset_repo_fetch" } },
    { url: "/api/tools/start", body: { action: "git_reset_repo_checkout", branch: "release" } },
  ]);
  assert.match(app.confirmations[0].message, /oniqpilot\/openpilot, branch release/);
  assert.equal(app.confirmations[0].options.danger, true);
  assert.equal(app.confirmations.length, 2, "offer reboot after the successful checkout");
  assert.deepEqual(app.errors, []);
});

test("repository reset stops after fetch when the returned branches omit release", async () => {
  const app = resetButton({ branches: ["carrot-wip", "test"] });
  await app.button.onclick();

  assert.deepEqual(app.requests, [
    { url: "/api/tools/start", body: { action: "git_reset_repo_fetch" } },
  ]);
  assert.equal(app.confirmations.length, 1);
  assert.deepEqual(app.notices, ["Release branch not found"]);
  assert.deepEqual(app.errors, []);
});

test("declining repository reset sends no tool requests", async () => {
  const app = resetButton({ branches: ["release"], confirmReset: false });
  await app.button.onclick();

  assert.deepEqual(app.requests, []);
  assert.equal(app.confirmations.length, 1);
  assert.deepEqual(app.errors, []);
});
