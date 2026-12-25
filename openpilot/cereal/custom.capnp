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
# Receive only: decoded from the car's own navigation frames on raw `can`, published for display. Nothing drives
# control from it. Each part carries its own `valid`; a part that is not valid holds no value (absent is not zero).
# Distances are metres ahead of the car along the road, measured with navid's own odometer.
struct OniqNavi @0x80ae746ee2596b11 {
  version @0 :UInt8;
  enabled @1 :Bool;
  ts @2 :UInt64;  # monotonic ns when produced

  odometer @3 :Float32;       # m driven since navid started (vEgo integral, as 12.16 carstate totalDistance)
  error @4 :Text;             # the exception of a failed tick, empty when none
  hda @5 :Hda;                # 0x4A3 HDA_INFO, bus 0
  guidance @6 :Segment;       # 0x4B9 ADASIS segment, bus 0: is a destination route being guided
  nextTurn @7 :Turn;          # 12.16 / Carrot navi_turn.py: the next city left/right turn on the guided path
  clusterSign @8 :Sign;       # 0x1FA byte 4 >> 1, bus 0: the limit the cluster shows
  statusSign @9 :Sign;        # 0x380 byte 12, bus 1: the navi status limit
  camera @10 :Spot;           # nearest speed camera ahead (0x4BE profile 16, kinds 0-2)
  bump @11 :Spot;             # nearest speed bump ahead (0x4BE value 6)
  schoolZone @12 :Spot;       # nearest school zone start ahead (0x4BE value 9)
  curve @13 :Curve;           # nearest curve ahead (0x4BA PROSHORT profile 1)

  sectionKph @14 :UInt8;      # 0 outside an active average-speed section
  controlStamp @15 :UInt64;   # newest valid POSITION receipt in monotonic ns

  controlCamera @16 :Spot;    # guided path or corroborated unguided warning
  turnPreview @17 :TurnPreview;  # the next turn from 30 degrees up, distance corrected: display and log only (oniq/navi/turn_preview.py)

  struct Hda {
    valid @0 :Bool;           # a 0x4A3 frame in the last 2 s
    linkClass @1 :UInt8;      # road class: 0 and 5 ordinary roads, 1 freeway, 2 IC/JC ramp
    frwInfo @2 :UInt8;        # fork warning; 1-4 within about 500 m
    limitKph @3 :UInt8;       # SPEED_LIMIT as sent; 0 = none
    mapSource @4 :UInt8;      # 2 = a camera / enforcement window (reading unconfirmed)
    tunnel @5 :Bool;          # TunnelExist != 0
  }

  struct Segment {
    valid @0 :Bool;           # a 0x4B9 segment frame in the last 600 s
    state @1 :UInt8;          # 0 predicted path, 1 destination route, 2 reset, 3 invalid
    pathIndex @2 :UInt8;      # the path the car is on (states 0 and 1)
  }

  enum Direction {
    left @0;
    right @1;
  }

  struct Turn {
    valid @0 :Bool;
    direction @1 :Direction;
    distance @2 :Float32;     # m to the turn point; can go a little negative just after it
  }

  struct TurnPreview {
    valid @0 :Bool;
    direction @1 :Direction;
    distance @2 :Float32;     # m to the navigation's own zero, corrected
    rawDistance @3 :Float32;  # m to the place as announced
    angle @4 :Float32;        # degrees, + right
    announcedAt @5 :Float32;  # m ahead when the point first came
  }

  struct Sign {
    valid @0 :Bool;           # the frame is fresh and carries a limit
    kph @1 :UInt8;
  }

  struct Spot {
    valid @0 :Bool;
    distance @1 :Float32;     # m ahead, > 0
    kph @2 :UInt8;            # the posted speed for a camera (school zone 30); 0 for a bump
    kind @3 :UInt8;           # 0x4BE kind: camera 0-2, bump 6, school zone 9
    onPath @4 :Bool;          # announced on the path guidance says the car is on
  }

