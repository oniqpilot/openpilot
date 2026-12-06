import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../../../remote_debug/setup.js", import.meta.url), "utf8");
const connected = { ok: true, state: "connected", remaining_seconds: 300 };
const response = (status, value) => ({ status, json: async () => value });
const settle = () => new Promise(resolve => setImmediate(resolve));

function browserPair(script, { rejectRetry = false } = {}) {
  let cookie = "";
  let stops = 0;
  const initialBootstraps = [];
  const requests = [];

  function tab(name) {
    const elements = new Map();
    const element = id => {
      if (!elements.has(id)) elements.set(id, { hidden: true, textContent: "", value: "" });
      return elements.get(id);
    };
    const context = {
      document: { getElementById: element },
      window: { addEventListener() {} },
      URL,
      setTimeout() {}, // Poll runs once at startup. This scenario controls the next user request.
      async fetch(path, options = {}) {
        if (path === "/bootstrap") {
          if (!cookie) {
            return new Promise(resolve => initialBootstraps.push(token => {
              cookie = token;
              resolve(response(200, { csrf: token }));
            }));
          }
          requests.push({ name, path, token: cookie });
          return response(200, { csrf: cookie });
        }
        const token = options.headers["X-CSRF-Token"];
        requests.push({ name, path, token });
        if (path.endsWith("/stop")) stops += 1;
        if (token !== cookie || (rejectRetry && path.endsWith("/stop"))) {
          return response(403, { ok: false, reason: "csrf" });
        }
        return response(200, path.endsWith("/stop") ? { ok: true, state: "off" } : connected);
      },
    };
    runInNewContext(script, context);
    return { element };
  }

  const first = tab("first");
  const second = tab("second");
  return {
    first, second, requests,
    get stops() { return stops; },
    async deliverInitialBootstraps() {
      assert.equal(initialBootstraps.length, 2, "both tabs requested tokens before either received a cookie");
      initialBootstraps[0]("first-token");
      await settle();
      assert.equal(first.element("stop").hidden, false);
      initialBootstraps[1]("second-token");
      await settle();
      assert.equal(second.element("stop").hidden, false);
    },
  };
}

async function verifyStopRace(script) {
  const browser = browserPair(script);
  await browser.deliverInitialBootstraps();
  await browser.first.element("stop").onclick();
  assert.equal(browser.first.element("state").textContent, "원격 점검 꺼짐");
  assert.equal(browser.first.element("error").textContent, "");
  assert.equal(browser.stops, 2);
  assert.deepEqual(browser.requests.filter(request => request.name === "first").slice(-3), [
    { name: "first", path: "/api/remote_debug/stop", token: "first-token" },
    { name: "first", path: "/bootstrap", token: "second-token" },
    { name: "first", path: "/api/remote_debug/stop", token: "second-token" },
  ]);
}

test("Stop recovers after a second initial tab overwrites the shared CSRF cookie", async () => {
  await verifyStopRace(source);
});

test("a repeated CSRF rejection permits one retry and keeps Stop visible", async () => {
  const browser = browserPair(source, { rejectRetry: true });
  await browser.deliverInitialBootstraps();
  await browser.first.element("stop").onclick();
  assert.equal(browser.stops, 2);
  assert.equal(browser.first.element("stop").hidden, false);
  assert.equal(browser.first.element("state").textContent, "원격 점검 켜짐");
  assert.notEqual(browser.first.element("error").textContent, "");
});
