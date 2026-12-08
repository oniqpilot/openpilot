export const STAGES = [
  { id: "parked_left", place: "parked", title: "왼쪽 깜빡이", action: "왼쪽 켜기" },
  { id: "parked_right", place: "parked", title: "오른쪽 깜빡이", action: "오른쪽 켜기" },
  { id: "parked_lever", place: "parked", title: "레버가 이기는지",
    action: "왼쪽 켜고 레버 시험", hint: "깜빡이가 켜지면 레버를 아무 쪽으로나 한 번 움직이세요." },
  { id: "moving_left", place: "moving", title: "주행 중 왼쪽", action: "왼쪽 대기" },
  { id: "moving_right", place: "moving", title: "주행 중 오른쪽", action: "오른쪽 대기" },
];

const HEARTBEAT_MS = 250;

export function resultText(result) {
  if (!result) return "아직 안 함";
  if (result.passed) return "통과";
  return result.aborted ? "중단됨" : "실패";
}

export function failedChecks(result) {
  if (!result || result.passed || !Array.isArray(result.checks)) return [];
  return result.checks.filter((check) => !check.ok).map((check) => {
    const value = check.value === null || check.value === undefined ? "" : ` (${Array.isArray(check.value) ? check.value.join(", ") : check.value})`;
    return `${check.label}${value}`;
  });
}

export function missingPreflight(state, stage) {
  const checks = state?.preflight?.[stage];
  return Array.isArray(checks) ? checks.filter((check) => !check.ok).map((check) => check.label) : ["상태를 불러오는 중"];
}

export function liveText(trial) {
  if (!trial) return "";
  const stage = STAGES.find((item) => item.id === trial.stage);
  const name = stage ? stage.title : trial.stage;
  if (trial.state === "armed") return trial.inBand ? `${name}: 속도 확인됨, 곧 켭니다` : `${name}: 시속 30–50km로 달리면 켜집니다`;
  if (trial.state === "settling") return `${name}: 꺼짐 확인 중`;
  if (trial.stage === "parked_lever") return trial.lever ? `${name}: 레버 감지, 확인 중` : `${name}: 깜빡이가 켜지면 레버를 움직이세요`;
  return `${name}: 켜는 중 ${Math.floor(trial.elapsed)}초 / ${trial.seconds}초`;
}

export function canVerify(state, confirmations) {
  return Boolean(state && state.complete && !state.trial && Object.values(confirmations).every(Boolean)
    && Object.keys(confirmations).length === 3);
}

