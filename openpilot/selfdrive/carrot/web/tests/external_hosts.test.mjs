import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

import { ASSISTANT_RELAY } from "../src/features/tools/assistant_policy.js";

test("no relay, manual link or map page is built in", async () => {
  assert.equal(ASSISTANT_RELAY, "");
  for (const path of ["../js/shared/constants.js", "../js/realtime/carrot_map.js", "../js/generated/tools.js"]) {
    const source = await readFile(new URL(path, import.meta.url), "utf8");
    assert.doesNotMatch(source, /jominki354|shind0|man\.carrotpilot|tmux\.carrotpilot|discord(app)?\.com\/api\/webhooks/, path);
  }
});
