import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const root = new URL("../", import.meta.url);
const pluginInstructions = new Set([
  "assistant_approval_refresh", "assistant_approval_help", "assistant_setup_reconnect",
  "assistant_tools_enabled", "assistant_account_help",
]);

for (const language of ["ko", "en", "zh"]) {
  test(`${language} console copy uses the ONIQPILOT name and keeps translation keys`, () => {
    const context = vm.createContext({ window: {} });
    for (const name of ["registry", language]) {
      vm.runInContext(readFileSync(new URL(`js/translations/${name}.js`, root), "utf8"), context);
    }
    const copy = context.window.CarrotTranslations.strings[language];
    assert.equal(copy.carrot, language === "ko" ? "오닉파일럿" : "ONIQPILOT");
    assert.ok(copy.setting_tab_carrot);
    assert.ok(copy.carrot_vision_enabled_check_failed);
    for (const key of pluginInstructions) {
      assert.match(copy[key], /\bCarrotAssist\b/, `${language}.${key} names the registered plugin`);
      assert.doesNotMatch(copy[key], /ONIQPILOT Companion/, `${language}.${key} keeps the installed plugin name`);
    }
    for (const [key, value] of Object.entries(copy)) {
      if (typeof value === "string") {
        const brandedText = pluginInstructions.has(key) ? value.replaceAll("CarrotAssist", "") : value;
        assert.doesNotMatch(brandedText, /당근|Carrot|胡萝卜/, `${language}.${key}`);
      }
    }
  });
}