function init() {
  const $ = (id) => document.getElementById(id);
  const notice = $("notice");
  const confirmBoxes = [...document.querySelectorAll("[data-confirm]")];
  let state = null;
  let token = null;
  let busy = false;
  let beating = false;

  async function post(path, body) {
    const response = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), cache: "no-store",
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(payload.error || "요청을 처리하지 못했습니다.");
      error.response = payload;
      throw error;
    }
    return payload;
  }

  function confirmations() {
    return Object.fromEntries(confirmBoxes.map((box) => [box.dataset.confirm, box.checked]));
  }

  function renderStages() {
    for (const list of document.querySelectorAll(".stages")) {
      list.replaceChildren(...STAGES.filter((stage) => stage.place === list.dataset.place).map((stage) => {
        const result = state?.results?.[stage.id];
        const item = document.createElement("li");
        const head = document.createElement("div");
        head.className = "stage-head";
        const title = document.createElement("h3");
        title.textContent = stage.title;
        const badge = document.createElement("span");
        badge.className = "badge";
        badge.dataset.state = result ? (result.passed ? "pass" : "fail") : "none";
        badge.textContent = resultText(result);
        head.append(title, badge);
        item.append(head);
        if (stage.hint) {
          const hint = document.createElement("p");
          hint.className = "secondary";
          hint.textContent = stage.hint;
          item.append(hint);
        }
        const failed = failedChecks(result);
        if (failed.length) {
          const list = document.createElement("ul");
          list.className = "failed";
          list.replaceChildren(...failed.map((text) => Object.assign(document.createElement("li"), { textContent: text })));
          item.append(list);
        }
        const missing = missingPreflight(state, stage.id);
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = stage.action;
        button.disabled = busy || Boolean(state?.trial) || missing.length > 0;
        button.addEventListener("click", () => start(stage.id));
        item.append(button);
        if (missing.length && !state?.trial) {
          const why = document.createElement("p");
          why.className = "secondary small";
          why.textContent = `준비 필요: ${missing.join(", ")}`;
          item.append(why);
        }
        return item;
      }));
    }
  }

  function render() {
    $("verified").textContent = state?.verified
      ? "시험 통과가 저장돼 있습니다. 추월 보조 설정을 켤 수 있습니다."
      : state?.complete ? "모든 시험을 통과했습니다. 아래에서 눈으로 확인한 항목을 체크하고 저장하세요."
        : "아직 통과하지 않았습니다. 추월 보조는 잠겨 있습니다.";
    if (state?.notice) notice.textContent = state.notice;
    const trial = state?.trial;
    $("live").hidden = !trial;
    if (trial) {
      $("live-title").textContent = liveText(trial);
      $("live-progress").value = trial.state === "running" ? Math.min(100, (trial.elapsed / trial.seconds) * 100) : 0;
    }
    const vehicle = state?.vehicle || {};
    $("v-speed").textContent = typeof vehicle.v === "number" ? `${Math.round(vehicle.v * 3.6)} km/h` : "-";
    $("v-gear").textContent = vehicle.gear || "-";
    $("v-lamp").textContent = vehicle.left ? "왼쪽" : vehicle.right ? "오른쪽" : vehicle.left === false ? "꺼짐" : "-";
    $("v-lever").textContent = vehicle.drv_dir === 1 ? "왼쪽" : vehicle.drv_dir === 2 ? "오른쪽" : vehicle.drv_dir === 0 ? "중립" : "-";
    $("verify").disabled = busy || !canVerify(state, confirmations());
    renderStages();
  }

  async function beat() {
    if (beating) return;
    beating = true;
    try {
      // Always carry the token: a reply sent before start may land after it and show no trial.
      const sent = token;
      const reply = await post("/api/kick_test/heartbeat", sent ? { token: sent } : {});
      if (token !== sent) return;   // a start or stop replaced the token meanwhile; this reply is stale
      state = reply;
      if (!state.trial && sent) token = null;
    } catch {
      notice.textContent = "기기와 연결이 끊겼습니다. 깜빡이는 2초 안에 저절로 꺼집니다.";
    } finally {
      beating = false;
      render();
    }
  }

  async function run(action) {
    if (busy) return;
    busy = true;
    notice.textContent = "";
    render();
    try {
      await action();
    } catch (err) {
      notice.textContent = err.message || "요청을 처리하지 못했습니다.";
    } finally {
      busy = false;
      render();
    }
  }

  function start(stage) {
    return run(async () => {
      const reply = await post("/api/kick_test/start", { stage });
      token = reply.token;
      state = reply;
    });
  }

  $("stop").addEventListener("click", async () => {
    token = null;
    try {
      state = await post("/api/kick_test/stop", {});
    } catch {
      notice.textContent = "끄기 요청이 닿지 않았습니다. 깜빡이는 2초 안에 저절로 꺼집니다.";
    }
    render();
  });
  $("verify").addEventListener("click", () => run(async () => {
    state = await post("/api/kick_test/verify", { confirmations: confirmations() });
    notice.textContent = "시험 통과를 저장했습니다.";
  }));
  $("reset").addEventListener("click", () => run(async () => {
    state = await post("/api/kick_test/reset", {});
    confirmBoxes.forEach((box) => { box.checked = false; });
    notice.textContent = "시험 기록을 지웠습니다. 추월 보조는 다시 잠깁니다.";
  }));
  confirmBoxes.forEach((box) => box.addEventListener("change", render));
  // A hidden page stops beating, so the lamp releases by itself.
  document.addEventListener("visibilitychange", () => { if (!document.hidden) void beat(); });
  setInterval(() => { if (!document.hidden) void beat(); }, HEARTBEAT_MS);
  void beat();
}

if (typeof document !== "undefined") init();
