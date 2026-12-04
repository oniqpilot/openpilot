import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const root = new URL("../", import.meta.url);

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
    for (const [key, value] of Object.entries(copy)) {
      if (typeof value === "string") {
        assert.doesNotMatch(value, /당근|Carrot|胡萝卜/, `${language}.${key}`);
      }
    }
  });
}
