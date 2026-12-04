# Tesla Vehicle Integration research reference

This page documents source inputs for offline log analysis, replay, and simulation. Record the source revision, input fixtures, expected states, and test results with each experiment.

## Related setting keys

- `AlwaysLateral`
- `OnnxBsdEnabled`
- `ShareData`
- `TeslaAutoSpeedLimit`
- `TeslaAutoTurnSignals`
- `TeslaCanTrafficStop`
- `TeslaManualLaneSignals`
- `TeslaModelDesireSignals`
- `TeslaModelPathSignals`

Defaults, ranges, and units are defined in the [settings catalog](../../../openpilot/selfdrive/carrot_settings.json). Compare implementation state transitions with recorded or synthetic messages in the relevant tests.
