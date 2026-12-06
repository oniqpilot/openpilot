CarrotIntro.linkCheckOffer = ({ carOnly = false } = {}) => carOnly ? `
  <p class="intro-sub">재부팅 후 도구 메뉴에서 연결 점검을 시작할 수 있습니다.</p>
  <button class="intro-cta" type="button" data-car-done>재부팅 확인</button>` : `
  <p class="intro-sub">ADAS 연결 설정을 저장했습니다. 시동을 켜고 기어를 P에 두면 연결 상태를 점검할 수 있습니다.</p>
  <a class="intro-cta" href="/link-check.html">연결 상태 확인</a>
  <button class="intro-ghost" type="button" data-car-done>나중에</button>`;

CarrotIntro.register({
  id: "linkCheckOffer",
  render(el) {
    el.innerHTML = `
      <h2 class="intro-title">연결 상태를 확인할까요?</h2>
      ${CarrotIntro.linkCheckOffer()}`;
    el.querySelector("[data-car-done]").addEventListener("click", CarrotIntroShell.finish);
    return { onBack: () => true };
  },
});
