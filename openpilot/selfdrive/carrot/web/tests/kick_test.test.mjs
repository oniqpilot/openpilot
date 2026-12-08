import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { STAGES, canVerify, createHeartbeat, startHeartbeat, failedChecks, liveText, missingPreflight, resultText } from "../src/entries/kick_test.js";

test("stage list matches the server stages in order", () => {
  const server = readFileSync(new URL("../../server/services/kick_test.py", import.meta.url), "utf8");
  const ids = [...server.matchAll(/^ {2}"(\w+)": \("(parked|moving)"/gm)].map((match) => match[1]);
  assert.deepEqual(STAGES.map((stage) => stage.id), ids);
});

test("result text and failed checks name what failed with the measured value", () => {
  assert.equal(resultText(undefined), "아직 안 함");
  assert.equal(resultText({ passed: true }), "통과");
  assert.equal(resultText({ passed: false, aborted: "page" }), "중단됨");
  assert.equal(resultText({ passed: false, checks: [] }), "실패");
  const result = { passed: false, checks: [
    { ok: true, label: "켜짐", value: 0.3 },
    { ok: false, label: "요청 후 1초 안에 깜빡이 켜짐", value: 0.62 },
    { ok: false, label: "CAN 오류 카운터 변화 없음", value: [0, 3, 0] },
    { ok: false, label: "운전자 레버 입력으로 읽히지 않음", value: null },
  ] };
  assert.deepEqual(failedChecks(result), [
    "요청 후 1초 안에 깜빡이 켜짐 (0.62)", "CAN 오류 카운터 변화 없음 (0, 3, 0)", "운전자 레버 입력으로 읽히지 않음",
  ]);
  assert.deepEqual(failedChecks({ passed: true, checks: result.checks }), []);
});

test("a stage stays locked until the server reports every precondition", () => {
  assert.deepEqual(missingPreflight(null, "parked_left"), ["상태를 불러오는 중"]);
  const state = { preflight: { parked_left: [{ ok: true, label: "기어 D" }, { ok: false, label: "정차 · 브레이크 밟음" }] } };
  assert.deepEqual(missingPreflight(state, "parked_left"), ["정차 · 브레이크 밟음"]);
});

test("live text follows the trial phase", () => {
  assert.equal(liveText(null), "");
  assert.match(liveText({ stage: "moving_left", state: "armed", inBand: false }), /시속 30–50km/);
  assert.match(liveText({ stage: "parked_left", state: "running", elapsed: 3.7, seconds: 16 }), /3초 \/ 16초/);
  assert.match(liveText({ stage: "parked_lever", state: "running", lever: false }), /레버를 움직이세요/);
  assert.match(liveText({ stage: "parked_left", state: "settling" }), /꺼짐 확인/);
});

function heartbeatRig({ hidden = false, token = null, reply = { trial: null } } = {}) {
  const rig = { hidden, token, posts: [], states: [], errors: [], reply };
  rig.tick = createHeartbeat({
    post: async (url, body) => {
      rig.posts.push({ url, body });
      if (rig.beforeReply) rig.beforeReply();
      if (rig.reply instanceof Error) throw rig.reply;
      return rig.reply;
    },
    isHidden: () => rig.hidden,
    getToken: () => rig.token,
    setToken: (value) => { rig.token = value; },
    onState: (state) => rig.states.push(state),
    onError: (err) => rig.errors.push(err),
  });
  return rig;
}

test("heartbeat stops carrying the token while the page is hidden", async () => {
  const rig = heartbeatRig({ hidden: true, token: "t1", reply: { trial: { stage: "parked_left" } } });
  assert.equal(await rig.tick(), false);
  assert.deepEqual(rig.posts, []);                    // hidden: nothing sent, the server lease runs out
  rig.hidden = false;
  assert.equal(await rig.tick(), true);
  assert.deepEqual(rig.posts, [{ url: "/api/kick_test/heartbeat", body: { token: "t1" } }]);
  assert.equal(rig.token, "t1");
});

test("the page's heartbeat follows the document's own visibility", async () => {
  const listeners = {};
  const doc = { hidden: true, addEventListener: (name, fn) => { listeners[name] = fn; } };
  let interval = null;
  const posts = [];
  const token = "t1";
  startHeartbeat({
    doc,
    every: (fn, ms) => { interval = { fn, ms }; },
    post: async (url, body) => { posts.push(body); return { trial: { stage: "parked_left" } }; },
    getToken: () => token,
    setToken: () => {},
    onState: () => {},
    onError: () => {},
  });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(interval.ms, 250);
  interval.fn();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(posts, []);                         // a hidden tab never sends the trial token
  doc.hidden = false;
  listeners.visibilitychange();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(posts, [{ token: "t1" }]);          // visible again: beats at once
});

test("the page's interval keeps renewing the token while visible and stops when hidden", async () => {
  const doc = { hidden: false, addEventListener: () => {} };
  let tick = null;
  const posts = [];
  startHeartbeat({
    doc,
    every: (fn) => { tick = fn; },
    post: async (url, body) => { posts.push(body); return { trial: { stage: "parked_left" } }; },
    getToken: () => "t1",
    setToken: () => {},
    onState: () => {},
    onError: () => {},
  });
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  await settle();
  posts.length = 0;                                    // drop the immediate first beat
  tick();
  await settle();
  tick();
  await settle();
  assert.deepEqual(posts, [{ token: "t1" }, { token: "t1" }]);   // each interval tick renews
  doc.hidden = true;
  tick();
  await settle();
  assert.equal(posts.length, 2);                       // hidden: the interval sends nothing
});

test("the page wires the heartbeat through startHeartbeat", () => {
  const source = readFileSync(new URL("../src/entries/kick_test.js", import.meta.url), "utf8");
  const init = source.slice(source.indexOf("function init("));
  assert.match(init, /startHeartbeat\(\{\s*doc: document,/);
  assert.doesNotMatch(init, /createHeartbeat\(/);
});

test("heartbeat without a token only watches", async () => {
  const rig = heartbeatRig();
  assert.equal(await rig.tick(), true);
  assert.deepEqual(rig.posts[0].body, {});
  assert.equal(rig.states.length, 1);
});

test("heartbeat drops the token once the server reports no trial", async () => {
  const rig = heartbeatRig({ token: "t1", reply: { trial: null } });
  await rig.tick();
  assert.equal(rig.token, null);
  rig.reply = { trial: null };
  await rig.tick();
  assert.deepEqual(rig.posts[1].body, {});            // the ended trial's token is never resent
});

test("heartbeat ignores a reply that raced a new start", async () => {
  const rig = heartbeatRig({ token: "old", reply: { trial: null } });
  rig.beforeReply = () => { rig.token = "new"; };      // start answered while this beat was in flight
  assert.equal(await rig.tick(), false);
  assert.equal(rig.token, "new");
  assert.deepEqual(rig.states, []);
});

test("heartbeat never overlaps itself and reports a lost connection", async () => {
  const rig = heartbeatRig({ reply: new Error("offline") });
  const [first, second] = await Promise.all([rig.tick(), rig.tick()]);
  assert.deepEqual([first, second], [false, false]);
  assert.equal(rig.posts.length, 1);
  assert.equal(rig.errors.length, 1);
});

test("stage rows are built once and updated in place", () => {
  const source = readFileSync(new URL("../src/entries/kick_test.js", import.meta.url), "utf8");
  const start = source.indexOf("function renderStages(");
  assert.ok(start > 0);
  const body = source.slice(start, source.indexOf("\n  function ", start + 1));
  assert.match(body, /views\.get\(/);                               // reuses the rows built once
  assert.doesNotMatch(body, /createElement\("(h3|button)"\)/);      // rows and buttons are not rebuilt per render
});

test("saving needs all stages, no running trial and all three confirmations", () => {
  const all = { clusterLamp: true, noWarning: true, noDtc: true };
  assert.equal(canVerify({ complete: true, trial: null }, all), true);
  assert.equal(canVerify({ complete: false, trial: null }, all), false);
  assert.equal(canVerify({ complete: true, trial: { stage: "parked_left" } }, all), false);
  assert.equal(canVerify({ complete: true, trial: null }, { ...all, noDtc: false }), false);
  assert.equal(canVerify({ complete: true, trial: null }, { clusterLamp: true }), false);
});

test("page has the stop control and no native dialogs", () => {
  const html = readFileSync(new URL("../kick-test.html", import.meta.url), "utf8");
  const source = readFileSync(new URL("../src/entries/kick_test.js", import.meta.url), "utf8");
  assert.match(html, /id="stop" type="button"/);
  assert.doesNotMatch(source, /\b(alert|confirm|prompt)\(/);
  const tools = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  assert.match(tools, /href="\/kick-test.html">깜빡이 시험</);
});
