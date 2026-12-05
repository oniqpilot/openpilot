import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../src/entries/road_camera.js", import.meta.url), "utf8");

function page(hidden = false) {
  const calls = { clear: 0, draws: 0 };
  const context = {
    clearRect() { calls.clear++; },
    drawImage() { calls.draws++; },
  };
  const elements = Object.fromEntries(["frame", "status", "placeholder", "toggle", "pairing", "pin", "camera"].map(id => [
    id, { value: "", style: {}, events: {}, addEventListener(name, fn) { this.events[name] = fn; }, focus() {} },
  ]));
  elements.frame.getContext = () => context;
  const events = {};
  const document = { hidden, getElementById: id => elements[id], addEventListener(name, fn) { events[name] = fn; } };
  const sockets = [];
  class WebSocket {
    constructor(url, protocols) { this.url = url; this.protocols = protocols; this.closed = false; sockets.push(this); }
    close() { this.closed = true; }
  }
  vm.runInNewContext(source, {
    document, WebSocket, location: { protocol: "http:", host: "device:4561" },
    performance: { now: () => 1000 }, setInterval() {},
    window: { addEventListener(name, fn) { events[name] = fn; } },
    createImageBitmap: async () => ({ width: 768, height: 434, close() {} }),
  });
  const submit = () => elements.pairing.events.submit({ preventDefault() {} });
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
  assert.deepEqual(Array.from(h.sockets[0].protocols), ["road-camera-v1", "pin-1234"]);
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
