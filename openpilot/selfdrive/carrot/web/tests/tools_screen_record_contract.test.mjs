import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("Tools system group omits the retired recording controls", () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const system = html.slice(html.indexOf('<div id="toolsGroupBodySystem"'), html.indexOf('<div id="toolsGroupBodySettings"'));
  assert.match(system, /id="btnDeleteLogs"/);
  assert.doesNotMatch(system, /id="(?:btnRecordToggle|btnDeleteVideos)"/);
});
