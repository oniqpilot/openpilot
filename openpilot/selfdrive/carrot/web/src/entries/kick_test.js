export const STAGES = [
  { id: "parked_left", place: "parked", title: "왼쪽 깜빡이", action: "왼쪽 켜기" },
  { id: "parked_right", place: "parked", title: "오른쪽 깜빡이", action: "오른쪽 켜기" },
  { id: "parked_lever", place: "parked", title: "레버가 이기는지",
    action: "왼쪽 켜고 레버 시험", hint: "깜빡이가 켜지면 레버를 아무 쪽으로나 한 번 움직이세요." },
  { id: "moving_left", place: "moving", title: "주행 중 왼쪽", action: "왼쪽 시작" },
  { id: "moving_right", place: "moving", title: "주행 중 오른쪽", action: "오른쪽 시작" },
];

export const HEARTBEAT_MS = 250;

/**
 * The page's dead-man signal. A hidden page sends nothing, so the server stops renewing the
 * lamp and card drops it when the lease runs out. A reply from before a start or stop
 * (token changed meanwhile) is stale and ignored.
 */
export function createHeartbeat({ post, isHidden, getToken, setToken, onState, onError }) {
  let beating = false;
  return async function tick() {
    if (beating || isHidden()) return false;
    beating = true;
    const sent = getToken();
    try {
      const reply = await post("/api/kick_test/heartbeat", sent ? { token: sent } : {});
      if (getToken() !== sent) return false;
      if (!reply.trial && sent) setToken(null);
      onState(reply);
      return true;
    } catch (err) {
      onError(err);
      return false;
    } finally {
      beating = false;
    }
  };
}

/** Wires the heartbeat to the page: the document's own visibility gates it, and becoming
 * visible again or each interval beats. Returns the beat function. */
export function startHeartbeat({ doc, every, post, getToken, setToken, onState, onError }) {
  const beat = createHeartbeat({ post, isHidden: () => doc.hidden, getToken, setToken, onState, onError });
  doc.addEventListener("visibilitychange", () => { void beat(); });
  every(() => { void beat(); }, HEARTBEAT_MS);
  void beat();
  return beat;
}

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
  if (trial.state === "armed") return trial.inBand ? `${name}: 속도 확인됨, 곧 켭니다` : `${name}: 시속 30–50km를 유지하세요`;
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

  // Built once; later renders only change text and state, so focus and keyboard navigation survive.
  const views = new Map();
  for (const list of document.querySelectorAll(".stages")) {
    for (const stage of STAGES.filter((item) => item.place === list.dataset.place)) {
      const item = document.createElement("li");
      const head = document.createElement("div");
      head.className = "stage-head";
      const title = Object.assign(document.createElement("h3"), { textContent: stage.title });
      const badge = Object.assign(document.createElement("span"), { className: "badge" });
      head.append(title, badge);
      item.append(head);
      if (stage.hint) item.append(Object.assign(document.createElement("p"), { className: "secondary", textContent: stage.hint }));
      const failed = Object.assign(document.createElement("ul"), { className: "failed", hidden: true });
      const button = Object.assign(document.createElement("button"), { type: "button", textContent: stage.action });
      button.addEventListener("click", () => start(stage.id));
      const why = Object.assign(document.createElement("p"), { className: "secondary small", hidden: true });
      item.append(failed, button, why);
      list.append(item);
      views.set(stage.id, { badge, failed, button, why, failedText: "" });
    }
  }

  function renderStages() {
    for (const stage of STAGES) {
      const view = views.get(stage.id);
      const result = state?.results?.[stage.id];
      view.badge.dataset.state = result ? (result.passed ? "pass" : "fail") : "none";
      view.badge.textContent = resultText(result);
      const failed = failedChecks(result);
      const failedText = failed.join("\n");
      if (failedText !== view.failedText) {
        view.failed.replaceChildren(...failed.map((text) => Object.assign(document.createElement("li"), { textContent: text })));
        view.failedText = failedText;
      }
      view.failed.hidden = failed.length === 0;
      const missing = missingPreflight(state, stage.id);
      view.button.disabled = busy || Boolean(state?.trial) || missing.length > 0;
      const why = missing.length && !state?.trial ? `준비 필요: ${missing.join(", ")}` : "";
      if (view.why.textContent !== why) view.why.textContent = why;
      view.why.hidden = !why;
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

  startHeartbeat({
    doc: document,
    every: setInterval,
    post,
    getToken: () => token,
    setToken: (value) => { token = value; },
    onState: (reply) => { state = reply; render(); },
    onError: () => {
      notice.textContent = "기기와 연결이 끊겼습니다. 깜빡이는 2초 안에 저절로 꺼집니다.";
      render();
    },
  });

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
      const reply = await post("/api/kick_test/start", { stage, nonce: state?.nonce });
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
  render();
}

if (typeof document !== "undefined") init();
