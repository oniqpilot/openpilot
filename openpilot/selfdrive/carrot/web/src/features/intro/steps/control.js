"use strict";

/* 연결 위치를 선택한다. /api/cars 는 선택 가능 여부와 아이오닉 9 기본값을
 * 제공한다. 실제 값은 서버의 presets.py 에서 관리하고 적용한다. */

CarrotIntro.register({
  id: "control",
  file: "step3_control.js",
  flow: true,

  render(el) {
    const { t, ctx, isHkg } = CarrotIntro;
    const enabled = CARS?.connectionPresets || {};
    const ioniq9Defaults = ctx.car === "Hyundai Ioniq 9" ? CARS?.ioniq9AdasDefaults : null;
    const options = [
      ["radar_long", "p1", "p1d"],
      ["camera_long", "p2", "p2d"],
    ];
    const selected = enabled[ctx.preset] ? ctx.preset : "radar_long";
    const defaults = ioniq9Defaults ? Object.entries(ioniq9Defaults).map(([name, value]) => {
      const key = `preset_${name}_${value}`;
      const description = t(key);
      return `<li>${escapeHtml(description === key ? `${name} ${value}` : description)}</li>`;
    }).join("") : "";

    el.innerHTML = `
      ${CarrotIntroIcons.ctrl}
      <h2 class="intro-title">${t("ctrlTitle")}</h2>
      <p class="intro-lead">${t("ctrlSub")}</p>
      <div class="intro-opts">
        ${options.map(([preset, label, detail]) => `
          <button class="intro-opt intro-opt--desc ${selected === preset ? "is-picked" : ""}"
                  type="button" data-preset="${preset}" aria-pressed="${selected === preset}"
                  ${enabled[preset] ? "" : "disabled"}>
            ${t(label)}${enabled[preset] ? "" : ` · ${t("connectionPending")}`}
            <span class="intro-opt__d">${t(detail)}</span>
          </button>`).join("")}
      </div>
      ${defaults ? `
        <div class="intro-connection-defaults">
          <b>${t("adasDefaults")}</b>
          <ul>${defaults}</ul>
          <span>${t("defaultsEditable")}</span>
        </div>` : ""}`;

    const buttons = el.querySelectorAll("[data-preset]");
    buttons.forEach((opt) => {
      if (opt.disabled) return;
      opt.addEventListener("click", async () => {
        if (ctx.savingCar) return;
        const preset = opt.dataset.preset;
        if (ctx.carOnly) {
          ctx.savingCar = true;
          buttons.forEach((button) => { button.disabled = true; });
          el.querySelector(".intro-error")?.remove();
          try {
            ctx.offerLinkCheck = (await CarrotIntroApi.applyPreset(preset))?.offerLinkCheck === true;
          } catch (error) {
            CarrotIntroShell.error(error.message);
            buttons.forEach((button) => { button.disabled = !enabled[button.dataset.preset]; });
            return;
          } finally {
            ctx.savingCar = false;
          }
          CarrotIntroShell.pick(opt, "carSaved");
          return;
        }

        /* 전체 설정에서는 마지막 단계에서 프리셋을 적용한다. */
        ctx.preset = preset;
        const hasHdaDefault = preset === "radar_long" && ioniq9Defaults?.CanfdHDA2 != null;
        CarrotIntroShell.pick(opt, isHkg() && !hasHdaDefault ? "hda" : "legal");
      });
    });
    return { onBack: () => ctx.savingCar };
  },
});
