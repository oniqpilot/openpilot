import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { applyPayload, canApply, confirmationText, resultSummary } from "../src/entries/link_check.js";

const camera = { code: "camera_scc_mismatch", severity: "warning", param: "HyundaiCameraSCC",
  current: 0, recommended: 1, action: "apply" };
const result = {
  resultId: "fixture-result",
  status: "mismatch",
  capture: { motion: "parked", ignition: "on" },
  context: { recognition: "recognized" },
  health: { status: "healthy", busOffDelta: [0, 0, 0] },
  findings: [camera],
};
const display = { result, state: "result", eligible: [camera.param] };

test("localized states cover waiting, capturing, ADAS mismatch, MOCK, moving and stale", () => {
  assert.equal(resultSummary({ state: "waiting" })[0], "시동을 켜 주세요.");
  assert.equal(resultSummary({ state: "running" })[0], "차량 신호 확인 중");
  assert.match(resultSummary(display)[0], /가감속 신호/);
  assert.match(resultSummary({ result: { ...result, findings: [{ code: "adas_scc_on_stock_bus", severity: "warning" }] } })[0], /ADAS 연결/);
  assert.equal(resultSummary({ ...display, stale: true })[0], "이전 점검 결과");
  assert.equal(resultSummary({ result: { ...result, context: { recognition: "mock" } } })[0], "차량 확인 중");
  assert.match(resultSummary({ result: { ...result, capture: { motion: "moving" } } })[0], /수신 상태만/);
  assert.equal(resultSummary({ state: "incomplete" })[0], "판단에 필요한 신호가 부족합니다.");
});

test("a camera-bus fault takes priority over a settings mismatch", () => {
  const fault = { code: "bus_off", severity: "critical" };
  const faulted = { ...result, health: { status: "fault", busOffDelta: [0, 0, 1] }, findings: [camera, fault] };
  assert.equal(resultSummary({ result: faulted })[0], "카메라 쪽 CAN 통신이 끊겼습니다.");
  assert.equal(canApply({ ...display, result: faulted }, camera), false);
});

test("only the server-eligible parked recommendation shows an apply button", () => {
  assert.equal(canApply(display, camera), true);
  assert.equal(canApply(display, { ...camera, action: "use_preset" }), false);
  for (const state of ["waiting", "running", "unavailable"]) assert.equal(canApply({ ...display, state }, camera), false);
  assert.equal(canApply({ ...display, eligible: [] }, camera), false);
  assert.equal(canApply({ ...display, stale: true }, camera), false);
  assert.equal(canApply({ ...display, result: { ...result, capture: { motion: "moving", ignition: "on" } } }, camera), false);
});

test("confirmation names both values and normal next-session activation", () => {
  assert.match(confirmationText(camera, result), /모드 0 → 모드 1/);
  assert.match(confirmationText(camera, result), /다음 차량 설정 초기화/);
  assert.deepEqual(applyPayload("fixture-confirmation"), { operation: "link_check_apply", token: "fixture-confirmation" });
});

const pageSource = readFileSync(new URL("../src/entries/link_check.js", import.meta.url), "utf8").replaceAll("export function ", "function ");

function pageFixture(initial) {
  class Element {
    constructor(tag = "") {
      this.tag = tag;
      this.children = [];
      this.dataset = {};
      this.events = {};
    }
    append(...items) { this.children.push(...items); }
    replaceChildren() { this.children = []; }
    get childElementCount() { return this.children.length; }
    querySelectorAll() { return this.children.filter(child => child.tag === "details" && child.open); }
    querySelector() { return this.cancelButton ??= new Element("button"); }
    setAttribute() {}
    addEventListener(event, handler) { this.events[event] = handler; }
    showModal() { this.open = true; }
    close() { this.open = false; this.events.close?.(); }
  }
  const elements = new Map();
  const at = (id) => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const calls = [];
  let poll;
  const fixture = { at, calls, current: initial, find(tag) {
    const visit = (el) => el.tag === tag ? el : el.children?.map(visit).find(Boolean);
    return visit(at("results"));
  } };
  runInNewContext(pageSource, {
    document: { getElementById: at, createElement: tag => new Element(tag), createTextNode: text => ({ text }), addEventListener() {} },
    setInterval: fn => { poll = fn; },
    fetch: async (path, options) => {
      if (options.method) calls.push([path, JSON.parse(options.body)]);
      const body = {
        "/api/link_check": fixture.current,
        "/api/link_check/request": { ok: false, state: "unavailable" },
        "/api/link_check/prepare": { token: "token-1", value: 1 },
        "/api/link_check/cancel": { ok: true },
      }[path];
      return { ok: true, json: async () => body };
    },
  });
  return Object.assign(fixture, { poll, settle: () => new Promise(resolve => setImmediate(resolve)) });
}

