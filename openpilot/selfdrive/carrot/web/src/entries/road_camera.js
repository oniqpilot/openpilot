import { roadCameraProof } from "../features/road_camera_pairing.js";

const canvas = document.getElementById("frame");
const context = canvas.getContext("2d");
const status = document.getElementById("status");
const placeholder = document.getElementById("placeholder");
const toggle = document.getElementById("toggle");
const cameraMode = document.getElementById("camera-mode");
const cameraLabel = document.getElementById("camera-label");
const mainLegend = document.getElementById("main-legend");
const wideNotice = document.getElementById("wide-notice");
const unrecognizedNotice = document.getElementById("unrecognized-notice");
const parkInstruction = document.getElementById("park-instruction");
const parkNote = document.getElementById("park-note");
const pin = document.getElementById("pin");
const readyMessage = "기기에서 ‘웹 앞 카메라 허용’을 켠 뒤 표시된 PIN 4자리를 입력하세요.";
let socket = null;
let guide = null;
let generation = 0;
let decoding = false;
let lastFrameAt = 0;
let frameRevision = 0;
let camera = "road";
let switching = false;
let unavailable = false;

function showCamera(name) {
  camera = name;
  const wide = camera === "wide";
  cameraMode.setAttribute("aria-pressed", String(wide));
  cameraLabel.hidden = wide;
  mainLegend.hidden = wide;
  wideNotice.hidden = !wide;
}

function clearFrame(message) {
  frameRevision += 1;
  context.clearRect(0, 0, canvas.width, canvas.height);
  placeholder.hidden = false;
  placeholder.textContent = message;
  status.textContent = message;
}

function stop(message) {
  generation += 1;
  const previous = socket;
  socket = null;
  if (previous) previous.close();
  toggle.textContent = "영상 시작";
  cameraMode.disabled = true;
  switching = false;
  unavailable = false;
  showCamera("road");
  pin.disabled = false;
  toggle.disabled = document.hidden;
  clearFrame(message);
}

function line(x1, y1, x2, y2, color) {
  context.beginPath();
  context.moveTo(x1, y1);
  context.lineTo(x2, y2);
  context.strokeStyle = "#000c";
  context.lineWidth = 4;
  context.stroke();
  context.strokeStyle = color;
  context.lineWidth = 2;
  context.stroke();
}

function drawGuide() {
  if (!guide) return;
  const { width, height } = canvas;
  if (camera === "wide") {
    line(width / 2, 7, width / 2, height - 7, "#fff");
    return;
  }
  context.fillStyle = "#ffe07024";
  context.fillRect(0, guide.top * height, width, (guide.bottom - guide.top) * height);
  line(width / 2, 7, width / 2, height - 7, "#fff");
  line(0, guide.target * height, width, guide.target * height, "#ffe070");
  context.strokeStyle = "#ffe070";
  context.lineWidth = 6;
  for (const x of [5, width - 24]) {
    context.beginPath();
    context.moveTo(x, guide.target * height);
    context.lineTo(x + 19, guide.target * height);
    context.stroke();
  }
  if (guide.horizon) line(0, guide.horizon[0] * height, width, guide.horizon[1] * height, "#6eebff");
}

