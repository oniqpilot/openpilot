import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const read = path => readFileSync(new URL(path, import.meta.url), "utf8");
const api = read("../js/shared/api.js");
const i18n = read("../js/shared/i18n.js");
const deviceActions = read("../js/pages/setting_device_actions.js");
const toolsRuntime = read("../src/features/tools/runtime.js");
const settingsState = read("../src/features/tools/web_settings/state.js")
  .replace(/^import \{[\s\S]*?^\} from .*;\n/m, "")
  .replace(/^export \{[\s\S]*?^\};\n/m, "");
const binding = toolsRuntime.match(/^  bindOnce\("btnDeviceLang", async \(\) => \{[\s\S]*?^  \}\);/m)?.[0];
assert.ok(binding, "the Tools page should bind its Device Language button");

function makePage(withSettingsStore, result) {
  const browserWindow = new EventTarget();
  const requests = [];
  const feedback = [];
  const order = [];
  const storage = new Map();
  const bootstrap = {
    webSettings: { web_language: "ko" },
    deviceLanguage: "main_ko",
    webSettingsSpec: [{ key: "web_language", type: "str", default: "" }],
  };
  browserWindow.__CARROT_BOOTSTRAP__ = bootstrap;
  browserWindow.CarrotTranslations = { strings: { ko: {}, en: {} } };
  let cachedLanguage = bootstrap.deviceLanguage;
  browserWindow.addEventListener("carrot:paramchange", event => {
    assert.equal(event.detail.name, "LanguageSetting");
    cachedLanguage = event.detail.value;
    order.push("paramchange");
  });
  browserWindow.addEventListener("carrot:languagechange", () => {
    order.push("languagechange");
    assert.equal(cachedLanguage, "main_en", "Device Info must read the newly committed language when it re-renders");
  });
  let toolsClick;
  const context = {
    window: browserWindow, CustomEvent, document: { documentElement: {} }, navigator: { language: "ko" },
    btnLang: null, btnSettingLang: null, langLabel: null, LANG_EMOJI: {},
    SETTINGS: null, LANG_STORAGE_KEY: "test-language",
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
    },
    fetch: async (url, options) => {
      requests.push([url, options.method, JSON.parse(options.body)]);
      const payload = result === "accept" ? { ok: true, settings: { web_language: "en" } } :
        { ok: false, error: "save rejected" };
      return new Response(JSON.stringify(payload), { status: result === "http-error" ? 503 : 200 });
    },
    bindOnce: (id, handler) => {
      assert.equal(id, "btnDeviceLang");
      toolsClick = handler;
    },
    openAppDialog: async ({ choices }) => {
      assert.deepEqual(Array.from(choices, choice => choice.value).sort(), ["main_en", "main_ko"]);
      return "main_en";
    },
    appConfirm: async () => { feedback.push("confirm-reboot"); return true; },
    runTool: async action => feedback.push(action),
    showError: (_, error) => feedback.push(["error", error.message]),
    showAppToast: (_, { tone }) => feedback.push(["toast", tone]),
  };
  runInNewContext(api, context);
  runInNewContext(i18n, context);
  if (withSettingsStore) runInNewContext(settingsState, context);
  runInNewContext("renderUIText = () => {};", context);
  runInNewContext(deviceActions, context);
  runInNewContext(binding, context);
  let deviceChange;
  const select = {
    value: "main_ko",
    addEventListener: (name, handler) => {
      assert.equal(name, "change");
      deviceChange = handler;
    },
  };
  runInNewContext("bindDeviceLanguage", context)({ querySelector: () => select });
  return {
    requests, feedback, order, storage, bootstrap, select,
    get cachedLanguage() { return cachedLanguage; },
    get locale() { return runInNewContext("LANG", context); },
    clickTools: () => toolsClick(),
    changeDevice: () => {
      select.value = "main_en";
      return deviceChange({ target: select });
    },
  };
}

for (const control of ["tools", "device-info"]) {
  for (const result of ["accept", "http-error", "api-error"]) {
    test(`${control} Device Language handles ${result} from the settings POST`, async () => {
      const page = makePage(control === "tools", result);
      await (control === "tools" ? page.clickTools() : page.changeDevice());
      assert.deepEqual(page.requests, [["/api/web_settings", "POST", { web_language: "en" }]]);
      if (result === "accept") {
        assert.equal(page.locale, "en");
        assert.equal(page.cachedLanguage, "main_en");
        assert.equal(page.bootstrap.deviceLanguage, "main_en");
        assert.equal(page.storage.get("test-language"), "en");
        assert.deepEqual(page.order, ["paramchange", "languagechange"]);
        assert.deepEqual(page.feedback, control === "tools" ? ["confirm-reboot", "reboot"] : [["toast", "info"]]);
      } else {
        assert.equal(page.locale, "ko");
        assert.equal(page.cachedLanguage, "main_ko");
        assert.equal(page.bootstrap.deviceLanguage, "main_ko");
        assert.equal(page.select.value, "main_ko");
        assert.equal(page.storage.size, 0);
        assert.deepEqual(page.order, []);
        assert.deepEqual(page.feedback, control === "tools" ? [["error", "save rejected"]] : [["toast", "error"]]);
      }
    });
  }
}
