# 크루즈·차간 상세 설정 연구 참고

이 문서는 오프라인 로그 분석·리플레이·시뮬레이션을 위한 소스 참고 자료입니다. 각 실험에서 소스 리비전, 입력 데이터, 기대 상태와 테스트 결과를 함께 기록합니다.

## 관련 설정 키

- `AChangeCostStarting`
- `CarrotCruiseAtcDecel`
- `CarrotCruiseDecel`
- `CruiseCoastingPercent`
- `CruiseEcoControl`
- `CruiseGapLevels`
- `CruiseMaxVals0`
- `CruiseMaxVals1`
- `CruiseMaxVals2`
- `CruiseMaxVals3`
- `CruiseMaxVals4`
- `CruiseMaxVals5`
- `CruiseMaxVals6`
- `DynamicTFollowLC`
- `LeadAccelResponse`
- `LeadAccelResponseTF1`
- `LeadAccelResponseTF4`
- `LongActuatorDelay`
- `LongTuningKf`
- `LongTuningKiV`
- `LongTuningKpV`
- `MyDrivingMode`
- `MyDrivingModeAuto`
- `SmoothStop`
- `SpeedTFFactor`
- `StopDistanceCarrot`
- `StoppingAccel`
- `TFollowDecelBoost`
- `TFollowGap1`
- `TFollowGap2`
- `TFollowGap3`
- `TFollowGap4`
- `VEgoStopping`

설정의 기본값·범위·단위는 [설정 카탈로그](../../../openpilot/selfdrive/carrot_settings.json)에 정의되어 있습니다. 기록된 메시지나 합성 입력으로 구현과 테스트의 상태 전이를 비교합니다.
