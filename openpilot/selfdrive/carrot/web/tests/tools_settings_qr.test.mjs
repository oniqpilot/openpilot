import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../src/features/tools/settings_qr.js", import.meta.url), "utf8");

function functionSource(name) {
  const start = source.search(new RegExp(`^(?:async )?function ${name}\\(`, "m"));
  assert.notEqual(start, -1);
  return source.slice(start, source.indexOf("\n}", start) + 2);
}

for (const [scenario, branch, expected] of [
  ["empty branch", "", "oniqpilot-20261205.png"],
  ["failed branch lookup", new Error("Params unavailable"), "oniqpilot-20261205.png"],
  ["branch with only unsafe characters", "/:*?", "oniqpilot-20261205.png"],
  ["named branch", "feature/backup", "feature-backup-20261205.png"],
]) {
  test(`QR backup filename uses the expected prefix for ${scenario}`, async () => {
    const context = vm.createContext({
      Date: class extends Date {
        constructor() { super(2026, 11, 5); }
      },
      async bulkGet(keys) {
        assert.deepEqual(Array.from(keys), ["GitBranch"]);
        if (branch instanceof Error) throw branch;
        return { GitBranch: branch };
      },
    });
    for (const name of ["toolsQrSafeFilePart", "toolsQrDateStamp", "toolsQrBackupFileName"]) {
      vm.runInContext(functionSource(name), context);
    }
    assert.equal(await context.toolsQrBackupFileName(), expected);
  });
}
