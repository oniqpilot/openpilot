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

function pickerFixture({ blocked = false, blockedCar = false, offerLinkCheck = false, makers = { Hyundai: ["Hyundai Ioniq 9"] } } = {}) {
  const calls = [];
  const events = [];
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
        element.disabled = /\bdisabled\b/.test(attributes);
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
    CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options.detail; } },
    dispatchEvent: event => events.push({ ...event.detail }),
    CARS: { makers, connectionPresets: { radar_long: true, camera_long: false }, ioniq9AdasDefaults: { CanfdHDA2: 1 } },
    ensureCarsLoaded: async () => {},
    escapeHtml: value => value,
    stripMaker: (full, maker) => full.slice(maker.length + 1),
    setParam: async (name, value) => {
      calls.push([name, value]);
      if (blocked) throw Object.assign(new Error("지원하는 연결 방식을 선택하세요."), { status: 400 });
    },
    fetch: async (url, options) => {
      const body = JSON.parse(options.body);
      calls.push([url, body]);
      const rejected = url === "/api/param_set" ? blockedCar : blocked;
      return { ok: !rejected, status: rejected ? 400 : 200,
        json: async () => rejected ? { error: "지원하는 연결 방식을 선택하세요." } : {
          ok: true, offerLinkCheck,
          applied: url === "/api/param_set" && body.value === "Hyundai Ioniq 9"
            ? { CanfdHDA2: 1, SpeedFromPCM: 0 } : {},
        } };
    },
    applyCurrentCarLabel: label => calls.push(["label", label]),
    setTimeout: callback => timers.push(callback),
  };
  context.window = context;
  for (const file of ["i18n", "registry", "api", "steps/car", "steps/control", "steps/hda", "steps/legal", "steps/outro", "steps/link_check", "shell"]) {
    runInNewContext(readSource(`src/features/intro/${file}.js`), context);
  }
  for (const id of ["welcome"]) {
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
    deck, context, calls, events, settle,
    screen: () => deck.children[0]?.dataset.introStep,
    click: selector => deck.querySelector(selector).click(),
  };
}

const vehicleSelectionEvents = [
  { name: "CarSelected3", value: "Hyundai Ioniq 9", source: "web_ui" },
  { name: "CanfdHDA2", value: 1, source: "web_ui" },
  { name: "SpeedFromPCM", value: 0, source: "web_ui" },
];

const selectionCalls = (source = "web_ui", car = "Hyundai Ioniq 9") => [
  ["/api/param_set", { name: "CarSelected3", value: car, source }],
  ["label", car.slice("Hyundai ".length)],
];

test("a failed car save stays on the model picker", async () => {
  const picker = pickerFixture({ blockedCar: true });
  picker.context.CarrotIntroShell.open({ carOnly: true });
  await picker.settle();
  await picker.click("[data-car]");
  await picker.settle();
  assert.equal(picker.screen(), "car");
  assert.equal(picker.deck.querySelector("[data-car]").disabled, false);
  assert.match(picker.deck.querySelector(".intro-error").textContent, /차량을 저장하지 못했습니다/);
});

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
  assert.deepEqual(picker.calls, selectionCalls());
  assert.deepEqual(picker.events, vehicleSelectionEvents);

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

test("a rejected final apply stays on connection selection and allows retry", async () => {
  const picker = pickerFixture({ blocked: true });
  picker.context.CarrotIntroShell.open({ carOnly: true });
  await picker.settle();
  await picker.click("[data-car]");
  await picker.settle();
  assert.deepEqual(picker.calls, selectionCalls());
  await picker.click("[data-preset]");
  assert.equal(picker.screen(), "control");
  assert.equal(picker.deck.querySelector(".intro-error")?.textContent, "지원하는 연결 방식을 선택하세요.");
  assert.equal(picker.deck.querySelector("[data-preset]")?.disabled, false);
  assert.deepEqual(picker.calls, [...selectionCalls(), ["/api/intro/apply_preset", { preset: "radar_long", car: "Hyundai Ioniq 9" }]]);
});

test("closing before connection retains the saved vehicle without applying a connection preset", async () => {
  const picker = pickerFixture();
  picker.context.CarrotIntroShell.open({ carOnly: true });
  await picker.settle();
  await picker.click("[data-car]");
  await picker.settle();
  picker.context.CarrotIntroShell.finish();
  await picker.settle();
  assert.deepEqual(picker.calls, selectionCalls());
});

