import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

test("Ioniq 9 shows the applied defaults with ADAS as the only available connection", async () => {
  const transitions = [];
  const writes = [];
  const listeners = new Map();
  const buttons = [
    { dataset: { preset: "radar_long" }, disabled: false },
    { dataset: { preset: "camera_long" }, disabled: true },
  ];
  for (const button of buttons) {
    button.addEventListener = (event, callback) => listeners.set(button.dataset.preset, callback);
  }
  const el = { querySelectorAll: () => buttons, querySelector: () => null };
  const ctx = { car: "Hyundai Ioniq 9", carOnly: false };
  const context = {
    CARS: {
      connectionPresets: { radar_long: true, camera_long: false },
      ioniq9AdasDefaults: { HyundaiCameraSCC: 1, CanfdHDA2: 1, SpeedFromPCM: 0, EnableRadarTracks: 0 },
    },
    CarrotIntroApi: { applyPreset: async preset => writes.push(preset) },
    CarrotIntroIcons: { ctrl: "" },
    CarrotIntroShell: { pick: (_, next) => transitions.push(next) },
    escapeHtml: value => value,
  };
  const source = path => readFileSync(new URL(`../src/features/intro/${path}`, import.meta.url), "utf8");
  runInNewContext(source("i18n.js"), context);
  context.CarrotIntro = {
    t: key => context.CarrotIntroI18n.ko[key] || key,
    ctx,
    isHkg: () => true,
    register: step => step.render(el),
  };
  runInNewContext(source("steps/control.js"), context);

  assert.equal([...el.innerHTML.matchAll(/data-preset="/g)].length, 2);
  assert.match(el.innerHTML, /data-preset="radar_long" aria-pressed="true"/);
  assert.match(el.innerHTML, /data-preset="camera_long" aria-pressed="false"\s+disabled>\s*카메라 연결 · 준비 중/);
  assert.match(el.innerHTML, /가감속 신호: 카메라 버스의 순정 신호 사용 \(모드 1\)/);
  assert.match(el.innerHTML, /고속도로 주행 보조 세대: HDA2/);
  assert.match(el.innerHTML, /가감속 제어: 오닉파일럿/);
  assert.match(el.innerHTML, /앞차 감지: 순정 SCC 레이더/);
  assert.deepEqual([...listeners.keys()], ["radar_long"]);

  await listeners.get("radar_long")();
  assert.equal(ctx.preset, "radar_long");
  assert.deepEqual(transitions, ["legal"]);
  assert.deepEqual(writes, []);

  ctx.carOnly = true;
  await listeners.get("radar_long")();
  assert.deepEqual(writes, ["radar_long"]);
  assert.deepEqual(transitions, ["legal", "carSaved"]);
});
