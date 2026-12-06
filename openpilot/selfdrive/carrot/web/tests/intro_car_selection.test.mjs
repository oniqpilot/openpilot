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

function pickerFixture({ blocked = false, makers = { Hyundai: ["Hyundai Ioniq 9"] } } = {}) {
  const calls = [];
  const animations = [];
  const timers = [];

  class Element {
    constructor(tag) {
      this.tag = tag;
      this.children = [];
      this.listeners = new Map();
      this.dataset = {};
      this.classes = new Set();
      this.classList = {
        add: name => this.classes.add(name),
        remove: name => this.classes.delete(name),
      };
    }

    set className(value) { this.classes = new Set(value.split(/\s+/)); }

    set innerHTML(html) {
      this.children = [];
      for (const [, tag, attributes] of html.matchAll(/<([a-z\d]+)([^<>]*)>/g)) {
        const element = new Element(tag);
        const classes = attributes.match(/\bclass="([^"]+)"/)?.[1];
        if (classes) element.className = classes;
        for (const [, property, value] of attributes.matchAll(/\bdata-([\w-]+)(?:="([^"]*)")?/g)) {
          const key = property.replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
          element.dataset[key] = value ?? "";
        }
        this.appendChild(element);
      }
    }

    appendChild(element) { element.parent = this; this.children.push(element); }

    remove() { this.parent.children = this.parent.children.filter(child => child !== this); }

    querySelectorAll(selector) {
      const dataKey = selector.match(/^\[data-([\w-]+)\]$/)?.[1]
        .replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
      const predicate = dataKey ? element => dataKey in element.dataset
        : selector.startsWith(".") ? element => element.classes.has(selector.slice(1))
          : element => element.tag === selector;
      return this.children.flatMap(child => [
        ...(predicate(child) ? [child] : []), ...child.querySelectorAll(selector),
      ]);
    }

    querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }

    addEventListener(name, callback) { this.listeners.set(name, callback); }

    click() { return this.listeners.get("click")({ currentTarget: this }); }

    setAttribute() {}

    animate() { return { finished: new Promise(resolve => animations.push(resolve)) }; }
  }

  const deck = new Element("div");
  deck.hidden = true;
  const curtain = new Element("div");
  const context = {
    document: {
      getElementById: id => id === "introDeck" ? deck : curtain,
      createElement: tag => new Element(tag),
      addEventListener() {},
      documentElement: {},
      body: { dataset: {} },
    },
    navigator: { language: "ko" },
    CARS: { makers },
    ensureCarsLoaded: async () => {},
    escapeHtml: value => value,
    stripMaker: (full, maker) => full.slice(maker.length + 1),
    setParam: async (name, value) => {
      calls.push([name, value]);
      if (blocked) throw Object.assign(new Error("주차 후 시동을 꺼 주세요."), { status: 409 });
    },
    applyCurrentCarLabel: label => calls.push(["label", label]),
    setTimeout: callback => timers.push(callback),
  };
  context.window = context;
  for (const file of ["i18n", "registry", "api", "steps/car", "shell"]) {
    runInNewContext(readSource(`src/features/intro/${file}.js`), context);
  }
  for (const id of ["welcome", "hda", "control"]) {
    context.CarrotIntro.register({ id, render() {} });
  }

  async function settle() {
    await new Promise(resolve => setImmediate(resolve));
    while (timers.length || animations.length) {
      if (timers.length) timers.shift()();
      else animations.shift()();
      await new Promise(resolve => setImmediate(resolve));
    }
  }

  return {
    deck, context, calls, settle,
    screen: () => deck.children[0]?.dataset.introStep,
    click: selector => deck.querySelector(selector).click(),
  };
}

test("a second setup click during the prompt exit cannot change the car-only flow", async () => {
  const picker = pickerFixture();
  picker.context.CarrotIntroShell.open({ carOnly: true, prompt: true, offerSetup: true });
  picker.click("[data-select-car]");
  picker.click("[data-full-setup]");
  await picker.settle();
  assert.equal(picker.screen(), "car");
  assert.ok(picker.deck.querySelector(".intro-close"));
  await picker.click("[data-car]");
  await picker.settle();
  assert.equal(picker.screen(), "control");
});

