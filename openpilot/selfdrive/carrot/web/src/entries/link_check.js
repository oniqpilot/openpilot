const labels = {
  HyundaiCameraSCC: "가감속 신호 연결 방식",
  CanfdHDA2: "고속도로 주행 보조 세대 (HDA)",
  SpeedFromPCM: "PCM차량속도제어",
  EnableRadarTracks: "레이더트랙,SCC레이더설정(0)",
  EnableCornerRadar: "코너 레이더",
  CcncClusterDisplay: "CCNC 계기판 표시",
  CcncTrafficBackground: "CCNC 신호등 배경",
  HDPuse: "HDP 표시",
};

const findings = {
  vehicle_default_mismatch: ["아이오닉 9 기본값과 다릅니다.", "도구의 차량 선택에서 아이오닉 9을 다시 선택해 주세요."],
  adas_setting_mismatch: ["저장값이 ADAS 기본값과 다릅니다."],
  adas_scc_on_stock_bus: ["ADAS 연결을 확인해 주세요.", "SCC 신호가 순정 연결에서 사용하는 버스 1에서 감지됐습니다."],
  camera_scc_mismatch: ["가감속 신호 설정을 확인해 주세요.", "카메라 쪽 버스에서 SCC 신호가 감지됐습니다."],
  bus_off: ["CAN 통신이 끊겼습니다.", "정차 후 연결 상태를 확인하고 다시 점검해 주세요."],
  link_health_fault: ["CAN 통신 상태를 확인해 주세요.", "정차 후 연결 상태를 확인하고 다시 점검해 주세요."],
  health_relayFault: ["릴레이 이상이 감지됐습니다.", "정차 후 기기 연결을 확인해 주세요."],
  panda_transport_warning: ["일부 차량 신호 수신이 불안정합니다."],
  insufficient_capture: ["판단에 필요한 신호가 부족합니다.", "차량이 정차한 상태에서 다시 점검해 주세요."],
  adas_install_validation_required: ["ADAS 연결 확인이 더 필요합니다."],
  vehicle_unrecognized: ["차량 확인 중"],
  preview_only: ["수신 상태만 표시합니다."],
  corner235_missing_on_acan: ["예상한 버스에서 코너 레이더 신호가 부족합니다."],
  heartbeat_lost: ["기기와의 통신이 끊겼습니다.", "정차 후 기기 연결을 확인해 주세요."],
  safety_mismatch: ["차량과 기기의 안전 설정이 일치하지 않습니다."],
  transport_loss: ["일부 차량 신호를 받지 못했습니다."],
  scc_missing: ["가감속 신호를 확인하지 못했습니다."],
  scc_ambiguous: ["가감속 신호가 여러 버스에서 감지됐습니다."],
  hda2_mismatch: ["고속도로 주행 보조 세대 설정을 확인해 주세요."],
  speed_policy_mismatch: ["ADAS 연결의 가감속 제어 설정을 확인해 주세요."],
  radar_policy_mismatch: ["ADAS 연결의 앞차 감지 설정을 확인해 주세요."],
  corner_radar: ["코너 레이더 수신 상태를 확인해 주세요."],
  ccnc_inputs: ["CCNC 계기판 신호를 확인했습니다."],
};

const weak = ["판단에 필요한 신호가 부족합니다.", "차량이 정차한 상태에서 다시 점검해 주세요."];
const recheck = "점검 결과가 만료되었거나 차량·설정 상태가 바뀌었습니다. 정차 후 다시 점검해 주세요.";
const severity = { critical: "심각", warning: "주의", info: "정보" };
const activeStates = new Set(["waiting", "running"]);
const values = { healthy: "정상", degraded: "일부 신호 누락", fault: "통신 이상", incomplete: "일부 신호 누락" };
const aliases = {
  scc_on_camera_bus: "camera_scc_mismatch",
  health_busOff: "bus_off",
  health_heartbeatLost: "heartbeat_lost",
  health_safetyMismatch: "safety_mismatch",
  health_safety_mismatch: "safety_mismatch",
  scc_placement_ambiguous: "scc_ambiguous",
};

function findingCopy(finding, result) {
  const code = aliases[finding.code] || finding.code;
  if (code === "bus_off" && result.health?.busOffDelta?.[2] > 0) {
    return ["카메라 쪽 CAN 통신이 끊겼습니다.", findings.bus_off[1]];
  }
  return findings[code] || (labels[finding.param] ? [labels[finding.param]] : ["차량 신호 확인 필요"]);
}

function resultFindings(result) {
  return Array.isArray(result.findings)
    ? result.findings.filter(finding => finding && typeof finding.code === "string"
      && typeof finding.severity === "string" && (finding.param == null || typeof finding.param === "string"))
    : [];
}

