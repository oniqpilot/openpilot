<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/oniqpilot/lockup-en-dark.svg">
    <img src="docs/assets/oniqpilot/lockup-en-light.svg" width="400" alt="ONIQPILOT · 오닉파일럿">
  </picture>

  <p><strong>오닉파일럿</strong> · openpilot 기반 차량 소프트웨어 연구 프로젝트</p>
  <p>
    <a href="https://github.com/commaai/openpilot"><img alt="Based on openpilot" src="https://img.shields.io/badge/based_on-openpilot-3B82F6?style=flat-square"></a>
    <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/license-MIT-2563EB?style=flat-square"></a>
    <img alt="Research only" src="https://img.shields.io/badge/use-research_only-475569?style=flat-square">
  </p>
  <p><a href="#preview">화면 미리보기</a> · <a href="docs/index.md">개발 문서</a> · <a href="https://github.com/oniqpilot/openpilot/releases">릴리스</a> · <a href="#notice">면책 고지</a></p>
</div>

주행 로그를 재생하고 차량 신호를 분석하며, 운전자에게 필요한 정보를 화면에 어떻게 보여줄지 실험합니다.

ONIQPILOT is an independent open-source project based on openpilot and CarrotPilot for offline log analysis, replay, and UI research.

> 연구·시뮬레이션 전용입니다. 차량 장착이나 공도 주행을 위한 배포 안내는 제공하지 않습니다.

<a id="preview"></a>
## 화면 미리보기

| 시작 화면 · 품질 검사 | 시작 화면 · 준비 완료 |
| --- | --- |
| <img src="docs/assets/oniqpilot/lit.png" alt="품질 검사 중인 Pixel Horizon 시작 화면" width="536"> | <img src="docs/assets/oniqpilot/boot-lit.png" alt="준비 완료 상태의 Pixel Horizon 시작 화면" width="536"> |

새 시작 화면은 개발 환경에서 렌더링한 장면입니다. 아래 웹 콘솔은 이전 버전의 예시 설정입니다.

| Desktop / 데스크톱 | Mobile / 모바일 |
| --- | --- |
| <img src="docs/assets/oniqpilot/web-console-desktop.png" alt="ONIQPILOT Web Console settings on a desktop display" width="720"> | <img src="docs/assets/oniqpilot/web-console-mobile.png" alt="휴대폰의 오닉파일럿 웹 콘솔 도구 화면" width="220"> |

## 버전 규칙

앞 두 자리는 실제 기반으로 삼은 openpilot 버전을 따르고, 마지막 자리는 해당 기반에서 오닉파일럿을 배포할 때마다 1부터 차례로 올립니다.

## Development

Use the repository's Python, replay, and simulation tests to evaluate changes locally. Recorded telemetry and synthetic inputs support reproducible experiments. Test results describe the tested inputs and environment.

- [Source build and simulation](docs/index.md)

<a id="notice"></a>
## Disclaimer / 면책 고지

### English

ONIQPILOT is provided solely for research, offline log analysis, and simulation. The software lacks safety certification, vehicle type approval (homologation), and approval for use on public roads or for commercial deployment.

The software is provided **"AS IS"**, without warranty of any kind, express or implied, under the [MIT License](LICENSE). Users are solely responsible for complying with local vehicle modification and road traffic laws.

ONIQPILOT is an independent open-source project. It has no affiliation with, endorsement from, or sponsorship by Hyundai Motor Company, IONIQ, comma.ai, or CarrotPilot.

### 한국어

오닉파일럿은 연구, 오프라인 로그 분석 및 시뮬레이션 목적으로만 제공합니다. 이 소프트웨어는 안전 인증이나 차량 형식승인을 받지 않았으며, 공도에서의 사용이나 상업적 배포에 대한 승인도 받지 않았습니다.

이 소프트웨어는 [MIT 라이선스](LICENSE)에 따라 명시적이거나 묵시적인 어떠한 보증도 없이 **있는 그대로(AS IS)** 제공됩니다. 차량 개조 및 도로교통에 관한 현지 법규를 준수할 책임은 전적으로 사용자에게 있습니다.

오닉파일럿은 독립적인 오픈소스 프로젝트입니다. 현대자동차(Hyundai Motor Company), IONIQ, comma.ai 및 CarrotPilot과 제휴 관계가 없으며, 이들로부터 공식 지지나 후원을 받지 않습니다.

[Upstream openpilot README](README.upstream.md)

## Attribution and license

ONIQPILOT includes work from CarrotPilot, [openpilot](https://github.com/commaai/openpilot), comma.ai, and their contributors. The original copyright notices and [MIT license](LICENSE) are preserved. Components with separate licenses retain their own notices.

The project name and Pixel Horizon mark identify ONIQPILOT. Other product and organization names belong to their respective owners.
