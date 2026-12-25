# 신호등 알림 목소리

이 폴더의 소리 네 개는 사람이 녹음한 것이 아니라 **AI 음성 모델이 만든 것**이다. (These recordings are machine generated.)

| 파일 | 말 |
|---|---|
| `green.wav` | 직진 초록불 |
| `arrow.wav` | 좌회전 화살표 |
| `both.wav` | 직진, 좌회전 초록불 |
| `red.wav` | 빨간불 |

- 모델: Supertonic 2 (Supertone Inc.), `huggingface.co/Supertone/supertonic-2` 의 75e6727618a02f323c720cba9478152d4bc16ca4, 기본 목소리 F1.
  16 단계, 속도 1.05, 시드 0. 앞뒤 무음을 자르고 48 kHz 모노 16 비트로 바꿨다(2026-12-25).
- 크기: 네 개 모두 앞차 출발 알림음(`lead_depart.wav`)과 같게 맞췄다(가장 큰 0.2 초, A 가중 -17.8 dB). 경고음은 모두 이보다 크다.
- 코드 허락: MIT, `github.com/supertone-inc/supertonic/blob/main/LICENSE` (Copyright (c) 2025 Supertone Inc.).
- 모델 허락: OpenRAIL-M, `huggingface.co/Supertone/supertonic-2/blob/main/LICENSE`. 전문은 `LICENSE-supertonic-2.txt`(쓰면 안 되는 용도는 부록 A). 만든 소리에 대한 6 조:
  "The Output You Generate. Except as set forth herein, Licensor claims no rights in the Output You generate using the Model. You are
  accountable for the Output you generate and its subsequent uses. No use of the output can contravene any provision as stated in the License."
- 지킬 것: 같은 허락의 부록 A (e). 기계가 만든 것임을 밝힌다. 그래서 이 문서와 설정 설명에 적어 둔다.
- 모델과 코드는 이 저장소에 넣지 않았다.