for (const offerLinkCheck of [false, true]) {
  test(`standalone apply preserves the reboot prompt with link check offer: ${offerLinkCheck}`, async () => {
    const picker = pickerFixture({ offerLinkCheck });
    const confirmations = [];
    const rebootRequests = [];
    const { applyCurrentCarLabel, fetch, stripMaker } = picker.context;
    Object.assign(picker.context, {
      LANG: "ko",
      UI_STRINGS: { ko: { confirm_reboot: "기기를 재부팅할까요?" } },
      addEventListener() {},
      appCarPickerBackdrop: null,
      appCarPickerClose: null,
      appConfirm: async message => { confirmations.push(message); return true; },
      appAlert: async message => assert.fail(message),
      showAppToast() {},
    });
    runInNewContext(readSource("js/pages/car.js"), picker.context);
    Object.assign(picker.context, {
      applyCurrentCarLabel,
      stripMaker,
      fetch: async (url, options) => {
        if (url === "/api/intro/apply_preset" || url === "/api/param_set") return fetch(url, options);
        rebootRequests.push([url, options.method]);
        return { ok: true, json: async () => ({ ok: true }) };
      },
    });
    picker.context.CarrotIntroShell.open({ carOnly: true });
    await picker.settle();
    await picker.click("[data-car]");
    await picker.settle();
    await picker.click("[data-preset]");
    await picker.settle();
    assert.equal(picker.screen(), "carSaved");
    assert.deepEqual(picker.events, vehicleSelectionEvents);
    assert.deepEqual(picker.calls, [
      ...selectionCalls(),
      ["/api/intro/apply_preset", { preset: "radar_long", car: "Hyundai Ioniq 9" }],
      ["label", "Ioniq 9"],
    ]);
    assert.equal(picker.deck.querySelector("[data-car-done]").tag, "button");
    assert.equal(picker.deck.querySelector("a"), null, "the saved screen cannot navigate around the reboot prompt");
    await picker.click("[data-car-done]");
    assert.deepEqual(confirmations, [], "wait for the curtain before displaying the reboot dialog");
    await picker.settle();
    assert.deepEqual(confirmations, ["기기를 재부팅할까요?"]);
    assert.deepEqual(rebootRequests, [["/api/reboot", "POST"]]);
});
}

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

test("real car-page navigation renders a single model and stages it before applying", async () => {
  const carPage = readSource("js/pages/car.js");
  const nav = readSource("js/shared/ui/navigation.js");
  const screenStart = nav.indexOf("function showCarScreen(");
  const screenEnd = nav.indexOf("\n}\n", screenStart) + 3;
  const pane = () => {
    const classes = new Set();
    return { style: {}, classList: {
      add: value => classes.add(value),
      remove: value => classes.delete(value),
      contains: value => classes.has(value),
    } };
  };
  const writes = [];
  const transitions = [];
  const modelList = { children: [], appendChild(child) { this.children.push(child); } };
  const context = {
    CARS: { makers: { Hyundai: ["Hyundai Ioniq 9"] } },
    CURRENT_MAKER: null, LANG: "ko",
    UI_STRINGS: { ko: {} },
    carScreenMakers: pane(), carScreenModels: pane(),
    carScreenTransitionToken: 0, carScreenHideTimer: null,
    clearPendingScreenHide() {}, requestAnimationFrame: callback => callback(),
    history: { pushState() {} },
    modelList, modelTitle: {}, modelMeta: {},
    document: { createElement: () => ({}) },
    CarrotIntroApi: { selectCar: async car => writes.push(car) },
    appConfirm: async () => true,
    closeCarPicker() {},
    CarrotIntro: { ctx: {} },
    CarrotIntroShell: {
      open: () => true,
      goTo: id => transitions.push(id),
    },
    stripMaker: full => full.slice("Hyundai ".length),
  };
  context.window = context;
  context.setTimeout = () => 1;
  runInNewContext(
    carPage.slice(carPage.indexOf("function renderModels(")) +
    nav.slice(screenStart, screenEnd), context,
  );
  context.showCarScreen("makers");
  assert.equal(context.CURRENT_MAKER, "Hyundai");
  assert.equal(context.carScreenModels.classList.contains("hidden"), false);
  assert.equal(context.carScreenMakers.classList.contains("hidden"), true);
  assert.equal(modelList.children.length, 1);
  assert.equal(modelList.children[0].textContent, "아이오닉 9");
  await modelList.children[0].onclick();
  assert.deepEqual(writes, ["Hyundai Ioniq 9"]);
  assert.equal(context.CarrotIntro.ctx.car, "Hyundai Ioniq 9");
  assert.deepEqual(transitions, ["control"]);
});

test("full intro saves the vehicle before applying HDA and the connection on completion", async () => {
  const picker = pickerFixture({ makers: { Hyundai: ["Hyundai Future Car"] } });
  picker.context.CarrotIntroShell.open({ carOnly: true });
  await picker.settle();
  picker.context.CarrotIntro.ctx.carOnly = false;
  await picker.click("[data-car]");
  await picker.settle();
  await picker.click("[data-preset]");
  await picker.settle();
  assert.equal(picker.screen(), "hda");
  await picker.click("[data-hda]");
  await picker.settle();
  assert.deepEqual(picker.calls, selectionCalls("intro", "Hyundai Future Car"));
  await picker.click("[data-ack]");
  await picker.settle();
  await picker.click("[data-done]");
  assert.deepEqual(picker.calls[2], ["/api/intro/apply_preset", {
    preset: "radar_long", car: "Hyundai Future Car", hda: 0,
  }]);
});

test("a reload with a saved car and unfinished setup opens the wizard", () => {
  const opened = [];
  const window = {
    __CARROT_BOOTSTRAP__: { intro: { shouldShow: true, shouldSelectCar: false, reason: "setup_in_progress" } },
    CarrotIntroShell: { open: options => opened.push(options) },
  };
  const context = { window };
  runInNewContext(gate, context);
  assert.equal(runInNewContext('openFirstVisitIntro("app")', context), true);
  assert.deepEqual(opened, [undefined]);
});
