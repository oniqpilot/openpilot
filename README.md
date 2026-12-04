# ONIQPILOT · 오닉파일럿

ONIQPILOT is for **research and simulation only** and is derived from openpilot and CarrotPilot. This repository provides source code for offline log analysis, replay, protocol experiments, and user-interface development.

이 저장소의 소프트웨어와 문서는 연구·실험·시뮬레이션 목적으로만 제공합니다. 차량에 장착하거나 실제 도로 주행에 사용하기 위한 배포 안내는 제공하지 않습니다.

The release source is maintained in the release branch of [oniqpilot/openpilot](https://github.com/oniqpilot/openpilot).

## Disclaimer / 면책 고지

### English

ONIQPILOT is provided solely for research, offline log analysis, and simulation. The software lacks safety certification, vehicle type approval (homologation), and approval for use on public roads or for commercial deployment.

The software is provided **"AS IS"**, without warranty of any kind, express or implied, under the [MIT License](LICENSE). Users are solely responsible for complying with local vehicle modification and road traffic laws.

ONIQPILOT is an independent open-source project. It has no affiliation with, endorsement from, or sponsorship by Hyundai Motor Company, IONIQ, comma.ai, or CarrotPilot.

### 한국어

오닉파일럿은 연구, 오프라인 로그 분석 및 시뮬레이션 목적으로만 제공합니다. 이 소프트웨어는 안전 인증이나 차량 형식승인을 받지 않았으며, 공도에서의 사용이나 상업적 배포에 대한 승인도 받지 않았습니다.

이 소프트웨어는 [MIT 라이선스](LICENSE)에 따라 명시적이거나 묵시적인 어떠한 보증도 없이 **있는 그대로(AS IS)** 제공됩니다. 차량 개조 및 도로교통에 관한 현지 법규를 준수할 책임은 전적으로 사용자에게 있습니다.

오닉파일럿은 독립적인 오픈소스 프로젝트입니다. 현대자동차(Hyundai Motor Company), IONIQ, comma.ai 및 CarrotPilot과 제휴 관계가 없으며, 이들로부터 공식 지지나 후원을 받지 않습니다.

## UI & Brand Preview / 화면 미리보기

The web console previews use sample settings in a local research session.

웹 콘솔 화면은 로컬 연구 환경에서 예시 설정으로 촬영했습니다.

| Desktop / 데스크톱 | Mobile / 모바일 |
| --- | --- |
| <img src="docs/assets/oniqpilot/web-console-desktop.png" alt="ONIQPILOT Web Console settings on a desktop display" width="720"> | <img src="docs/assets/oniqpilot/web-console-mobile.png" alt="휴대폰의 오닉파일럿 웹 콘솔 도구 화면" width="220"> |

| Pixel Horizon | Startup spinner / 시작 화면 |
| --- | --- |
| <img src="docs/assets/oniqpilot/pixel-horizon.png" alt="Pixel Horizon symbol with Korean and English ONIQPILOT wordmarks" width="600"> | <img src="docs/assets/oniqpilot/pixel-horizon-spinner.gif" alt="Pixel Horizon startup animation with cobalt lights sweeping outward" width="180"> |

## Development

Use the repository's Python, Node, replay, and simulation tests to evaluate changes locally. Recorded telemetry and synthetic inputs support reproducible experiments. Test results describe the tested inputs and environment.

- [Developer documentation](docs/DEVELOPMENT.md)
- [Source build and simulation](docs/index.md)
- [Release preparation](release/README.md)

## Attribution and license

ONIQPILOT includes work from CarrotPilot, [openpilot](https://github.com/commaai/openpilot), comma.ai, and their contributors. The original copyright notices and [MIT license](LICENSE) are preserved. Components with separate licenses retain their own notices.

The project name and Pixel Horizon mark identify ONIQPILOT. Other product and organization names belong to their respective owners.
