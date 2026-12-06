"use strict";

/* 2단계 — 차량 선택 (제조사 → 모델)
 *
 * 기존 웹의 차량 선택과 같은 코드를 쓴다. 복제본이 아니다.
 * car.js 는 index.html 에서 인트로보다 먼저 로드되므로 아래를 그대로 쓴다:
 *
 *   ensureCarsLoaded()      car.js:355 — /api/cars 를 받아 CARS 전역에 채운다.
 *                           인트로가 미리 받아두면 나중에 사용자가 차량 페이지를
 *                           열 때도 이미 캐시돼 있다 (같은 CARS 를 공유).
 *   CARS                    shared/utils.js:7 — { ok, sources, makers }
 *   stripMaker(full, mk)    car.js:476 — "Hyundai Sonata 2020" → "Sonata 2020"
 *   applyCurrentCarLabel()  car.js:38 — 앱의 차량 라벨과 localStorage 캐시 갱신
 *   setParam()              shared/api.js:10 — carrot:paramchange 이벤트까지 발행
 *   escapeHtml()            shared/utils.js:35
 *
 * onSelectCar()(car.js:484)는 쓰지 않는다. 그건 차량 피커 전용이라 확인
 * 대화상자를 띄우고 곧바로 재부팅을 묻는다. 인트로는 재부팅을 마지막에
 * 한 번만 다룬다. 대신 그 함수가 하는 param 쓰기와 라벨 갱신은 같은
 * 함수로 그대로 수행한다.
 *
 * 목록 형식은 features/cars.py 가 주는 그대로다:
 *   { "Hyundai": ["Hyundai Elantra 2017-18", ...], "Kia": [...], ... }
 * 제조사 = 이름의 첫 토큰. 연식이 범위인 항목("2023-2024")도 그대로 나온다.
 *
 * 차량 저장 후 연결 방식을 선택한다. HDA 설정은 연결 방식 다음에 안내한다. */

/* 0단계에서 불러 미리 받아둔다. 사용자가 언어를 고르는 동안 끝나므로
   2단계 진입 때 목록이 뒤늦게 채워지며 튀지 않는다. */
globalThis.prefetchCarrotIntroCars = () => {
  try {
    return Promise.resolve(ensureCarsLoaded()).catch(() => {});
  } catch (_) {
    return Promise.resolve();
  }
};

CarrotIntro.register({
  id: "carPrompt",
  render(el) {
    el.innerHTML = `
      ${CarrotIntroIcons.car}
      <h2 class="intro-title">차량을 선택하세요</h2>
      <p class="intro-sub">차량을 선택해 연결 설정을 시작하세요.</p>
      <button class="intro-cta" type="button" data-select-car>차량 선택</button>
      <button class="intro-ghost" type="button" data-select-later>나중에</button>
      ${CarrotIntro.ctx.offerSetup ? '<button class="intro-ghost" type="button" data-full-setup>처음 설정 시작</button>' : ""}`;
    el.querySelector("[data-select-car]").addEventListener("click", () => CarrotIntroShell.goTo("car"));
    el.querySelector("[data-select-later]").addEventListener("click", CarrotIntroShell.finish);
    el.querySelector("[data-full-setup]")?.addEventListener("click", CarrotIntroShell.startFullSetup);
  },
});

CarrotIntro.register({
  id: "carSaved",
  render(el) {
    el.innerHTML = `
      ${CarrotIntroIcons.car}
      <h2 class="intro-title">차량을 저장했어요</h2>
      <p class="intro-sub">${escapeHtml(CarrotIntro.ctx.car)}</p>
      <p class="intro-sub">기기를 재부팅하면 선택한 차량이 적용됩니다.</p>
      <button class="intro-cta" type="button" data-car-done>확인</button>`;
    el.querySelector("[data-car-done]").addEventListener("click", CarrotIntroShell.finish);
  },
});

