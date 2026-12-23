# Phone road stream

## Privacy boundary

The home-screen shortcut opens the pairing QR. Pairing alone does not enable video.
Video defaults off and stays enabled until switched off. The comma Hioniq page and the paired app can turn
it on offroad or turn it off at any time while the bridge is enabled. The active session rebuilds on the next
status tick (normally one second) after either change. The app reconnects its WebSocket on the same Wi-Fi.

Protocol v2 advertises `roadVideoSetting.v1`. Send a WebSocket text message
`{"type":"setRoadVideo","value":1}` (use integer `0` to turn it off). The bridge replies
`{"type":"roadVideoAck","ok":true,"value":1}`. If rejected, `ok` is false and `value` is the stored value.
An authenticated protocol-v2 client must explicitly request `Hioniq-Road: 1` for the server to advertise
`road.v1` and start sending binary road packets. The bridge forwards **the full 526 × 330 front-camera
image before masking**. This is a low-resolution H.264 stream, including non-road content such as
pedestrians, plates and surroundings. It is not an anonymized road crop. All encoded frames (normally
20 Hz) are needed for decoding. The phone decodes the stream and applies the road mask to 5 Hz observations.
An opted-in client can see the original frames, including frames without a valid pose. The existing
The stream goes out on the encrypted link only (`link_identity.py`), never on the plain one of 1.0.25.

## Isolation and recovery

Road acquisition is read-only. A camera IPC, decode, invalid measurement shape or projection dependency
failure resets only the road tracker. The original scene subscription and text delivery stay active.
The reader retains its subscriptions, fences off camera EOFs through the failure time, and clears queued
road traffic on the event loop. Callbacks and pending socket writes recheck freshness. Already written
bytes cannot be recalled. The stream waits for a fresh keyframe, and the next valid pose starts a new epoch.

The hioniq_bridge logger reports at most one road reset warning per reader per 60 seconds with a fixed
reason category and suppressed count. It does not include image data, metadata, credentials, exception
text or tracebacks. Each client has a 128 KiB/s budget and a queue of at most 12 packets or 256 KiB.

## Road speed limit settings

An authenticated WebSocket advertising `speedLimitSetting.v1` supports
`{"type":"getSpeedLimit"}` and `{"type":"setSpeedLimit","follow":true,"offsetKph":-5}`.
The offset must be an integer from -30 to +30. The bridge replies with the stored values,
for example `{"type":"speedLimitAck","ok":true,"follow":true,"offsetKph":-5}`.
Rejected writes return `ok:false` and the stored values. Settings can be saved offroad
or onroad and the planner reads them at the start of the next drive.

## Driving personality setting

An authenticated WebSocket advertising `personalitySetting.v1` supports
`{"type":"getPersonality"}` and `{"type":"setPersonality","value":2}`.
Replies contain `{"type":"personalityAck","ok":true,"stored":2}`.
Values are integers 0 (aggressive), 1 (standard), and 2 (relaxed).
Unknown fields and other value types are rejected. Writes require HioniqFrame
and are allowed onroad, using the same LongitudinalPersonality param as the wheel
button. The reply reads the stored param after writing. Clients can poll the getter
to follow changes from the wheel or comma settings. Invalid stored values yield
`ok:false,stored:null`. The scene personality remains live selfdrive telemetry.
