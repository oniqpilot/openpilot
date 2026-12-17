using Cxx = import "/include/c++.capnp";
$Cxx.namespace("cereal");

@0xb526ba661d550a59;

# custom.capnp: a home for empty structs reserved for custom forks
# These structs are guaranteed to remain reserved and empty in mainline
# cereal, so use these if you want custom events in your fork.

# DO rename the structs
# DON'T change the identifier (e.g. @0x81c2f05a394cf4af)

struct CustomReserved0 @0x81c2f05a394cf4af {
}

struct CustomReserved1 @0xaedffd8f31e7b55d {
}

struct CustomReserved2 @0xf35cc4560bbf6ec2 {
}

# oniq: lane-centre shadow estimator (openpilot/oniq/lanecenter). A measurement log only: nothing reads it to steer.
# Offsets in metres, + right of the lane centre; a trim is a path shift, + right.
struct LaneCenterShadow @0xda96579883444c35 {
  version @0 :UInt8;
  modelOffset @1 :Float32;     # this frame, model lane lines (NaN when not measurable)
  oemOffset @2 :Float32;       # this frame, front camera CAN 0x1B5 lines (NaN when missing or stale)
  eligible @3 :Bool;           # every gate passed this frame
  reason @4 :Reason;           # the first gate that failed (ok when eligible)
  window @5 :WindowResult;     # a 1 s window closed on this frame
  estimate @6 :Float32;        # learned persistent model offset
  estimateOem @7 :Float32;     # the camera offset over the same windows
  estimateStd @8 :Float32;     # standard error of estimate (NaN with no evidence)
  estimateValid @9 :Bool;      # enough windows, runs and a small enough error to act on later
  windows @10 :Float32;        # accepted 1 s windows behind estimate (decays with age)
  runs @11 :UInt32;            # separate stretches of road that contributed
  validSeconds @12 :Float32;
  proposedTrim @13 :Float32;   # what a later active mode would apply
  appliedTrim @14 :Float32;    # always 0 in shadow mode
  resets @15 :UInt32;          # calibration resets that wiped the estimate
  error @16 :Text;             # the exception that stopped this frame's step, empty when none

  enum Reason {
    ok @0;
    inactive @1;
    steering @2;
    signal @3;
    speed @4;
    calibration @5;
    stale @6;
    lines @7;
    width @8;
    curve @9;
    laneJump @10;
    oemMissing @11;
    oemInvalid @12;
    disagree @13;
    warmup @14;
    notFinite @15;
    gap @16;
    error @17;
  }

  enum WindowResult {
    none @0;
    accepted @1;
    unsteady @2;
    saturated @3;
  }
}

# oniq: stock navi receiver (oniq/navi). Reserved slot 4; only the owning tab extends this struct.
struct OniqNavi @0x80ae746ee2596b11 {
  version @0 :UInt8;
  enabled @1 :Bool;
  ts @2 :UInt64;  # monotonic ns when produced
}

# oniq: longitudinal plan pack (oniq/long). Reserved slot 5; only the owning tab extends this struct.
struct OniqLongPlan @0xa5cd762cd951a455 {
  version @0 :UInt8;
  enabled @1 :Bool;
  ts @2 :UInt64;  # monotonic ns when produced
}

# oniq: car body signals for the hioniq app (oniq/body). Reserved slot 6; only the owning tab extends this struct.
# Display only, decoded from raw ECAN frames by oniq/body/bodyd.py: nothing in control reads it. Every Tri is unknown
# unless decoded from a fresh frame of the expected bus and length. Fields 3-13 carry the 12.16 card body state (same
# values and rules, our own names); selfdrive/hioniq maps them to what the bridge reads.
struct HioniqBody @0xf98d843bfd7004a3 {
  version @0 :UInt8;
  enabled @1 :Bool;
  ts @2 :UInt64;  # monotonic ns when produced

  locked @3 :Tri;                 # 0x411: every door locked
  doorFrontLeft @4 :Tri;          # 0x411, open
  doorFrontRight @5 :Tri;
  doorRearLeft @6 :Tri;
  doorRearRight @7 :Tri;
  tailgate @8 :Tri;               # 0x3A6, open
  headlampLow @9 :Tri;            # 0x41A, on (also on with the high beam)
  headlampHigh @10 :Tri;
  windowFlagsKnown @11 :Bool;     # windowFlags below is decoded from a fresh frame
  windowFlags @12 :UInt8;         # 0x442: one bit per window not fully closed; 0x01 is the driver's, the others unmapped
  driverSeatSlide @13 :Float32 = -1;  # 0x388: driver seat fore/aft, 0 rearmost .. 1 foremost; -1 unknown
  brakeLamp @14 :Tri;             # 0x175 TCS BrakeLight == 1 or 0x412 STOP_LAMP (the 12.16 brakeLights lamp inputs)
  # Candidates from one parked session (2026-12-18, route 09): the 2-bit field moved with the button, the level meaning
  # is not verified (all read 1 at rest in E0). Raw value 0-3 while fresh, -1 unknown. Logged only; the app gets none.
  driverSeatHeatRaw @15 :Int8 = -1;     # 0x429 b5 bits 0-1
  driverSeatVentRaw @16 :Int8 = -1;     # 0x429 b5 bits 2-3
  passengerSeatHeatRaw @17 :Int8 = -1;  # 0x429 b3 bits 2-3
  steeringWheelHeatRaw @18 :Int8 = -1;  # 0x3F0 b3 bits 4-5 (32-byte frame, 1 Hz); weak: it also moved in a drive with no press

  enum Tri {
    unknown @0;
    no @1;
    yes @2;
  }
}

# oniq: hioniq app frame (selfdrive/hioniq). Reserved slot 7; only the owning tab extends this struct.
struct HioniqFrame @0xb86e6369214c01c8 {
  version @0 :UInt8;
  enabled @1 :Bool;
  ts @2 :UInt64;  # monotonic ns when produced
}

struct CustomReserved8 @0xf416ec09499d9d19 {
}

struct CustomReserved9 @0xa1680744031fdb2d {
}

struct CustomReserved10 @0xcb9fd56c7057593a {
}

struct CustomReserved11 @0xc2243c65e0340384 {
}

struct CustomReserved12 @0x9ccdc8676701b412 {
}

struct CustomReserved13 @0xcd96dafb67a082d0 {
}

struct CustomReserved14 @0xb057204d7deadf3f {
}

struct CustomReserved15 @0xbd443b539493bc68 {
}

struct CustomReserved16 @0xfc6241ed8877b611 {
}

struct CustomReserved17 @0xa30662f84033036c {
}

struct CustomReserved18 @0xc86a3d38d13eb3ef {
}

struct CustomReserved19 @0xa4f1eb3323f5f582 {
}