function start() {
  if (document.hidden || socket) return;
  if (!/^[0-9]{4}$/.test(pin.value)) {
    clearFrame("기기에 표시된 PIN 4자리를 입력하세요.");
    pin.focus();
    return;
  }
  unrecognizedNotice.hidden = true;
  parkInstruction.hidden = false;
  parkNote.hidden = false;
  guide = null;
  const current = ++generation;
  let sessionPin = pin.value;
  let challengeUsed = false;
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/road-camera`, ["road-camera-v2"]);
  socket = ws;
  pin.value = "";
  ws.binaryType = "blob";
  lastFrameAt = performance.now();
  clearFrame("카메라 연결 중…");
  toggle.textContent = "영상 중지";
  pin.disabled = true;
  ws.onmessage = async ({ data }) => {
    if (current !== generation) return;
    if (typeof data === "string") {
      let message;
      try {
        message = JSON.parse(data);
      } catch {
        stop("인증 응답을 확인할 수 없습니다. 기기의 PIN을 확인하고 다시 시작하세요.");
        return;
      }
      if (message.type === "challenge") {
        if (challengeUsed || !/^[0-9a-f]{64}$/.test(message.nonce)) {
          stop("인증 응답을 확인할 수 없습니다. 기기의 PIN을 확인하고 다시 시작하세요.");
          return;
        }
        challengeUsed = true;
        const proof = roadCameraProof(sessionPin, message.nonce);
        sessionPin = "";
        ws.send(JSON.stringify({ type: "proof", proof }));
      }
      if (typeof message.unrecognized === "boolean") {
        unrecognizedNotice.hidden = !message.unrecognized;
        parkInstruction.hidden = message.unrecognized;
        parkNote.hidden = message.unrecognized;
      }
      if (message.type === "guide" && message.camera === camera) guide = message;
      if (message.type === "status") {
        if (message.state === "connecting" && ["road", "wide"].includes(message.camera)) {
          showCamera(message.camera);
          guide = null;
          switching = false;
          unavailable = false;
          lastFrameAt = performance.now();
          cameraMode.disabled = false;
        }
        if (message.state === "unavailable") unavailable = true;
        clearFrame(message.message);
      }
      return;
    }
    if (decoding || switching || unavailable) return;
    decoding = true;
    const revision = frameRevision;
    try {
      const bitmap = await createImageBitmap(data);
      if (current === generation && revision === frameRevision) {
        canvas.width = bitmap.width;
        canvas.height = bitmap.height;
        document.getElementById("camera").style.aspectRatio = `${bitmap.width} / ${bitmap.height}`;
        context.drawImage(bitmap, 0, 0);
        drawGuide();
        lastFrameAt = performance.now();
        placeholder.hidden = true;
        status.textContent = camera === "wide" ? "실시간 광각 영상" : "실시간 영상 · 정차 상태에서 조정하세요";
      }
      bitmap.close();
    } catch {
      if (current === generation && revision === frameRevision) stop("영상을 표시할 수 없습니다. 다시 시작해 주세요.");
    } finally {
      decoding = false;
    }
  };
  ws.onclose = () => {
    sessionPin = "";
    if (current === generation) stop(placeholder.hidden ? "연결이 종료되었습니다. 기기의 웹 앞 카메라 허용과 PIN을 확인하고 다시 시작해 주세요." : status.textContent);
  };
  ws.onerror = () => {
    sessionPin = "";
    if (current === generation) stop("연결할 수 없습니다. 기기의 웹 앞 카메라 허용과 PIN을 확인하세요. PIN을 5회 틀리면 기기에서 다시 허용해야 합니다.");
  };
}

function toggleStream() {
  if (socket) stop("영상이 중지되었습니다.");
  else start();
}
cameraMode.addEventListener("click", () => {
  if (!socket || cameraMode.disabled) return;
  switching = true;
  cameraMode.disabled = true;
  unavailable = false;
  lastFrameAt = performance.now();
  clearFrame("카메라 전환 중…");
  socket.send(JSON.stringify({ type: "switch", camera: camera === "wide" ? "road" : "wide" }));
});
toggle.addEventListener("click", toggleStream);
pin.addEventListener("keydown", event => {
  if (event.key === "Enter") {
    event.preventDefault();
    toggleStream();
  }
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) stop("화면을 벗어나 영상이 중지되었습니다. PIN을 확인하고 영상을 시작하세요.");
  else toggle.disabled = false;
});
window.addEventListener("pagehide", () => stop("영상이 중지되었습니다."));
setInterval(() => {
  if (socket && !unavailable && performance.now() - lastFrameAt > 5000) stop("영상 수신이 지연되어 중지되었습니다. 다시 시작해 주세요.");
}, 1000);
stop(readyMessage);
