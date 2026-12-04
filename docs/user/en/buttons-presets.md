# Button and Speed-Preset Settings research reference

This page documents source inputs for offline log analysis, replay, and simulation. Record the source revision, input fixtures, expected states, and test results with each experiment.

## Related setting keys

- `AutoNaviSpeedSafetyFactor`
- `AutoRoadSpeedLimitOffset`
- `CancelButtonMode`
- `CruiseButtonLongDelay`
- `CruiseButtonMode`
- `CruiseButtonTest1`
- `CruiseButtonTest2`
- `CruiseButtonTest3`
- `CruiseSpeed1`
- `CruiseSpeed2`
- `CruiseSpeed3`
- `CruiseSpeed4`
- `CruiseSpeed5`
- `CruiseSpeedUnit`
- `CruiseSpeedUnitBasic`
- `LfaButtonMode`
- `MyDrivingMode`
- `PaddleMode`
- `SpeedFromPCM`

Defaults, ranges, and units are defined in the [settings catalog](../../../openpilot/selfdrive/carrot_settings.json). Compare implementation state transitions with recorded or synthetic messages in the relevant tests.
