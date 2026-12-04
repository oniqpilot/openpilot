# Speed and Deceleration Settings research reference

This page documents source inputs for offline log analysis, replay, and simulation. Record the source revision, input fixtures, expected states, and test results with each experiment.

## Related setting keys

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

Defaults, ranges, and units are defined in the [settings catalog](../../../openpilot/selfdrive/carrot_settings.json). Compare implementation state transitions with recorded or synthetic messages in the relevant tests.