test("closing the actual confirmation dialog requests cancellation once with its token", async () => {
  const page = pageFixture(display);
  await page.settle();
  await page.find("button").events.click();
  const dialog = page.at("confirm-dialog");
  assert.equal(dialog.open, true);
  dialog.close();
  dialog.events.close();
  assert.deepEqual(page.calls, [
    ["/api/link_check/prepare", { resultId: result.resultId, name: camera.param, expectedOld: 0 }],
    ["/api/link_check/cancel", { token: "token-1" }],
  ]);
});

test("cached findings tolerate malformed entries and retries rebuild an interrupted render", async () => {
  const page = pageFixture({ state: "unavailable", result: { ...result, resultId: "a", findings: [null] } });
  await page.settle();
  assert.equal(page.find("details").id, "signal-details");
  const panel = page.at("results");
  const append = panel.append;
  panel.append = () => { throw new Error("interrupted render"); };
  page.current = { ...display, result: { ...result, resultId: "b" } };
  await assert.rejects(page.poll(), /interrupted render/);
  panel.append = append;
  await page.poll();
  assert.equal(page.find("details").id, "signal-details");
});

test("an HTTP 200 broker rejection leaves a readable error with the cached result", async () => {
  const page = pageFixture(display);
  await page.settle();
  await page.at("start").events.click();
  await page.settle();
  assert.match(page.at("notice").textContent, /점검을 요청할 수 없습니다/);
  assert.equal(page.find("details").id, "signal-details");
});

test("a cached findings object leaves the signal details visible", async () => {
  const page = pageFixture({ state: "unavailable", result: { ...result, findings: camera } });
  await page.settle();
  assert.equal(page.find("details").id, "signal-details");
  assert.equal(page.find("ul"), undefined);
});

test("a recommendation without a current value shows neither comparison nor apply", async () => {
  const { current, ...unpaired } = camera;
  const page = pageFixture({ ...display, result: { ...result, findings: [unpaired] } });
  await page.settle();
  const [finding] = page.find("ul").children;
  assert.equal(finding.tag, "li");
  assert.equal(finding.children.some(child => child.tag === "dl"), false);
  assert.equal(page.find("button"), undefined);
});

test("vehicle default mismatches guide reselection without an apply control", async () => {
  const mismatch = { code: "vehicle_default_mismatch", severity: "warning", param: "SpeedFromPCM",
    current: 2, recommended: null, action: "reselect_vehicle" };
  const evidence = { details: { preset: { values: { SpeedFromPCM: 0 } } } };
  const page = pageFixture({ ...display, result: { ...result, findings: [mismatch], evidence } });
  await page.settle();
  assert.match(page.at("status-detail").textContent, /차량 선택에서 아이오닉 9을 다시 선택/);
  const finding = page.find("ul").children[0];
  const comparison = finding.children.find(child => child.tag === "dl");
  assert.ok(comparison, "the finding shows the saved and default settings");
  assert.deepEqual(comparison.children.map(row => row.children.map(child => [child.tag, child.textContent])), [
    [["dt", "PCM차량속도제어 저장값"], ["dd", "2"]],
    [["dt", "기본값"], ["dd", "0"]],
  ]);
  assert.equal(page.find("button"), undefined);
});
