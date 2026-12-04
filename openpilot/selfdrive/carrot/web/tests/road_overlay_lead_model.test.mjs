import assert from "node:assert/strict";
import test from "node:test";

import { createRoadOverlayLeadModel } from "../src/features/drive/contents/vision/road_overlay_lead_model.js";

test("active cruise shows the ONIQPILOT label on both the lead and the path", () => {
  const overlay = createRoadOverlayLeadModel();
  const hud = { carState: { carrotCruise: 1, brakeHoldActive: false, softHoldActive: 0 } };

  assert.equal(overlay.resolveLeadState({}, hud).text, "ONIQPILOT");
  assert.equal(overlay.getPathStatusText(hud), "ONIQPILOT");
});
