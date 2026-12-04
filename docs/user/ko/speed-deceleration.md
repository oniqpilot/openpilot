# 속도·감속 상세 설정 연구 참고

이 문서는 오프라인 로그 분석·리플레이·시뮬레이션을 위한 소스 참고 자료입니다. 각 실험에서 소스 리비전, 입력 데이터, 기대 상태와 테스트 결과를 함께 기록합니다.

## 관련 설정 키

- `ApplyModelSpeed`
- `AutoCurveSpeedFactor`
- `AutoCurveSpeedLowerLimit`
- `AutoNaviCountDownMode`
- `AutoNaviRearCameraHoldDistance`
- `AutoNaviSpeedBumpEndDistance`
- `AutoNaviSpeedBumpSpeed`
- `AutoNaviSpeedBumpTime`
- `AutoNaviSpeedCtrlEnd`
- `AutoNaviSpeedCtrlMode`
- `AutoNaviSpeedDecelRate`
- `AutoNaviSpeedSafetyFactor`
- `AutoRoadSpeedAdjust`
- `AutoRoadSpeedLimitOffset`
- `AutoSpeedUptoRoadSpeedLimit`
- `AutoTurnControl`
- `CruiseSpeed1`
- `MapTurnSpeedFactor`
- `MyDrivingMode`
- `StopDistanceCarrot`
- `TrafficLightDetectMode`
- `TrafficStopDistanceAdjust`
- `TurnSpeedControlMode`
- `VehicleNaviCanControl`
- `VehicleNaviCurveControl`
- `VehicleNaviCurveCtrlEnd`
- `VehicleNaviCurveMppControl`
- `VehicleNaviCurveSpeedFactor`
- `VehicleNaviDecelCancel`
- `VehicleNaviDecelCancelBox`
- `VehicleNaviDecelCancelBump`
- `VehicleNaviDecelCancelEarlyWarning`
- `VehicleNaviDecelCancelMobileZone`
- `VehicleNaviDecelCancelUnknown`
- `VehicleNaviJunctionAssist`
- `VehicleNaviRampCurveControl`
- `VehicleNaviSchoolZoneControl`
- `VehicleNaviSectionAvgControl`
- `VehicleSpeedCameraControlMode`
- `VehicleSpeedCameraDistanceTime`

설정의 기본값·범위·단위는 [설정 카탈로그](../../../openpilot/selfdrive/carrot_settings.json)에 정의되어 있습니다. 기록된 메시지나 합성 입력으로 구현과 테스트의 상태 전이를 비교합니다.