test("saving from the actual picker opens connection selection and leaves full setup reachable from Tools", async () => {
  const picker = pickerFixture();
  picker.context.CarrotIntroShell.open({ carOnly: true });
  await picker.settle();
  await picker.click("[data-car]");
  await picker.settle();
  assert.equal(picker.screen(), "control");
  assert.deepEqual(picker.calls, [["CarSelected3", "Hyundai Ioniq 9"], ["label", "Ioniq 9"]]);

  picker.context.CarrotIntroShell.finish();
  await picker.settle();
  picker.context.window.__CARROT_BOOTSTRAP__ = { intro: { shouldSelectCar: false, shouldShow: false } };
  const tools = readSource("src/features/tools/runtime.js");
  const binding = tools.match(/bindOnce\("btnToolsRestartSetup", [^\n]+/)[0];
  const bindOnce = (id, click) => {
    assert.match(readSource("index.html"), new RegExp(`id="${id}"[^>]*>처음 설정 다시 시작<`));
    click();
  };
  runInNewContext(binding, { window: picker.context.window, bindOnce });
  assert.equal(picker.screen(), "welcome");
});

test("a rejected model click stays on the model list and allows retry", async () => {
  const picker = pickerFixture({ blocked: true });
  picker.context.CarrotIntroShell.open({ carOnly: true });
  await picker.settle();
  await picker.click("[data-car]");
  await picker.settle();
  assert.equal(picker.screen(), "car");
  assert.equal(picker.deck.querySelector(".intro-error")?.textContent, "주차 후 시동을 꺼 주세요.");
  assert.equal(picker.deck.querySelector("[data-car]")?.disabled, false);
  assert.deepEqual(picker.calls, [["CarSelected3", "Hyundai Ioniq 9"]]);
});

test("single-brand picker opens models directly without a brand back step", async () => {
  const picker = pickerFixture();
  picker.context.CarrotIntroShell.open({ carOnly: true });
  await picker.settle();
  assert.equal(picker.deck.querySelector("[data-maker]"), null);
  assert.equal(picker.deck.querySelector("[data-up]"), null);
  assert.equal(picker.deck.querySelectorAll("[data-car]").length, 1);
});

test("multiple brands retain brand and model navigation", async () => {
  const picker = pickerFixture({ makers: {
    Hyundai: ["Hyundai Ioniq 9"], Kia: ["Kia Future Car"],
  } });
  picker.context.CarrotIntroShell.open({ carOnly: true });
  await picker.settle();
  assert.equal(picker.deck.querySelectorAll("[data-maker]").length, 2);
  assert.equal(picker.deck.querySelector("[data-car]"), null);
  picker.click("[data-maker]");
  assert.equal(picker.deck.querySelectorAll("[data-car]").length, 1);
  picker.click("[data-up]");
  assert.equal(picker.deck.querySelectorAll("[data-maker]").length, 2);
});

test("a fake second model in the same brand still skips the brand step", async () => {
  const picker = pickerFixture({ makers: {
    Hyundai: ["Hyundai Ioniq 9", "Hyundai Future Car"],
  } });
  picker.context.CarrotIntroShell.open({ carOnly: true });
  await picker.settle();
  assert.equal(picker.deck.querySelector("[data-maker]"), null);
  assert.equal(picker.deck.querySelectorAll("[data-car]").length, 2);
});

test("modal picker skips a single brand and keeps multiple-brand navigation", () => {
  const carPage = readSource("js/pages/car.js");
  const renderer = carPage.slice(
    carPage.indexOf("function syncCarPickerChrome()"),
    carPage.indexOf("async function ensureCarsLoaded()"),
  );
  for (const makers of [
    { Hyundai: ["Hyundai Ioniq 9"] },
    { Hyundai: ["Hyundai Ioniq 9"], Kia: ["Kia Future Car"] },
  ]) {
    const list = {
      children: [],
      set innerHTML(value) { this.children = []; },
      appendChild(child) { this.children.push(child); },
    };
    const context = {
      CARS: { makers },
      carPickerMode: "makers", carPickerMaker: null,
      appCarPickerTitle: {}, appCarPickerMeta: {}, appCarPickerClose: {},
      curCarLabelCar: { textContent: "-" },
      appCarPickerList: list,
      document: { createElement: () => ({}) },
      getUIText: (_key, fallback) => fallback,
      stripMaker: (full, maker) => full.slice(maker.length + 1),
      onSelectCar() {},
    };
    runInNewContext(renderer, context);
    context.renderCarPickerMakers();
    if (Object.keys(makers).length === 1) {
      assert.equal(context.carPickerMode, "models");
      assert.match(list.children[0].innerHTML, /Ioniq 9/);
      assert.equal(context.appCarPickerClose.textContent, "Cancel");
    } else {
      assert.equal(context.carPickerMode, "makers");
      assert.equal(list.children.length, 2);
      list.children[0].onclick();
      assert.equal(context.carPickerMode, "models");
      assert.equal(context.appCarPickerClose.textContent, "Back");
    }
  }
});
