import assert from "node:assert/strict";
import test from "node:test";
import { applyPayload, canApply, confirmationText, resultSummary } from "../src/entries/link_check.js";

const camera = { code: "camera_scc_mismatch", severity: "warning", param: "HyundaiCameraSCC",
  current: 0, recommended: 1, action: "apply" };
const result = {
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
