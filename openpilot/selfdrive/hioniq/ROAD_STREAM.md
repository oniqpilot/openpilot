# Phone road stream

## Privacy boundary

The home-screen shortcut opens the pairing QR. Pairing alone does not enable video.
Before driving, the device owner must separately enable **Video · unencrypted** on the Hioniq page.
The permission defaults off and clears on manager start, on return to offroad or when the bridge is turned off.
Revoking video while the bridge is running closes the active session on its next status tick (normally one second).
The paired phone can reconnect for the ordinary display without video.
An authenticated protocol-v2 client must explicitly request `Hioniq-Road: 1` for the server to advertise
`road.v1` and start sending binary road packets. The bridge forwards **the full 526 × 330 front-camera
image before masking**. This is a low-resolution H.264 stream, including non-road content such as
pedestrians, plates and surroundings. It is not an anonymized road crop. All encoded frames (normally
20 Hz) are needed for decoding. The phone decodes the stream and applies the road mask to 5 Hz observations.
An opted-in client can see the original frames, including frames without a valid pose. The existing
WebSocket authenticates with a token and does not encrypt the link. Use only on a trusted network.

## Isolation and recovery

Road acquisition is read-only. A camera IPC, decode, invalid measurement shape or projection dependency
failure resets only the road tracker. The original scene subscription and text delivery stay active.
The reader retains its subscriptions, fences off camera EOFs through the failure time, and clears queued
road traffic on the event loop. Callbacks and pending socket writes recheck freshness. Already written
bytes cannot be recalled. The stream waits for a fresh keyframe, and the next valid pose starts a new epoch.

The hioniq_bridge logger reports at most one road reset warning per reader per 60 seconds with a fixed
reason category and suppressed count. It does not include image data, metadata, credentials, exception
text or tracebacks. Each client has a 128 KiB/s budget and a queue of at most 12 packets or 256 KiB.
