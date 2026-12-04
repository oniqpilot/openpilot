import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { createLfaIcon } from "../src/features/drive/contents/vision/hud/widgets/lfa_icon.js";

/* The web HUD's LFA icon is the IonPilot mark, served from the device's asset tree.
 * server/app.py maps /shared-assets/ onto selfdrive/assets (SELFDRIVE_ASSETS_DIR). */
const SHARED_ASSETS = new URL("../../../assets/", import.meta.url);
const PNG_MAGIC = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

class FakeNode {
  constructor(name) {
    this.nodeName = name;
    this.attrs = Object.create(null);
    this.children = [];
    this.className = "";
    this.style = {};
    this.classList = { toggle: () => true, add() {}, remove() {}, contains: () => false };
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  appendChild(c) { this.children.push(c); return c; }
  append(...cs) { this.children.push(...cs); }
}
const doc = { createElement: (name) => new FakeNode(name), createElementNS: (_ns, name) => new FakeNode(name) };

function lfaImageUrl() {
  const img = createLfaIcon(doc).el.children.find((node) => node.nodeName === "img");
  assert.ok(img, "the LFA widget draws an <img>");
  return img.getAttribute("src");
}

test("the web HUD's LFA icon is the IonPilot mark, a bundled PNG", () => {
  const src = lfaImageUrl();
  assert.equal(src, "/shared-assets/ionpilot/symbol.png");
  const bytes = readFileSync(new URL(src.slice("/shared-assets/".length), SHARED_ASSETS));
  assert.deepEqual(bytes.subarray(0, 8), PNG_MAGIC, "the URL resolves to a PNG in selfdrive/assets");
});

/* Resolves a bundled expression to its string: a literal, a template of resolved names, or a name declared as either.
 * esbuild minifies names, so the bundle is followed binding by binding instead of grepping for a path. */
export function resolveBundled(bundle, expr, depth = 0) {
  assert.ok(depth < 8, `could not resolve ${expr}`);
  const literal = /^"([^"]*)"$|^'([^']*)'$/.exec(expr);
  if (literal) return literal[1] ?? literal[2];
  const template = /^`([^`]*)`$/.exec(expr);
  if (template) return template[1].replace(/\$\{([A-Za-z_$][\w$]*)\}/g, (_, name) => resolveBundled(bundle, name, depth + 1));
  assert.match(expr, /^[A-Za-z_$][\w$]*$/, `unexpected src expression ${expr}`);
  const declarations = [...bundle.matchAll(new RegExp(`(?:^|[^\\w$.])${expr.replace(/\$/g, "\\$")}=("[^"]*"|'[^']*'|\`[^\`]*\`)`, "g"))];
  assert.equal(declarations.length, 1, `${expr} must have one string declaration in the bundle`);
  return resolveBundled(bundle, declarations[0][1], depth + 1);
}

export function deployedLfaSrc(bundle) {
  const sites = [...bundle.matchAll(/alt:"LFA",src:([^,}]+)/g)];
  assert.equal(sites.length, 1, "one LFA image in the drive bundle");
  return resolveBundled(bundle, sites[0][1].trim());
}

test("the deployed drive bundle's LFA image resolves to the IonPilot asset", () => {
  // The device serves js/generated/drive.js (web/build.mjs), not src/: a stale bundle would still show the old icon.
  const bundle = readFileSync(new URL("../js/generated/drive.js", import.meta.url), "utf8");
  const src = deployedLfaSrc(bundle);
  assert.ok(src.startsWith("/shared-assets/"), src);
  const deployed = readFileSync(new URL(src.slice("/shared-assets/".length), SHARED_ASSETS));
  assert.deepEqual(deployed, readFileSync(new URL("ionpilot/symbol.png", SHARED_ASSETS)), "the bundled IonPilot mark");
});

test("the resolver follows literals and rejects a missing image", () => {
  const bundle = 'vr="/shared-assets",rp=`${vr}/ionpilot/symbol.png`;f({class:"chud-lfa-img",attrs:{alt:"LFA",src:rp}})';
  assert.equal(deployedLfaSrc(bundle), "/shared-assets/ionpilot/symbol.png");
  const missing = bundle.replace("src:rp", 'src:"/missing.png"');
  assert.equal(deployedLfaSrc(missing), "/missing.png");
  assert.throws(() => readFileSync(new URL("missing.png", SHARED_ASSETS)));
});