  struct Curve {
    valid @0 :Bool;
    distance @1 :Float32;     # m to the curve point
    curvature @2 :Float32;    # 1/m, + left
    refKph @3 :Float32;       # 12.16 reference speed for 1.9 m/s^2 lateral
    roadAllowed @4 :Bool;     # 12.16 used curves only on freeway and IC/JC (linkClass 1, 2)
  }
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
  headlampLow @9 :Tri;            # 0x41A b5 bit 0, on
  headlampHigh @10 :Tri;          # 0x41A b5 bit 2, on
  windowFlagsKnown @11 :Bool;     # windowFlags below is decoded from a fresh frame
  windowFlags @12 :UInt8;         # 0x442: one bit per window not fully closed; 0x01 driver, 0x04 / 0x10 / 0x40 FR / RL / RR (provisional)
  driverSeatSlide @13 :Float32 = -1;  # 0x388: driver seat fore/aft, 0 rearmost .. 1 foremost; -1 unknown
  brakeLamp @14 :Tri;             # 0x175 TCS BrakeLight == 1 or 0x412 STOP_LAMP (the 12.16 brakeLights lamp inputs)
  # Candidates from one parked session (2026-12-18, route 09): the 2-bit field moved with the button, the level meaning
  # is not verified (all read 1 at rest in E0). Raw value 0-3 while fresh, -1 unknown. Logged only; the app gets none.
  driverSeatHeatRaw @15 :Int8 = -1;     # 0x429 b5 bits 0-1
  driverSeatVentRaw @16 :Int8 = -1;     # 0x429 b5 bits 2-3
  passengerSeatHeatRaw @17 :Int8 = -1;  # 0x429 b3 bits 2-3
  steeringWheelHeatRaw @18 :Int8 = -1;  # 0x3F0 b3 bits 4-5 (32-byte frame, 1 Hz); weak: it also moved in a drive with no press
  headlampAuto @19 :Tri;          # 0x41A b5 bit 6: the lamp stalk on AUTO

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

# oniq: SPAS2 turn-lamp requests while driving (oniq/blinker). blinkerd publishes what each enabled trigger wants this
# model frame; card's owner (oniq/blinker/drive.py) alone decides the lamp, with the driver's lever and the bus gates.
# A feature that wants the lamp adds a source to blinkerd (oniq/blinker/triggers.py SOURCES) with its reason.
struct OniqBlinker @0xf416ec09499d9d19 {
  version @0 :UInt8;
  ts @1 :UInt64;              # monotonic ns when produced
  engaged @2 :Bool;           # carControl.enabled, the gate of every trigger
  wants @3 :List(Want);       # the triggers asking for a lamp now, after each one's hold; empty: no lamp wanted
  enabled @4 :List(Reason);   # the triggers switched on (Params)
  # trigger inputs as read this frame, for replay and tuning (nan when not available)
  avoidOffset @5 :Float32;    # m, planned path minus lane centre at 2 s, + right
  turnLeftProb @6 :Float32;   # modelV2.meta.desirePrediction turnLeft, max of the first two horizons
  turnRightProb @7 :Float32;
  naviDistance @8 :Float32;   # m to oniqNavi.nextTurn (nan when none)
  error @9 :Text;             # the exception of a failed frame, empty when none

  enum Side {
    left @0;
    right @1;
  }

  # reason codes: the triggers in this tree and the reserved ones later features use (PM 2026-12-18)
  enum Reason {
    laneChange @0;            # openpilot's lane change in progress (modelV2.meta.laneChangeState)
    turn @1;                  # the model predicts a turn (desirePrediction)
    avoid @2;                 # the planned path swerves within the lane (e.g. around a parked car)
    navi @3;                  # the factory navi's next turn is close (oniqNavi.nextTurn)
    autoLaneChange @4;        # reserved: system-initiated lane change
    overtake @5;              # reserved
    atc @6;                   # reserved: navi-driven automatic turn control
  }