export function resultSummary({ state, result, stale, reason }) {
  if (state === "running") return ["차량 신호 확인 중", "약 10초 걸립니다."];
  if (state === "waiting" && reason === "panda_unavailable") {
    return ["점검 기기 연결을 기다리는 중", "기기 연결을 확인해 주세요."];
  }
  if (state === "waiting" && reason === "waiting_for_can") {
    return ["차량 신호를 기다리는 중", "시동을 켜고 기어를 P에 두세요."];
  }
  if (state === "waiting" && reason === "harness_connection_suspected") {
    return ["기기 연결을 확인해 주세요.", "연결을 확인할 때까지 차량 신호를 기다립니다."];
  }
  if (state === "waiting" || reason === "ignition_off") {
    return ["시동을 켜 주세요.", "정확한 확인을 위해 기어를 P에 두고 점검해 주세요."];
  }
  if (state === "stale" || stale) return ["이전 점검 결과", recheck];
  if (result) {
    const rows = resultFindings(result);
    const fault = rows.find((row) => row.severity === "critical" && row.code !== "link_health_fault")
      || rows.find((row) => row.severity === "critical");
    if (fault) return findingCopy(fault, result);
    if (result.context?.recognition !== "recognized") {
      return ["차량 확인 중", "수신된 신호를 먼저 표시합니다. 차량을 인식한 뒤 다시 점검해 주세요."];
    }
    if (result.capture?.motion !== "parked") {
      return ["수신 상태만 표시합니다.", "권장값은 정차 후 다시 점검해 주세요."];
    }
    const mismatch = rows.find((row) => ["warning", "critical"].includes(row.severity));
    if (mismatch) return findingCopy(mismatch, result);
    if (result.health?.status === "healthy" && ["match", "matched", "ok"].includes(result.status)) {
      return ["ADAS 연결과 설정이 일치합니다.", "차량 신호를 정상적으로 받았습니다."];
    }
    return weak;
  }
  if (state === "unavailable" || reason === "panda_unavailable") {
    return ["점검 기기에 연결할 수 없습니다.", "기기 연결을 확인하고 다시 점검해 주세요."];
  }
  if (state === "incomplete") return weak;
  return ["점검할 준비가 되었습니다.", "시동을 켜고 기어를 P에 두면 연결 상태를 확인할 수 있습니다."];
}

export function canApply({ result, state, stale, eligible }, finding) {
  return !!result && !stale && !activeStates.has(state) && state !== "unavailable"
    && result.capture?.motion === "parked" && result.capture?.ignition === "on"
    && result.context?.recognition === "recognized" && result.health?.status === "healthy"
    && finding.action === "apply" && Number.isInteger(finding.recommended) && eligible?.includes(finding.param);
}

export function applyPayload(token) {
  return { operation: "link_check_apply", token };
}

function node(tag, text, className) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (className) el.className = className;
  return el;
}

function entry(list, label, text) {
  const row = node("div");
  row.append(node("dt", label), node("dd", text));
  list.append(row);
}

function buses(numbers) {
  if (!Array.isArray(numbers)) return "확인할 수 없음";
  return numbers.length ? numbers.map((num) => `버스 ${num}`).join(", ") : "감지되지 않음";
}

function inventory(counts, total) {
  return counts && Object.entries(counts).map(([bus, count]) => `버스 ${bus} ${count}/${total}`).join(", ");
}

function valueLabel(name, value) {
  if (name === "HyundaiCameraSCC") return `모드 ${value}`;
  return String(value);
}

export function confirmationText(finding, result) {
  const { param, current, recommended } = finding;
  const change = `${labels[param]}: ${valueLabel(param, current)} → ${valueLabel(param, recommended)}`;
  const effect = param === "HyundaiCameraSCC"
    ? "openpilot이 가감속을 제어하는 설정이며, 다음 차량 설정 초기화 때 적용됩니다."
    : "조향 또는 가감속 동작에 영향을 줄 수 있습니다. 다음 차량 설정 초기화 때 적용됩니다.";
  const reason = findingCopy(finding, result)[1] || "점검에서 확인한 ADAS 연결에 맞는 값입니다.";
  return `${change} ${reason} ${effect}`;
}

