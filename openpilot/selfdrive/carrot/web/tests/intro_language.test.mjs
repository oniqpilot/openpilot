import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const translations = readFileSync(new URL("../src/features/intro/i18n.js", import.meta.url), "utf8");
const welcome = readFileSync(new URL("../src/features/intro/steps/welcome.js", import.meta.url), "utf8");

test("the setup wizard offers and saves only Korean and English", () => {
  const saved = [];
  const intro = {
    t: key => key,
    ctx: {},
    register: step => { intro.step = step; },
    applyLang: () => {},
  };
  const context = {
    CarrotIntro: intro,
    CarrotIntroApi: { setLanguage: async lang => saved.push(lang) },
    CarrotIntroShell: { pick: () => {} },
    document: { documentElement: { dataset: {} } },
    navigator: { language: "zh-TW", languages: ["zh-TW", "zh"] },
    setInterval: () => 0,
    clearInterval: () => {},
  };
  runInNewContext(translations, context);
  runInNewContext(welcome, context);
  intro.ctx.lang = context.detectCarrotIntroLang();
  assert.equal(intro.ctx.lang, "en");
  const cycle = { classList: { add: () => {}, remove: () => {} } };
  const click = [];
  const element = {
    querySelectorAll: selector => selector === ".intro-cyc" ? [cycle, cycle] :
      [...element.innerHTML.matchAll(/data-lang="([^"]+)"/g)].map(([, lang]) => ({
        dataset: { lang },
        addEventListener: (_, callback) => click.push(callback),
      })),
    querySelector: () => ({ addEventListener: () => {} }),
  };
  const cleanup = intro.step.render(element);
  for (const choose of click) choose();
  assert.deepEqual(saved, ["en", "ko"]);
  assert.match(element.innerHTML, /src="\/assets\/oniqpilot\/lockup-en-dark\.svg"/);
  assert.match(element.innerHTML, /data-lang="en" lang="en" aria-pressed="true"/);
  cleanup();
});

test("retry fetches manufacturers again after an empty car list", async () => {
  const carPage = readFileSync(new URL("../js/pages/car.js", import.meta.url), "utf8");
  const carStep = readFileSync(new URL("../src/features/intro/steps/car.js", import.meta.url), "utf8");
  const loader = carPage.slice(carPage.indexOf("async function ensureCarsLoaded()"), carPage.indexOf("async function runOpenCarPickerFlow()"));
  const intro = { t: key => key, ctx: {}, register: step => { intro.step = step; } };
  const paths = [];
  let retry;
  const list = {
    classList: { add() {}, remove() {} },
    querySelector: () => ({ addEventListener: (_event, click) => { retry = click; } }),
    querySelectorAll: () => [],
  };
  const element = {
    querySelector: selector => ({ "[data-list]": list, "[data-title]": {}, "[data-maker-hint]": {} })[selector] ?? null,
  };
  const context = {
    CarrotIntro: intro, CarrotIntroIcons: { car: "" }, escapeHtml: value => value,
    stripMaker: (full, maker) => full.slice(maker.length + 1),
    CARS: null, carsLoadPromise: null,
    getJson: async path => {
      paths.push(path);
      return { makers: paths.length === 1 ? {} : { Hyundai: ["Hyundai Ioniq 9"] } };
    },
  };
  runInNewContext(loader + carStep, context);
  const view = intro.step.render(element);
  await new Promise(resolve => setImmediate(resolve));
  assert.match(list.innerHTML, /data-retry/);
  await retry({ currentTarget: {} });
  assert.deepEqual(paths, ["/api/cars", "/api/cars"]);
  assert.match(list.innerHTML, /data-car="Hyundai Ioniq 9"/);
  await context.ensureCarsLoaded();
  assert.equal(paths.length, 2, "reuse the populated catalog");
  view.cleanup();
});
