import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

import { roadCameraProof } from "../src/features/road_camera_pairing.js";

const source = readFileSync(new URL("../src/entries/road_camera.js", import.meta.url), "utf8").replace(/^import .*;\n/, "");

function page(hidden = false) {
  const calls = { clear: 0, draws: 0 };
  const context = {
    clearRect() { calls.clear++; },
    drawImage() { calls.draws++; },
    beginPath() {}, moveTo() {}, lineTo() {}, stroke() {},
  };
  const elements = Object.fromEntries(["frame", "status", "placeholder", "toggle", "pairing", "pin", "camera", "camera-mode", "camera-label", "main-legend", "wide-notice"].map(id => [
    id, { value: "", style: {}, events: {}, addEventListener(name, fn) { this.events[name] = fn; }, focus() {}, setAttribute(name, value) { this[name] = value; } },
  ]));
  elements.frame.getContext = () => context;
  const events = {};
  const document = { hidden, getElementById: id => elements[id], addEventListener(name, fn) { events[name] = fn; } };
  const sockets = [];
  class WebSocket {
    constructor(url, protocols) { this.url = url; this.protocols = protocols; this.closed = false; this.sent = []; sockets.push(this); }
    send(data) { this.sent.push(data); }
    close() { this.closed = true; }
  }
  vm.runInNewContext(source, {
    document, WebSocket, roadCameraProof, location: { protocol: "http:", host: "device:4561" },
    performance: { now: () => 1000 }, setInterval() {},
    window: { addEventListener(name, fn) { events[name] = fn; } },
    createImageBitmap: async () => ({ width: 768, height: 434, close() {} }),
  });
  const submit = () => elements.toggle.events.click();
  return { elements, document, events, sockets, calls, submit };
}

test("a hidden first load becomes ready when shown without connecting automatically", () => {
  const h = page(true);
  assert.equal(h.elements.toggle.disabled, true);
  assert.equal(h.elements.toggle.textContent, "영상 시작");
  assert.match(h.elements.status.textContent, /PIN/);
  h.document.hidden = false;
  h.events.visibilitychange();
  assert.equal(h.elements.toggle.disabled, false);
  assert.equal(h.sockets.length, 0);
  h.elements.pin.value = "1234";
  h.submit();
  assert.equal(h.sockets.length, 1);
  assert.deepEqual(Array.from(h.sockets[0].protocols), ["road-camera-v2"]);
  assert.equal(h.elements.toggle.textContent, "영상 중지");
});

test("hiding the page clears a displayed frame, closes the socket, and requires explicit restart", async () => {
  const h = page();
  h.elements.pin.value = "1234";
  h.submit();
  const ws = h.sockets[0];
  await ws.onmessage({ data: {} });
  assert.equal(h.calls.draws, 1);
  assert.equal(h.elements.placeholder.hidden, true);
  const cleared = h.calls.clear;
  h.document.hidden = true;
  h.events.visibilitychange();
  assert.equal(ws.closed, true);
  assert.ok(h.calls.clear > cleared);
  assert.equal(h.elements.placeholder.hidden, false);
  assert.equal(h.elements.pin.disabled, false);
  assert.equal(h.elements.toggle.textContent, "영상 시작");
  await ws.onmessage({ data: {} });
  assert.equal(h.calls.draws, 1);
  h.document.hidden = false;
  h.events.visibilitychange();
  assert.equal(h.sockets.length, 1);
  h.elements.pin.value = "5678";
  h.submit();
  assert.equal(h.sockets.length, 2);
});

test("invalid PIN input never opens a socket and rejected pairing leaves the form ready", () => {
  const h = page();
  for (const value of ["", "123", "12345", "abcd", "１２３４"]) {
    h.elements.pin.value = value;
    h.submit();
  }
  assert.equal(h.sockets.length, 0);
  h.elements.pin.value = "0001";
  h.submit();
  h.sockets[0].onerror();
  assert.equal(h.elements.toggle.textContent, "영상 시작");
  assert.equal(h.elements.pin.disabled, false);
  assert.match(h.elements.status.textContent, /5회/);
  assert.equal(h.sockets[0].closed, true);
});

test("PIN control cannot submit a form or put a named value in a fallback URL", () => {
  const html = readFileSync(new URL("../road-camera.html", import.meta.url), "utf8");
  assert.doesNotMatch(html, /<form\b/i);
  const input = html.match(/<input\b[^>]*\bid="pin"[^>]*>/i)?.[0];
  assert.ok(input);
  assert.doesNotMatch(input, /\bname\s*=/i);
  assert.match(html, /<button\b[^>]*\bid="toggle"[^>]*\btype="button"/i);
});

test("HTTP pairing signs the single nonce with HMAC-SHA256 and clears the PIN", async () => {
  for (const [pin, nonce] of [["0000", "0".repeat(64)], ["1234", "ab".repeat(32)], ["9999", "0123456789abcdef".repeat(4)]]) {
    const h = page();
    h.elements.pin.value = pin;
    h.elements.pin.events.keydown({ key: "Enter", preventDefault() {} });
    const ws = h.sockets[0];
    assert.equal(ws.url, "ws://device:4561/ws/road-camera");
    assert.deepEqual(Array.from(ws.protocols), ["road-camera-v2"]);
    assert.equal(h.elements.pin.value, "");
    assert.equal(ws.sent.length, 0);
    await ws.onmessage({ data: JSON.stringify({ type: "challenge", nonce }) });
    assert.deepEqual(JSON.parse(ws.sent[0]), {
      type: "proof",
      proof: createHmac("sha256", pin).update(nonce, "ascii").digest("hex"),
    });
    await ws.onmessage({ data: JSON.stringify({ type: "challenge", nonce }) });
    assert.equal(ws.sent.length, 1);
    assert.equal(ws.closed, true);
  }
});

test("malformed challenges never produce a proof", async () => {
  for (const nonce of ["", "a".repeat(63), "A".repeat(64), "z".repeat(64)]) {
    const h = page();
    h.elements.pin.value = "1234";
    h.submit();
    const ws = h.sockets[0];
    await ws.onmessage({ data: JSON.stringify({ type: "challenge", nonce }) });
    assert.equal(ws.sent.length, 0);
    assert.equal(ws.closed, true);
  }
});

test("wide switch clears the main frame and recovers within the same session", async () => {
  const h = page();
  h.elements.pin.value = "1234";
  h.submit();
  const ws = h.sockets[0];
  const message = data => ws.onmessage({ data: JSON.stringify(data) });
  const mode = h.elements["camera-mode"];
  assert.equal(mode.disabled, true);
  await message({ type: "status", state: "connecting", camera: "road" });
  await ws.onmessage({ data: {} });
  mode.events.click();
  assert.deepEqual(JSON.parse(ws.sent[0]), { type: "switch", camera: "wide" });
  await ws.onmessage({ data: {} });
  assert.equal(h.calls.draws, 1);
  await message({ type: "status", state: "connecting", camera: "wide" });
  await message({ type: "guide", camera: "wide" });
  await ws.onmessage({ data: {} });
  assert.equal(h.calls.draws, 2);
  assert.equal(h.elements["main-legend"].hidden, true);
  assert.equal(h.elements["wide-notice"].hidden, false);
  await message({ type: "status", state: "unavailable", camera: "wide", message: "광각 영상이 없습니다" });
  assert.equal(h.elements.placeholder.textContent, "광각 영상이 없습니다");
  mode.events.click();
  assert.deepEqual(JSON.parse(ws.sent[1]), { type: "switch", camera: "road" });
  assert.equal(h.sockets.length, 1);
});
