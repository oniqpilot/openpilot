import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../js/realtime/app_realtime.js", import.meta.url), "utf8");
const start = source.indexOf("\n}", source.indexOf("function startLiveRuntimeStateFetch(")) + 2;
const end = source.indexOf("window.CarrotVisionSyncAvailability", start);
assert.ok(start >= 0 && end > start);

for (const clusterHud of [0, 1]) {
  for (const enabled of [0, 1]) {
    test(`web video availability: HUD=${clusterHud}, vision=${enabled}`, async () => {
      let availability;
      const badge = {
        classList: { remove() {} },
        dataset: {},
        replaceChildren() {},
        setAttribute() {},
        removeAttribute() {},
      };
      const context = vm.createContext({
        fetch: async () => ({
          ok: true, json: async () => ({ ok: true, values: { ClusterHud: clusterHud, CarrotVisionEnabled: enabled } }),
        }),
        CARROT_DEVICE_RUNTIME_STATE: { clusterHud, carrotVisionEnabled: enabled },
        updateCarrotDeviceRuntimeState: () => true,
        syncCarrotVisionEnvironmentState: () => {},
        isCarrotRecordedReplayActive: () => false,
        isCarrotVisionTestActive: () => false,
        document: { getElementById: id => id === "visionDisabledMessage" ? badge : null },
        window: {},
        isCarrotVisionActive: () => false,
        setCarrotVisionAvailable: (available) => { availability = available; },
        setCarrotVisionPhase: () => {},
        CARROT_VISION_PHASE: { INACTIVE: "inactive" },
        rtcStatusSet: () => {},
        syncCarrotRealtimeLifecycle: () => {},
        getUIText: (_key, fallback) => fallback,
      });
      vm.runInContext(source.slice(start, end), context);
      assert.equal(await context.syncCarrotVisionAvailability(), Boolean(enabled));
      assert.equal(availability, Boolean(enabled));
      assert.equal(badge.hidden, Boolean(enabled));
    });
  }
}
