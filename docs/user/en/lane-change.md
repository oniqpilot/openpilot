# Understanding Lane Changes research reference

This page documents source inputs for offline log analysis, replay, and simulation. Record the source revision, input fixtures, expected states, and test results with each experiment.

## Related setting keys

- `AutoBlinkerControl`
- `AutoTurnControl`
- `AutoTurnControlRightLaneChange`
- `BlinkerLatchedTurn`
- `CustomSteerDeltaDownLC`
- `CustomSteerDeltaUpLC`
- `DynamicTFollowLC`
- `LaneChangeBsd`
- `LaneChangeDelay`
- `LaneChangeLeverWait`
- `LaneChangeNeedTorque`
- `LaneLineCheck`
- `LatSmoothSec`
- `ManualLaneChangeIndicator`
- `ManualTurnIndicator`
- `ModelDesireIndicator`
- `ModelPathIndicator`
- `OnnxBsdEnabled`
- `OnnxBsdIntervalMs`
- `OnnxBsdSmoothingMs`
- `OnnxBsdThreshold`
- `OnnxLaneIntervalMs`
- `OnnxLaneThreshold`
- `ShareData`
- `SteerActuatorDelay`

Defaults, ranges, and units are defined in the [settings catalog](../../../openpilot/selfdrive/carrot_settings.json). Compare implementation state transitions with recorded or synthetic messages in the relevant tests.
