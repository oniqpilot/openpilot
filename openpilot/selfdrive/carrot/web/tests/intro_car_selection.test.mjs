import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const readSource = path => readFileSync(new URL(`../${path}`, import.meta.url), "utf8");
const navigation = readSource("js/shared/ui/navigation.js");
const gate = navigation.slice(
  navigation.indexOf("function openFirstVisitIntro("),
  navigation.indexOf("function bootstrapWebStartPage("),
);

test("missing selection opens the car prompt ahead of the full wizard", () => {
  for (const shouldShow of [false, true]) {
    const opened = [];
    const window = {
      __CARROT_BOOTSTRAP__: { intro: { shouldSelectCar: true, shouldShow } },
      CarrotIntroShell: { open: options => opened.push({ ...options }) },
    };
    const context = { window };
    runInNewContext(gate, context);
    assert.equal(runInNewContext('openFirstVisitIntro("app")', context), true);
    assert.equal(runInNewContext('openFirstVisitIntro("intro")', context), false);
    assert.deepEqual(opened, [{ carOnly: true, prompt: true, offerSetup: shouldShow }]);
    window.__CARROT_BOOTSTRAP__.intro = { shouldSelectCar: false, shouldShow: false };
    assert.equal(runInNewContext('openFirstVisitIntro("app")', context), false);
    assert.equal(opened.length, 1);
  }
});

test("the Tools shortcut opens the standalone car step for a selected car", () => {
  const tools = readSource("src/features/tools/runtime.js");
  const binding = tools.match(/bindOnce\("btnToolsCarSelect", \(\) => \{[\s\S]*?\n  \}\);/)[0];
  const opened = [];
  const window = { CarrotIntroShell: { open: options => opened.push({ ...options }) } };
  const bindOnce = (id, click) => {
    assert.match(readSource("index.html"), new RegExp(`id="${id}"[^>]*>차량 선택<`));
    click();
  };
  runInNewContext(binding, { bindOnce, window });
  assert.deepEqual(opened, [{ carOnly: true }]);
});

test("the car write updates the displayed label only after the device accepts it", async () => {
  const calls = [];
  let blocked = true;
  const context = {
    CarrotIntro: { ctx: {} },
    setParam: async (name, value) => {
      calls.push([name, value]);
      if (blocked) throw new Error("park first");
    },
    applyCurrentCarLabel: label => calls.push(["label", label]),
  };
  runInNewContext(readSource("src/features/intro/api.js"), context);
  const { setCar } = context.CarrotIntroApi;
  await assert.rejects(setCar("Hyundai Ioniq 9", "Ioniq 9"), /park first/);
  assert.deepEqual(calls, [["CarSelected3", "Hyundai Ioniq 9"]]);
  blocked = false;
  await setCar("Hyundai Ioniq 9", "Ioniq 9");
  assert.deepEqual(calls.slice(1), [["CarSelected3", "Hyundai Ioniq 9"], ["label", "Ioniq 9"]]);
});