async function request(path, body) {
  const options = body === undefined ? { cache: "no-store" } : {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw Object.assign(new Error(data.error || "기기 응답을 확인할 수 없습니다."), { response: true });
  return data;
}

function init() {
  const byId = (id) => document.getElementById(id);
  const start = byId("start"), progress = byId("progress"), notice = byId("notice");
  const results = byId("results"), dialog = byId("confirm-dialog"), confirm = byId("confirm");
  const detail = byId("confirm-detail"), error = byId("confirm-error"), age = byId("result-age");
  let status = { state: "unavailable" }, token = null, preparing = false, submitting = false;
  let launching = false, fetching = false, renderKey = "";

  function renderResults() {
    const { result } = status;
    const key = JSON.stringify([result?.resultId, status.stale, status.state, status.eligible]);
    if (key === renderKey) return;
    const expanded = new Set(Array.from(results.querySelectorAll("details[open]"), detail => detail.id));
    results.replaceChildren();
    results.hidden = !result;
    if (!result) {
      renderKey = key;
      return;
    }

    const health = result.health || {};
    const healthText = values[health.status] || "확인 필요";
    results.append(node("h2", "점검 결과"));
    const overview = node("dl");
    entry(overview, "통신 상태", healthText);
    entry(overview, "SCC 수신", buses(result.evidence?.sccControlBuses));
    results.append(overview);

    const list = node("ul", null, "findings");
    const [summaryTitle, summaryDescription] = resultSummary(status);
    for (const finding of resultFindings(result)) {
      const [title, description] = findingCopy(finding, result);
      const row = node("li"), heading = node("h3");
      const badge = node("span", severity[finding.severity] ?? severity.info, "severity");
      badge.dataset.level = finding.severity;
      const shortTitle = title === summaryTitle ? (labels[finding.param] || (finding.severity === "critical" ? "통신 상태" : "연결 상태")) : title;
      heading.append(badge, document.createTextNode(shortTitle));
      row.append(heading);
      if (description && description !== summaryDescription) row.append(node("p", description));
      if (labels[finding.param] && Number.isInteger(finding.current) && Number.isInteger(finding.recommended)) {
        const comparison = node("dl");
        entry(comparison, "저장값", valueLabel(finding.param, finding.current));
        entry(comparison, "권장값", valueLabel(finding.param, finding.recommended));
        row.append(comparison);
        if (canApply(status, finding)) {
          const button = node("button", "권장값 적용");
          button.type = "button";
          button.setAttribute("aria-label", `${labels[finding.param]} 권장값 적용`);
          const actions = node("div", null, "actions");
          actions.append(button);
          row.append(actions);
          button.addEventListener("click", () => prepare(finding, result));
        } else {
          row.append(node("p", "정차 후 다시 점검하면 적용 가능 여부를 확인할 수 있습니다.", "secondary"));
        }
      }
      if (["reselect_vehicle", "use_preset"].includes(finding.action) && labels[finding.param]) {
        const baseline = result.evidence?.details?.preset?.values?.[finding.param];
        if (Number.isInteger(finding.current) && Number.isInteger(baseline)) {
          const comparison = node("dl");
          entry(comparison, `${labels[finding.param]} 저장값`, valueLabel(finding.param, finding.current));
          entry(comparison, "기본값", valueLabel(finding.param, baseline));
          row.append(comparison);
        }
      }
      if (finding.action === "use_preset") row.append(node("p", "도구의 차량 선택에서 ADAS 연결 설정을 확인해 주세요."));
      list.append(row);
    }
    if (list.childElementCount) results.append(list);

    const preset = result.evidence?.details?.preset;
    if (preset?.selectedConnection === "adas" && preset.values) {
      const guide = node("details");
      guide.id = "preset-guide";
      guide.open = expanded.has(guide.id);
      guide.append(node("summary", "ADAS 기본값 안내"));
      const rows = node("dl");
      for (const [name, value] of Object.entries(preset.values)) {
        if (labels[name] && Number.isInteger(value)) entry(rows, labels[name], valueLabel(name, value));
      }
      guide.append(node("p", "ADAS 연결의 참고 값입니다. 수신 상태를 토대로 설정과 비교해 주세요."), rows);
      results.append(guide);
    }

    const evidence = node("details");
    evidence.id = "signal-details";
    evidence.open = expanded.has(evidence.id);
    evidence.append(node("summary", "수신 신호와 저장 설정"));
    const evidenceRows = node("dl");
    const obs = result.evidence || {};
    entry(evidenceRows, "SCC 관측 버스", buses(obs.sccControlBuses));
    if (result.context?.selectedConnection === "adas") entry(evidenceRows, "ADAS 예상 SCC", "버스 2 (카메라)");
    entry(evidenceRows, "코너 레이더", inventory(obs.corner235ByBus, 20) || "확인할 수 없음");
    entry(evidenceRows, "전방 레이더", inventory(obs.front3a5ByBus, 32) || "확인할 수 없음");
    entry(evidenceRows, "CCNC 0x161 / 0x162", `${buses(obs.ccnc161Buses)} / ${buses(obs.ccnc162Buses)}`);
    const capture = result.capture || {};
    if (Number.isInteger(capture.validCanEvents) && Number.isInteger(capture.validPandaSamples)) {
      entry(evidenceRows, "유효 수신 횟수", `CAN ${capture.validCanEvents} / 기기 ${capture.validPandaSamples}`);
    }
    for (const [bus, cadence] of Object.entries(obs.sccCadenceByBus || {})) {
      if (Number.isFinite(cadence?.maxGapMs)) entry(evidenceRows, `SCC 버스 ${bus} 최대 간격`, `${cadence.maxGapMs} ms`);
    }
    for (const [key, val] of Object.entries(result.context?.settings || {})) {
      if (labels[key] && Number.isInteger(val)) entry(evidenceRows, `${labels[key]} 저장값`, valueLabel(key, val));
    }
    if (typeof result.context?.activeCameraScc === "boolean") {
      entry(evidenceRows, "현재 카메라 SCC 사용", result.context.activeCameraScc ? "사용 중" : "미사용");
    }
    evidence.append(evidenceRows);
    results.append(evidence);
    renderKey = key;
  }

  function render() {
    const [title, description] = resultSummary(status);
    for (const [id, text] of [["status-title", title], ["status-detail", description || ""]]) {
      if (byId(id).textContent !== text) byId(id).textContent = text;
    }
    const seconds = Math.max(0, Math.ceil((Number(status.retryAfterMs) || 0) / 1000));
    start.disabled = launching || activeStates.has(status.state) || seconds > 0;
    start.textContent = status.result || ["stale", "incomplete"].includes(status.state) ? "다시 점검" : "점검 시작";
    byId("cooldown").textContent = seconds && !activeStates.has(status.state) ? `${seconds}초 후 다시 점검` : "";
    progress.hidden = status.state !== "running";
    progress.value = Math.max(0, Math.min(100, Number(status.progress) || 0));
    const stamp = status.result?.capturedAtUnixMs;
    age.hidden = !Number.isFinite(stamp) || activeStates.has(status.state);
    if (!age.hidden) {
      const mins = Math.max(0, Math.floor((Date.now() - stamp) / 60000));
      const text = mins ? `최근 점검 · ${mins}분 전` : "최근 점검 · 방금";
      if (age.textContent !== text) age.textContent = text;
    }
    renderResults();
  }

  async function refresh() {
    if (fetching || launching || document.hidden) return;
    fetching = true;
    try {
      status = await request("/api/link_check");
    } catch {
      status = { ...status, state: "unavailable", eligible: [] };
    } finally {
      fetching = false;
      render();
    }
  }

  async function prepare(finding, result) {
    if (preparing || dialog.open) return;
    preparing = true;
    notice.textContent = "";
    try {
      const reply = await request("/api/link_check/prepare", {
        resultId: result.resultId, name: finding.param, expectedOld: finding.current,
      });
      if (reply.value !== finding.recommended || typeof reply.token !== "string") throw new Error();
      token = reply.token;
      detail.textContent = confirmationText(finding, result);
      error.textContent = "";
      dialog.showModal();
    } catch (err) {
      notice.textContent = err.response ? err.message : "권장값을 확인할 수 없습니다.";
      void refresh();
    } finally {
      preparing = false;
    }
  }

  dialog.addEventListener("cancel", (event) => { if (submitting) event.preventDefault(); });
  dialog.addEventListener("close", () => {
    const cancelled = token;
    token = null;
    if (cancelled) void request("/api/link_check/cancel", { token: cancelled }).catch(() => {});
  });
  confirm.addEventListener("click", async () => {
    if (!token || submitting) return;
    submitting = true;
    confirm.disabled = true;
    dialog.querySelector('[value="cancel"]').disabled = true;
    error.textContent = "";
    try {
      const saved = await request("/api/param_set", applyPayload(token));
      token = null;
      dialog.close();
      notice.textContent = saved.historySaved
        ? "설정을 저장했습니다. 다음 차량 설정 초기화 때 적용됩니다."
        : "설정은 저장했지만 변경 이력을 기록하지 못했습니다.";
      void refresh();
    } catch (err) {
      if (err.response) {
        token = null;
        dialog.close();
        notice.textContent = err.message;
        void refresh();
      } else {
        error.textContent = "응답을 받지 못했습니다. 적용을 다시 누르면 저장 결과를 확인할 수 있습니다.";
      }
    } finally {
      submitting = false;
      confirm.disabled = false;
      dialog.querySelector('[value="cancel"]').disabled = false;
    }
  });

  start.addEventListener("click", async () => {
    if (launching) return;
    launching = true;
    start.disabled = true;
    notice.textContent = "";
    try {
      const response = await request("/api/link_check/request", {});
      if (response.ok !== true) throw new Error();
      status = { ...status, ...response, eligible: [] };
    } catch {
      notice.textContent = "점검을 요청할 수 없습니다. 기기 연결을 확인해 주세요.";
    } finally {
      launching = false;
      render();
      void refresh();
    }
  });
  document.addEventListener("visibilitychange", refresh);
  void refresh();
  setInterval(refresh, 1000);
}

if (typeof document !== "undefined") init();
