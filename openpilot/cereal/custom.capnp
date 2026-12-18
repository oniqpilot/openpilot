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

  features @3 :UInt16;      # OniqLongPack feature bits in effect this drive (oniq/long/flags.py)
  drivingMode @4 :UInt8;    # 1 eco, 2 safe, 3 normal, 4 high (Carrot DrivingMode)
  capActive @5 :Bool;       # the lowest cap is below vCruise and its candidate is in the plan
  capSource @6 :Text;       # vision, camera, section, bump, school, ramp, curve; empty when no cap is active
  vCap @7 :Float32;         # m/s, the active cap (0 when none)
  aCap @8 :Float32;         # m/s^2, the cap's accel candidate (0 when none)
  vCruise @9 :Float32;      # m/s, the cruise speed the caps were compared with
  aMax @10 :Float32;        # m/s^2, the accel ceiling (0 when the accel profile is off)
  visionKph @11 :Float32;   # vision curve speed, km/h (250 no curve; 0 feature off)
  naviKph @12 :Float32;     # lowest factory-navi target, km/h (250 none; 0 feature off)
  naviSource @13 :Text;     # its source: camera, section, bump, school, ramp, curve; empty none
}

# oniq: car body signals for the hioniq app (oniq/body). Reserved slot 6; only the owning tab extends this struct.
struct HioniqBody @0xf98d843bfd7004a3 {
  version @0 :UInt8;
  enabled @1 :Bool;
  ts @2 :UInt64;  # monotonic ns when produced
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
