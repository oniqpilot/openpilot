"use strict";

/* 인트로 문구
 *
 * 웹 UI 언어는 한국어와 영어를 지원한다 (web_settings.py: WEB_LANGUAGES).
 * 줄바꿈(\n)은 언어마다 자연스러운 지점에 직접 넣는다.
 *
 * 설명은 한 줄로 끝낸다. 선택 화면에서 문단을 읽게 하지 않는다 —
 * 각 선택지가 답해야 하는 건 두 가지뿐이다: 하네스가 어디에 붙었나,
 * 가감속은 누가 하나.
 *
 * 예외는 legalBody 하나다. 이건 훑는 글이 아니라 읽는 글이라
 * 문단 배열로 둔다 (한 문자열에 \n\n 을 넣지 않는다 — 구조가 곧 문단). */

globalThis.CarrotIntroI18n = {
  ko: {
    restore: "기존 설정 불러오기",
    back: "뒤로",
    preview: "미리보기 · 저장되지 않음",
    previewClose: "닫기",

    carTitle: "어떤 차를 타세요?",
    carBackToList: "제조사 다시 고르기",
    carHint: "제조사를 고르면 모델을 보여 드려요.",
    carEmpty: "차 목록을 불러오지 못했어요. 기기 연결을 확인하고 다시 시도해 주세요.",
    carRetry: "다시 시도",

    hdaTitle: "고속도로 주행 보조 세대",
    hda1: "HDA1",
    hda1d: "대부분의 CAN 차량",
    hda2: "HDA2",
    hda2d: "CAN-FD 차량",

    ctrlTitle: "하네스 연결 위치",
    ctrlSub: "하네스를 어디에 연결했나요?",

    p1: "ADAS 연결",
    p1d: "하네스를 ADAS(레이더) 쪽에 연결",
    p2: "카메라 연결",
    p2d: "하네스를 전방 카메라 쪽에 연결",
    connectionPending: "준비 중",
    adasDefaults: "아이오닉 9 기본 설정",
    defaultsEditable: "적용 후 설정에서 바꿀 수 있어요.",
    preset_HyundaiCameraSCC_1: "가감속 신호: 카메라 버스의 순정 신호 사용 (모드 1)",
    preset_CanfdHDA2_1: "고속도로 주행 보조 세대: HDA2",
    preset_SpeedFromPCM_0: "가감속 제어: 오닉파일럿",
    preset_EnableRadarTracks_0: "앞차 감지: 순정 SCC 레이더, 신호가 없으면 카메라",

    legalTitle: "법적 고지",
    legalBody: [
      "대한민국 자동차관리법 개정안에 따라, 본 소프트웨어를 실제 차량에 장착하거나 주행에 사용하는 것은 법률에 위배될 수 있습니다.",
      "이 저장소에 있는 모든 소프트웨어는 연구, 실험, 시뮬레이션 목적으로만 제공됩니다.",
      "개발자는 본 소프트웨어의 실제 사용으로 인해 발생하는 모든 법적 책임을 지지 않습니다.",
    ],
    legalAck: "확인했습니다",

    outTitle: "준비됐어요",
    outSub: "궁금한 점은 언제든 도움말에서 찾아보세요.",
    start: "시작하기",
    previewDone: "미리보기 닫기",

    rsTitle: "설정 불러오기",
    rsSub: "이전 기기의 백업에서 그대로.",
    rsFile: "백업 파일 선택",
    rsFiled: "params_backup.json",
    rsDone: "설정을 가져왔어요.",
  },

  en: {
    restore: "Restore my settings",
    back: "Back",
    preview: "Preview · Not saved",
    previewClose: "Close",

    carTitle: "What car do you drive?",
    carBackToList: "Choose another manufacturer",
    carHint: "Choose a manufacturer to see its models.",
    carEmpty: "Could not load the car list. Check your device connection and try again.",
    carRetry: "Try again",

    hdaTitle: "Highway Driving Assist generation",
    hda1: "HDA1",
    hda1d: "Most CAN cars",
    hda2: "HDA2",
    hda2d: "CAN-FD cars",

    ctrlTitle: "Harness connection",
    ctrlSub: "Where is your harness connected?",

    p1: "ADAS connection",
    p1d: "Harness connected at the ADAS (radar) module",
    p2: "Camera connection",
    p2d: "Harness connected at the front camera",
    connectionPending: "Coming soon",
    adasDefaults: "Ioniq 9 defaults",
    defaultsEditable: "You can change these later in Settings.",
    preset_HyundaiCameraSCC_1: "Cruise signal: stock signal on the camera bus (mode 1)",
    preset_CanfdHDA2_1: "Highway Driving Assist generation: HDA2",
    preset_SpeedFromPCM_0: "Acceleration and braking: ONIQPILOT",
    preset_EnableRadarTracks_0: "Lead vehicle detection: stock SCC radar with camera fallback",

    legalTitle: "Legal notice",
    legalBody: [
      "Under the amended Motor Vehicle Management Act of the Republic of Korea, installing this software in an actual vehicle or using it while driving may violate the law.",
      "All software in this repository is provided for research, experimentation, and simulation purposes only.",
      "The developers accept no legal liability whatsoever arising from actual use of this software.",
    ],
    legalAck: "I understand",

    outTitle: "You're all set",
    outSub: "You can find answers in Help.",
    start: "Start",
    previewDone: "Close preview",

    rsTitle: "Restore settings",
    rsSub: "Straight from a previous device.",
    rsFile: "Choose backup file",
    rsFiled: "params_backup.json",
    rsDone: "Settings restored.",
  },

};

/* 0단계에서 순환하며 보여주고, 그대로 선택지가 되는 목록 */
globalThis.CarrotIntroLangs = [
  ["en", "English", "Welcome!"],
  ["ko", "한국어",  "오셨군요!"],
];

/* 브라우저 언어 감지 → 기본값. 못 알아보면 영어.
 * navigator.languages 를 순서대로 훑어 처음 맞는 것을 쓴다.
 *   ko, ko-KR        → ko
 *   그 외             → en  */
globalThis.detectCarrotIntroLang = function detectCarrotIntroLang() {
  const supported = new Set(CarrotIntroLangs.map(([code]) => code));
  const tags = [
    ...(Array.isArray(navigator.languages) ? navigator.languages : []),
    navigator.language || "",
  ];
  for (const tag of tags) {
    const base = String(tag).toLowerCase().split("-")[0];
    if (supported.has(base)) return base;
  }
  return "en";
};