  struct Want {
    side @0 :Side;
    reason @1 :Reason;
  }
}

# Ioniq 9 card -> modeld. Last veto per direction survives conflation and a return to neutral.
struct OniqLever @0xa1680744031fdb2d {
  sampleNs @0 :UInt64;
  cancelLeftNs @1 :UInt64;
  cancelRightNs @2 :UInt64;
  paintSampleNs @3 :UInt64;
  leftPaintColor @4 :UInt8;  # 0 unknown, 1 white, 2 yellow, 3 blue
  rightPaintColor @5 :UInt8;
  leftDashed @6 :Bool;       # the camera is sure of a colour and calls the line dashed, single or double
  heldLamp @7 :UInt8;        # 1 left, 2 right: the turn lamp card keeps flashing after the driver's one-touch, hidden from carState
}

# Ioniq 9 card -> selfdrived: tell the driver to steer (opendbc hyundai steer_watch.py), or disengage (oniq/main_off_engage.py).
# Nothing steers by it. The planner reads startPress.
struct OniqSteering @0xcb9fd56c7057593a {
  notSteering @0 :Bool;  # asked to steer, and the car isn't getting it
  cruiseLost @1 :Bool;  # engaged with the camera's MAIN off, and the car doesn't follow or shows a fault
  startPress @2 :UInt32;  # short RES presses at a standstill so far (oniq/start_button.py), for the planner
}

# Ioniq 9 card -> modeld: objects of the corner radars, for the lane-change gate (oniq/lanechange).
struct OniqSide @0xc2243c65e0340384 {
  sampleNs @0 :UInt64;  # the oldest of the 20 slots
  objects @1 :List(Object);

  struct Object {
    x @0 :Float32;     # m ahead, 0 alongside or behind
    y @1 :Float32;     # m to the left
    vRel @2 :Float32;  # m/s, positive when it drives away
  }
}

# modeld -> selfdrived: may a lane change start now (oniq/lanechange/side.py). For the screen; the gate itself is in modeld.
struct OniqLaneGate @0x9ccdc8676701b412 {
  leftBlocked @0 :Text;   # missing, blindspot, vehicle, standing; empty when clear
  rightBlocked @1 :Text;
  holdLane @2 :Bool;      # a started change was withdrawn: the driver must hold the lane
  blueLine @3 :Bool;      # the request does not start because of a blue line
  noLeftLane @4 :Bool;    # a lane change to the left was asked for, and there is no room for a lane there
  noRightLane @5 :Bool;
  waitSide @6 :UInt8;     # 1 left, 2 right: a blocked request is kept until there is a gap (OniqLaneChangeWait)
  makeRoom @7 :Bool;      # someone keeps pace with us in that lane: slowing down opens the gap
  askAgain @8 :Bool;      # that lane is clear, but only the driver may start the change
  pushIgnored @9 :Bool;    # nothing blocks the request, but a push on the wheel would not start it now
}

# oniq: gapviewd (oniq/closeup) -> planner: is the space up to the car ahead empty. Reserved slot 13
struct OniqGapView @0xcd96dafb67a082d0 {
  captureNs @0 :UInt64;     # monotonic ns, start of the frame
  count @1 :UInt32;         # results since start
  empty @2 :Bool;           # no person or two-wheeler up to the car ahead
  gap @3 :Float32;          # m, radar distance the picture was judged with
  kind @4 :Text;            # nearest box in the way: p person, b bicycle, m motorcycle; empty when none
  score @5 :Float32;
  distance @6 :Float32;     # m from the bumper, rough
  inferenceMs @7 :Float32;
  resting @8 :Bool;         # a break after the device was too slow or too hot; nothing else in this message counts
}

# oniq: oniq/place, run by lanecenterd, a log only: the car's own position (CAN 0x374, 1 Hz) and how it came through each crossing.
# Private: rlog only, never in the qlog or the app bridge. Offsets in metres, + right. Reserved slot 14
struct OniqPlace @0xb057204d7deadf3f {
  version @0 :UInt8;
  ts @1 :UInt64;            # monotonic ns when built
  available @2 :Bool;       # the car sends its position
  valid @3 :Bool;           # our checks passed, not a satellite fix flag
  latitude @4 :Float64;     # as sent: snapped to the map's road, about 0.85 s late
  longitude @5 :Float64;
  sampleNs @6 :UInt64;      # when that sample came in
  headingKnown @7 :Bool;
  heading @8 :Float32;      # rad, clockwise from north, from the last two samples
  sinceSample @9 :Float32;  # m driven since the sample
  odometer @10 :Float64;    # m driven since the log started
  crossing @11 :Crossing;   # only in the message that ends one

