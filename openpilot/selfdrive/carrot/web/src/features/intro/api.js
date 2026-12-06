"use strict";

/* 인트로 API
 *
 * 인트로가 백엔드를 부르는 유일한 자리. step 파일은 fetch 를 직접 하지 않는다.
 *
 *   POST /api/web_settings          features/web_settings.py   (언어)
 *   POST /api/params_restore        features/params.py:107     (백업 복원, multipart)
 *   POST /api/intro/apply_preset    features/intro/routes.py   (프리셋 일괄 적용)
 *   POST /api/intro/complete        features/intro/routes.py   (완료 기록)
 *
 * 차량 목록은 기존 ensureCarsLoaded()의 CARS 캐시를 공유한다.
 * 차량 선택은 연결 설정 전에 저장한다.
 */

globalThis.CarrotIntroApi = (() => {
  const isPreview = () => CarrotIntro.ctx.preview === true;
  const previewResult = (action) => Promise.resolve({ ok: true, preview: true, action });

  async function postJson(url, body) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) throw new Error(j.error || `HTTP ${r.status}`);
    return j;
  }

  /* 웹 UI 언어. web_settings 는 /data/carrot/state/web_settings.json 에 저장되어
     git reset 에도 살아남는다. */
  const setLanguage = (lang) => isPreview()
    ? previewResult("set_language")
    : postJson("/api/web_settings", { web_language: lang });

  function publishSelection(car, applied, source) {
    for (const [name, value] of Object.entries(applied)) {
      window.dispatchEvent(new CustomEvent("carrot:paramchange", { detail: { name, value, source } }));
    }
    applyCurrentCarLabel(stripMaker(car, car.split(" ", 1)[0]));
  }

  async function selectCar(car) {
    if (isPreview()) return previewResult("select_car");
    const source = CarrotIntro.ctx.carOnly ? "web_ui" : "intro";
    const result = await postJson("/api/param_set", { name: "CarSelected3", value: car, source });
    publishSelection(car, { CarSelected3: car, ...result.applied }, source);
    return result;
  }

  async function applyPreset(preset) {
    if (isPreview()) return previewResult("apply_preset");
    const { car, hda } = CarrotIntro.ctx;
    const result = await postJson("/api/intro/apply_preset", {
      preset, car, ...(hda == null ? {} : { hda }),
    });
    publishSelection(car, result.applied || {}, "intro");
    return result;
  }

  const complete = (reason) => isPreview()
    ? previewResult("complete")
    : postJson("/api/intro/complete", { reason: reason || "user_finished" });

  /* 백업 파일 복원: multipart.
     QR 경로(/api/params_restore_preview + _json)는 인트로에서 쓰지 않는다 —
     파일 하나로 충분하고 카메라 권한·스캔 UI 는 인트로 첫 화면이 감당할
     무게가 아니다. 두 API 는 서버에 그대로 있으니 Tools 의 QR 복원은 영향 없다. */
  async function restoreFile(file) {
    if (isPreview()) return previewResult("restore_file");
    const fd = new FormData();
    fd.append("file", file, file.name || "params_backup.json");
    const r = await fetch("/api/params_restore", { method: "POST", body: fd });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) throw new Error(j.error || `HTTP ${r.status}`);
    return j;
  }

  return { isPreview, setLanguage, selectCar, applyPreset, complete, restoreFile };
})();
