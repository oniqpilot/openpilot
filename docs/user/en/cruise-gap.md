# Cruise and Following-Gap Settings research reference

This page documents source inputs for offline log analysis, replay, and simulation. Record the source revision, input fixtures, expected states, and test results with each experiment.

## Related setting keys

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

Defaults, ranges, and units are defined in the [settings catalog](../../../openpilot/selfdrive/carrot_settings.json). Compare implementation state transitions with recorded or synthetic messages in the relevant tests.