  struct Crossing {
    startNs @0 :UInt64;     # the model frame where both lane lines went
    length @1 :Float32;     # m
    duration @2 :Float32;   # s
    outcome @3 :Text;       # fine, onLine, lost: against the lane nearest to the car, which may not be ours
    nearestSide @4 :Int8;   # on the line, where the nearest lane's centre is: -1 left, 1 right. Not where we should have gone
    offset @5 :Float32;     # m, the car from the centre of the nearest lane at the exit
    width @6 :Float32;      # m, that lane
    leadKnown @7 :Bool;
    leadOffset @8 :Float32; # m, the car ahead from the same centre when it passed the same spot
    blinker @9 :Int8;       # first one shown during the crossing: -1 left, 1 right
    override @10 :Bool;     # the driver steered
    placed @11 :Bool;       # the next three are known: where it started, moved forward to now
    latitude @12 :Float64;
    longitude @13 :Float64;
    heading @14 :Float32;
    entryLane @15 :UInt8;         # version 2 on. Lane at the start, 1 beside the centre line, turn lanes left out, 0 unknown
    entryLaneAtLeast @16 :Bool;   # that one or further right
    exitFromLeftEdge @17 :List(Float32);   # m, the model's path from its left road edge at the exit, seen 0.5, 1, 2 and 3 s before. NaN unknown
    exitEdgeStd @18 :List(Float32);        # m, that edge's std then
    leftYellow @19 :Float32;      # s from the exit to the first yellow line on our left, negative before it. NaN: none until this message
    leftSureCount @20 :UInt16;    # camera frames from the exit until this message with a sure colour on our left
    leftYellowCount @21 :UInt16;  # how many of them said yellow
  }
}

# oniq: garaged (oniq/garage) -> planner: is the car in an underground or indoor car park. Reserved slot 15
struct OniqGarage @0xbd443b539493bc68 {
  inside @0 :Bool;
  captureNs @1 :UInt64;     # monotonic ns, start of the camera frame
  scores @2 :List(Float32); # oniq/garage/scene.py CLASSES
  entitled @3 :Bool;        # came down a ramp and has not been outside since
}

# oniq: yellowlined (oniq/yellowline), a log only: the yellow line on our left, and the gentle push it would have asked for.
# Offsets in metres from the model's planned path 8 m ahead, + right. Reserved slot 16
struct OniqYellowLine @0xfc6241ed8877b611 {
  version @0 :UInt8;
  captureNs @1 :UInt64;     # monotonic ns, start of the frame
  count @2 :UInt32;         # pictures since start
  found @3 :Bool;           # false: unknown, offset is 0
  offset @4 :Float32;       # middle of the yellow line
  left @5 :Stripe;          # nearest clear stripe on the left, whatever its colour
  right @6 :Stripe;
  modelLeft @7 :Float32;    # the model's lane lines
  modelRight @8 :Float32;
  speed @9 :Float32;        # m/s, the model's
  bend @10 :Float32;        # 1/m, the model's request, + right
  pushCurvature @11 :Float32;  # 1/m, + right: what the push would have added. Nothing uses it
  pushAccel @12 :Float32;   # m/s2, the same at this speed
  cpuMs @13 :Float32;       # processor time for this picture
  ageMs @14 :Float32;       # the picture's age when the result was ready
  coreShare @15 :Float32;   # of one core, the whole process over the last full 10 s
  frames @16 :UInt8;        # camera frames between pictures: 4 is 5 Hz

  struct Stripe {
    seen @0 :Bool;
    offset @1 :Float32;
    contrast @2 :Float32;   # brighter than the road beside it, share of the road's light
    tint @3 :Float32;       # white near 0, yellow from 0.3
    rows @4 :Float32;       # share of the strip that shows it
  }
}

# oniq: plannerd -> selfdrived, only with OniqStartButton (oniq/start_button.py). Reserved slot 17
struct OniqStart @0xa30662f84033036c {
  holding @0 :Bool;  # a start by button ended, and the car stands until the driver presses RES or a pedal
  resTaken @1 :Bool;  # a press of RES would start it now. Says nothing about the way being clear
}

struct CustomReserved18 @0xc86a3d38d13eb3ef {
}

struct CustomReserved19 @0xa4f1eb3323f5f582 {
}