CarrotIntro.register({
  id: "car",
  file: "step2_car.js",
  flow: true,

  render(el) {
    const { t, ctx, isHkg } = CarrotIntro;

    /* 뼈대는 한 번만 만든다. 이후 제목 텍스트와 목록 내용만 바꾼다 —
       목록이 도착했다고 아이콘·제목까지 다시 그리면 진입 애니메이션 중에
       화면이 통째로 갈아끼워져 튄다. */
    el.innerHTML = `
      ${CarrotIntroIcons.car}
      <h2 class="intro-title" data-title>${t("carTitle")}</h2>
      <p class="intro-sub" data-maker-hint>${t("carHint")}</p>
      <div class="intro-list intro-list--makers" data-list></div>`;

    const title = el.querySelector("[data-title]");
    const hint = el.querySelector("[data-maker-hint]");
    const list = el.querySelector("[data-list]");

    let mode = "makers";   // "makers" | "models"
    let alive = true;

    const makersOf = () => (CARS && CARS.makers) || {};

    function drawMakers() {
      mode = "makers";
      el.querySelector(".intro-error")?.remove();
      title.textContent = t("carTitle");
      hint.hidden = false;
      list.classList.add("intro-list--makers");

      const makers = makersOf();
      const names = Object.keys(makers).sort((a, b) => a.localeCompare(b));
      if (!names.length) {
        drawError();
        return;
      }

      if (names.length === 1) { drawModels(names[0]); return; }

      list.innerHTML = names.map((mk) => `
        <button class="intro-opt" type="button" data-maker="${escapeHtml(mk)}">
          <span>${escapeHtml(mk)}</span>
          <span class="intro-list__count">${(makers[mk] || []).length}</span>
        </button>`).join("");

      list.querySelectorAll("[data-maker]").forEach((opt) => {
        opt.addEventListener("click", () => drawModels(opt.dataset.maker));
      });
      list.scrollTop = 0;
    }

    function drawModels(mk) {
      mode = "models";
      const multipleMakers = Object.keys(makersOf()).length > 1;
      title.textContent = multipleMakers ? mk : t("carTitle");
      hint.hidden = true;
      list.classList.remove("intro-list--makers");

      /* 목록 첫 줄에 되돌아가는 행을 둔다. 상단 "이전" 은 화면 구석에
         고정이라 목록을 스크롤하고 있으면 손가락이 닿지 않는다. */
      const models = makersOf()[mk] || [];
      list.innerHTML = (multipleMakers ? `
        <button class="intro-opt intro-opt--up" type="button" data-up>
          ${t("carBackToList")}
        </button>` : "") + models.map((full) => `
        <button class="intro-opt" type="button" data-car="${escapeHtml(full)}">
          <span>${escapeHtml(full === "Hyundai Ioniq 9" && ctx.lang === "ko" ? "아이오닉 9" : stripMaker(full, mk))}</span>
        </button>`).join("");

      list.querySelector("[data-up]")?.addEventListener("click", drawMakers);

      list.querySelectorAll("[data-car]").forEach((opt) => {
        opt.addEventListener("click", async () => {
          const full = opt.dataset.car;
          const buttons = list.querySelectorAll("button");
          if (ctx.savingCar) return;
          ctx.savingCar = true;
          buttons.forEach((button) => { button.disabled = true; });
          el.querySelector(".intro-error")?.remove();
          try {
            await CarrotIntroApi.setCar(full, stripMaker(full, mk));
          } catch (error) {
            if (alive) {
              const selectionRejected = error.status === 400 || error.status === 409;
              CarrotIntroShell.error(ctx.carOnly && !selectionRejected
                ? "차량을 저장하지 못했어요. 기기 연결을 확인하고 다시 시도해 주세요."
                : error.message);
              buttons.forEach((button) => { button.disabled = false; });
            }
            return;
          } finally {
            ctx.savingCar = false;
          }
          if (!alive) return;
          ctx.car = full;
          ctx.maker = mk;
          if (!isHkg()) ctx.hda = null;
          CarrotIntroShell.pick(opt, "control");
        });
      });
      list.scrollTop = 0;
    }

    function drawError() {
      list.classList.remove("intro-list--makers");
      list.innerHTML = `
        <div class="intro-empty" role="status">${t("carEmpty")}</div>
        <button class="intro-opt" type="button" data-retry>${t("carRetry")}</button>`;
      list.querySelector("[data-retry]").addEventListener("click", loadMakers, { once: true });
    }

    async function loadMakers(event) {
      if (event) event.currentTarget.disabled = true;
      try {
        await ensureCarsLoaded();
        if (alive) drawMakers();
      } catch {
        if (alive) drawError();
      }
    }

    loadMakers();

    return {
      cleanup: () => { alive = false; },

      /* 모델 목록에서는 제조사 목록으로 돌아간다.
         true 를 돌려주면 셸이 단계 이동을 하지 않는다. */
      onBack: () => {
        if (ctx.savingCar) return true;
        if (mode === "models" && Object.keys(makersOf()).length > 1) { drawMakers(); return true; }
        return false;
      },
    };
  },
});
