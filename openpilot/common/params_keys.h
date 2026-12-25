#pragma once

#include <string>
#include <unordered_map>

#include "openpilot/cereal/gen/cpp/log.capnp.h"

inline static std::unordered_map<std::string, ParamKeyAttributes> keys = {
    {"AccessToken", {CLEAR_ON_MANAGER_START | DONT_LOG, STRING}},
    {"AdbEnabled", {PERSISTENT, BOOL}},
    {"AlwaysOnDM", {PERSISTENT, BOOL}},
    {"AlwaysOnDMLock", {PERSISTENT, BOOL}},
    {"ApiCache_FirehoseStats", {PERSISTENT, JSON}},
    {"AssistNowToken", {PERSISTENT, STRING}},
    {"AthenadPid", {PERSISTENT, INT}},
    {"AthenadUploadQueue", {PERSISTENT, JSON}},
    {"AthenadRecentlyViewedRoutes", {PERSISTENT, STRING}},
    {"BootCount", {PERSISTENT, INT}},
    {"CalibrationParams", {PERSISTENT, BYTES}},
    {"CameraDebugExpGain", {CLEAR_ON_MANAGER_START, STRING}},
    {"CameraDebugExpTime", {CLEAR_ON_MANAGER_START, STRING}},
    {"CarBatteryCapacity", {PERSISTENT, INT}},
    {"CarParams", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, BYTES}},
    {"CarParamsCache", {CLEAR_ON_MANAGER_START, BYTES}},
    {"CarParamsPersistent", {PERSISTENT, BYTES}},
    {"CarParamsPrevRoute", {PERSISTENT, BYTES}},
    {"CompletedTrainingVersion", {PERSISTENT, STRING, "0"}},
    {"ControlsReady", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"CurrentBootlog", {PERSISTENT, STRING}},
    {"CurrentRoute", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, STRING}},
    {"DisableDriverCameraIR", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, BOOL}},
    {"DisableLogging", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, BOOL}},
    {"DisablePowerDown", {PERSISTENT, BOOL}},
    {"DisableUpdates", {PERSISTENT, BOOL}},
    {"DisengageOnAccelerator", {PERSISTENT, BOOL, "0"}},
    {"DongleId", {PERSISTENT, STRING}},
    {"DoReboot", {CLEAR_ON_MANAGER_START, BOOL}},
    {"DoShutdown", {CLEAR_ON_MANAGER_START, BOOL}},
    {"DoUninstall", {CLEAR_ON_MANAGER_START, BOOL}},
    {"DriverTooDistracted", {CLEAR_ON_MANAGER_START | CLEAR_ON_IGNITION_ON, BOOL}},
    {"DriverLockoutCount", {CLEAR_ON_MANAGER_START | CLEAR_ON_IGNITION_ON, INT, "0"}},
    {"AlphaLongitudinalEnabled", {PERSISTENT | DEVELOPMENT_ONLY, BOOL}},
    {"CloserLeadStop", {PERSISTENT, BOOL, "1"}},  // oniq: retired 2026-12-25 (built in, no setting any more), not read; kept so that an older version finds its value
    {"EarlyLeadDecel", {PERSISTENT, BOOL, "1"}},  // oniq: retired 2026-12-25 (built in, no setting any more), not read; kept so that an older version finds its value
    {"OniqBrakeFeedback", {PERSISTENT, BOOL, "1"}},  // oniq: ask for the braking the car failed to deliver, openpilot long (oniq/long/brake_feedback.py; debug switch, default on)
    {"SmoothModelStop", {PERSISTENT, BOOL, "0"}},  // oniq: retired 2026-12-25 (built in, no setting any more), not read; kept so that an older version finds its value
    {"OniqRampBoostGate", {PERSISTENT, BOOL, "0"}},  // oniq: retired 2026-12-25 (built in, no setting any more), not read; kept so that an older version finds its value
    {"OniqCommaUpload", {PERSISTENT, BOOL, "0"}},  // oniq: uploads and the connection to comma.ai (system/athena/registration.py); default off
    {"OniqCloseUp", {PERSISTENT, BOOL, "0"}},  // oniq: close up at a crawl behind a standing car, openpilot long (oniq/closeup; experimental; default off since 1.0.31, public_start.py turns off a stored one once)
    {"OniqStartButton", {PERSISTENT, BOOL, "0"}},  // oniq: RES at a standstill with nobody ahead pulls away, openpilot long (oniq/start_button.py; experimental, default off)
    {"OniqGarageSpeed", {PERSISTENT, BOOL, "0"}},  // oniq: at most 20 km/h in a car park, openpilot long (oniq/garage; user request 2026-12-20 and 2026-12-24)
    {"OniqAlleySpeed", {PERSISTENT, BOOL, "0"}},  // oniq: at most 20 km/h in an alley, openpilot long (oniq/alley; user request 2026-12-24)
    {"OniqBlinkerYield", {PERSISTENT, BOOL, "0"}},  // oniq: ease off while a signalled lane change waits for a car alongside, openpilot long (oniq/long/blinker_yield.py; default off)
    {"FirmwareQueryDone", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"ForcePowerDown", {PERSISTENT, BOOL}},
    {"GitBranch", {PERSISTENT, STRING}},
    {"GitCommit", {PERSISTENT, STRING}},
    {"GitCommitDate", {PERSISTENT, STRING}},
    {"GitDiff", {PERSISTENT, STRING}},
    {"GithubSshKeys", {PERSISTENT, STRING}},
    {"GithubUsername", {PERSISTENT, STRING}},
    {"GitRemote", {PERSISTENT, STRING}},
    {"GsmApn", {PERSISTENT, STRING}},
    {"GsmMetered", {PERSISTENT, BOOL, "1"}},
    {"GsmRoaming", {PERSISTENT, BOOL}},
    {"HardwareSerial", {PERSISTENT, STRING}},
    {"HasAcceptedTerms", {PERSISTENT, STRING, "0"}},
    {"HioniqBody", {PERSISTENT, BOOL, "0"}},  // oniq: publish car body signals for the hioniq app on a car other than the Ioniq 9 (default off)
    {"HioniqBodyOff", {PERSISTENT, BOOL, "0"}},  // oniq: stop the Ioniq 9 body signals (on there by default; 1 = off)
    {"HioniqBookmarkRequest", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},  // oniq: the car screen's bookmark button, recent requests as monotonic ms; the UI sends it as userBookmark (selfdrive/hioniq/bookmark.py)
    {"HioniqBridgeLaunches", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, INT, "0"}},  // oniq: hioniq bridge launches this drive (12.16 key)
    {"HioniqBridgeStarts", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, INT, "0"}},  // oniq: hioniq bridge launches that opened msgq (12.16 key)
    {"HioniqBridgeStatus", {CLEAR_ON_MANAGER_START, JSON}},  // oniq: hioniq bridge state for a screen (12.16 key)
    {"HioniqBridgeToken", {PERSISTENT | DONT_LOG, STRING}},  // oniq: the plain app link's token of 1.0.25 and older; kept for a rollback, link_identity.py replaces it
    {"HioniqBridgeTripped", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, BOOL}},  // oniq: hioniq bridge stopped for this drive (12.16 key)
    {"HioniqFrame", {PERSISTENT, BOOL, "1"}},  // oniq: run the hioniq app bridge (selfdrive/hioniq/bridged.py), default on
    {"HioniqRoadVideo", {PERSISTENT, BOOL, "0"}},  // video consent persists until switched off
    {"HioniqFrameLog", {PERSISTENT, BOOL, "0"}},  // oniq: the bridge also writes what it sends beside the segment logs (12.16 key; default off here, 12.16 had on)
    {"InitialCruiseSpeedKph", {PERSISTENT, INT, "40"}},  // oniq: retired 2026-12-25 (built in, no setting any more), not read; kept so that an older version finds its value
    {"InstallDate", {PERSISTENT, TIME}},
    {"IsDriverViewEnabled", {CLEAR_ON_MANAGER_START, BOOL}},
    {"IsEngaged", {PERSISTENT, BOOL}},
    {"IsLdwEnabled", {PERSISTENT, BOOL}},
    {"IsLiveStreaming", {CLEAR_ON_MANAGER_START | CLEAR_ON_IGNITION_ON, BOOL}},
    {"IsMetric", {PERSISTENT, BOOL}},
    {"IsOffroad", {CLEAR_ON_MANAGER_START, BOOL}},
    {"OniqParked", {CLEAR_ON_MANAGER_START, BOOL}},  // oniq: on, in P and still, openpilot off (oniq/settings/parked.py)
    {"IsRhdDetected", {PERSISTENT, BOOL}},
    {"IsReleaseBranch", {CLEAR_ON_MANAGER_START, BOOL}},
    {"IsTestedBranch", {CLEAR_ON_MANAGER_START, BOOL}},
    {"JoystickDebugMode", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"LanguageSetting", {PERSISTENT, STRING, "en"}},
    {"LaneCenterShadow", {PERSISTENT, BOOL, "0"}},  // oniq: run the lane-centre shadow estimator (lanecenterd); a log only, opt-in
    {"LaneCenterShadowState", {PERSISTENT, JSON}},  // oniq: the shadow estimator's learned state; removed or reset with a calibration reset
    {"LaneChangeBsmWaitSec", {PERSISTENT, INT, "10"}},     // oniq: time limit for a blocked lever request
    {"LaneChangeLeverMinKph", {PERSISTENT, INT, "20"}},  // oniq: lever-only lane change needs at least this speed
    {"LaneChangeLeverOnly", {PERSISTENT, BOOL, "1"}},  // oniq: retired 2026-12-25 (OniqLeverLaneChange replaces it), not read; kept so that an older version finds its value
    {"LaneChangeNeedTorque", {PERSISTENT, INT, "1"}},  // oniq: Ioniq 9: 1 torque needed unless OniqLeverLaneChange (default), 0 lever only (opt-in), -1 off
    {"LastAthenaPingTime", {CLEAR_ON_MANAGER_START, INT}},
    {"LastGPSPosition", {PERSISTENT, BYTES}},
    {"LastManagerExitReason", {CLEAR_ON_MANAGER_START, STRING}},
    {"LastOffroadStatusPacket", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, JSON}},
    {"LastAgnosPowerMonitorShutdown", {CLEAR_ON_MANAGER_START, STRING}},
    {"LastPowerDropDetected", {CLEAR_ON_MANAGER_START, STRING}},
    {"LastUpdateException", {CLEAR_ON_MANAGER_START, STRING}},
    {"LastUpdateRouteCount", {PERSISTENT, INT, "0"}},
    {"LastUpdateTime", {PERSISTENT, TIME}},
    {"LastUpdateUptimeOnroad", {PERSISTENT, FLOAT, "0.0"}},
    // TODO: rename the Live* learner cache keys to match their Cereal services, with migration for persisted values.
    {"LiveDelay", {PERSISTENT, BYTES}},
    {"LiveParametersV2", {PERSISTENT, BYTES}},
    {"LivestreamEncoderBitrate", {CLEAR_ON_MANAGER_START | DONT_LOG, INT}},
    {"LivestreamRequestKeyframe", {CLEAR_ON_MANAGER_START | DONT_LOG, BOOL}},
    {"LiveTorqueParameters", {PERSISTENT | DONT_LOG, BYTES}},
    {"LocationFilterInitialState", {PERSISTENT, BYTES}},
    {"LateralManeuverMode", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"LongitudinalManeuverMode", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"LongitudinalPersonality", {PERSISTENT, INT, std::to_string(static_cast<int>(cereal::LongitudinalPersonality::STANDARD))}},
    {"NavigationEnabled", {PERSISTENT, BOOL, "0"}},
    {"NavDestination", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, JSON}},
    {"NetworkMetered", {PERSISTENT, BOOL}},
    {"ObdMultiplexingChanged", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"ObdMultiplexingEnabled", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"Offroad_CarUnrecognized", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_ChestnutBranch", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_ChestnutModelError", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_ChestnutNotDetected", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_ChestnutOverheated", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_ChestnutPcieUnavailable", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_ChestnutUpdateFailed", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_ChestnutUsbSlow", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_ConnectivityNeeded", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_ConnectivityNeededPrompt", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_ExcessiveActuation", {PERSISTENT, JSON}},
    {"Offroad_OniqCommaUpload", {CLEAR_ON_MANAGER_START, JSON}},  // oniq: told once: nothing goes to comma.ai unless turned on (oniq/public_start.py)
    {"Offroad_OniqOwner", {CLEAR_ON_MANAGER_START, JSON}},  // oniq: the owner's file could not be read (oniq/owner.py)
    {"Offroad_Pairing", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_Recalibration", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_TemperatureTooHigh", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_UnregisteredHardware", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_UploadsIgnored", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_UpdateFailed", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_DriverMonitoringUncertain", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"OniqBlinkerAvoid", {PERSISTENT, BOOL, "0"}},  // oniq: turn lamp while the planned path swerves in the lane (drive mode 2, default off)
    {"OniqBlinkerLaneChange", {PERSISTENT, BOOL, "0"}},  // oniq: turn lamp during openpilot's lane change (drive mode 2, default off)
    {"OniqBlinkerNavi", {PERSISTENT, BOOL, "0"}},  // oniq: turn lamp before the factory navi's next turn (drive mode 2, needs OniqNavi, default off)
    {"OniqBlinkerPiggyback", {PERSISTENT, INT, "0"}},  // oniq: SPAS2 blinker piggyback, 0 off (default), 1 parked test requests, 2 driving (triggers below, lever yields)
    {"OniqBlinkerTest", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION | CLEAR_ON_OFFROAD_TRANSITION, STRING}},  // oniq: one-shot "left <ms>" / "right <ms>" / "cancel"
    {"OniqBlinkerTurn", {PERSISTENT, BOOL, "0"}},  // oniq: turn lamp when the model predicts a turn (drive mode 2, default off)
    {"OniqDriverReference", {PERSISTENT | DONT_LOG, BYTES}},  // parked display, local aggregate only
    {"OniqCornerRadarActivate", {PERSISTENT, BOOL, "0"}},  // oniq: retired 2026-12-25 (gone, no setting any more), not read; kept so that an older version finds its value
    {"OniqClusterCars", {PERSISTENT, BOOL, "1"}},  // oniq: retired 2026-12-25 (built in, no setting any more), not read; kept so that an older version finds its value
    {"OniqLaneChangeIcon", {PERSISTENT, BOOL, "1"}},  // oniq: retired 2026-12-25 (built in, no setting any more), not read; kept so that an older version finds its value
    {"OniqLeadDepartAlert", {PERSISTENT, BOOL, "1"}},  // oniq: say that the car ahead has left while ours stands, alert and log only (oniq/lead_depart.py; default on, user decision 2026-12-24)
    {"OniqLeadSmooth", {PERSISTENT, BOOL, "0"}},  // oniq: retired 2026-12-25 (gone, no setting any more), not read; kept so that an older version finds its value
    {"OniqHudExtras", {PERSISTENT, BOOL, "0"}},  // oniq: retired 2026-12-25 (built in, no setting any more), not read; kept so that an older version finds its value
    {"OniqHotspotLogs", {PERSISTENT, BOOL, "0"}},  // oniq: retired 2026-12-25 (gone, no setting any more), not read; kept so that an older version finds its value
    {"OniqLaneCenterBias", {PERSISTENT, BOOL, "1"}},  // oniq: retired 2026-12-25 (built in, no setting any more), not read; kept so that an older version finds its value
    {"OniqLaneChangeWait", {PERSISTENT, BOOL, "0"}},  // oniq: keep a blocked lever request, ease off and go once a gap is seen (oniq/lanechange/lever.py; experimental, default off)
    {"OniqLaneChangeLamp", {PERSISTENT, BOOL, "1"}},  // oniq: retired 2026-12-25 (built in, no setting any more), not read; kept so that an older version finds its value
    {"OniqLeverLaneChange", {PERSISTENT, BOOL, "0"}},  // oniq: Ioniq 9: a lane change starts by the turn signal alone (oniq/lanechange/lever.py); default off = nudge, as stock
    {"OniqLongPack", {PERSISTENT, INT, "0"}},  // oniq: longitudinal feature pack level, 0 = off (reserved)
    {"OniqSignalShadow", {PERSISTENT, BOOL, "0"}},  // oniq: retired 2026-12-25 (gone, no setting any more), not read; kept so that an older version finds its value
    {"OniqLightNotice", {PERSISTENT, BOOL, "0"}},  // oniq: standing first in line, show and say which light came on; starts nothing (oniq/signal6/notice.py; experimental, default off)
    {"OniqPublicStart", {PERSISTENT | DONT_LOG, BOOL}},  // oniq: the first start of 1.0.31 or later has been (oniq/public_start.py)
    {"OniqOwnerSeen", {PERSISTENT | DONT_LOG, BOOL}},  // oniq: this comma has had its owner's file (oniq/owner.py)
    {"OniqPersonShadow", {PERSISTENT, BOOL, "0"}},  // oniq: retired 2026-12-25 (gone, no setting any more), not read; kept so that an older version finds its value
    {"OniqPlaceLog", {PERSISTENT, BOOL, "1"}},  // oniq: record crossings and the car's position on the Ioniq 9 (oniq/place), a log only, default on
    {"OniqNavi", {PERSISTENT, BOOL, "0"}},  // oniq: receive the stock navi (reserved, default off)
    {"OniqNextTurn", {PERSISTENT, BOOL, "0"}},  // oniq: show the next turn of the stock navigation on the driving screen, display only, default off
    {"OniqAutoFetch", {CLEAR_ON_MANAGER_START, BOOL}},  // oniq update: updated's automatic download is in progress (the update screen does not keep it alive)
    {"OniqNewRelease", {CLEAR_ON_MANAGER_START, JSON}},  // oniq update: {branch, commit, version, notes, notes_en} of the pending remote release
    {"OniqNoAutoOnMetered", {PERSISTENT, BOOL, "1"}},  // oniq: retired 2026-12-25 (built in, no setting any more), not read; kept so that an older version finds its value
    {"OniqSteadyHand", {PERSISTENT, BOOL, "0"}},  // oniq: the Ioniq 9 lets go for a hand, not for the wheel shaking (opendbc hyundai steady_hand.py), read by card; default off
    {"OniqSteerSmooth", {PERSISTENT, BOOL, "0"}},  // oniq: 0.10 s filter on the model curvature request, Ioniq 9 (oniq/steer_smooth.py), read by controlsd; default off
    {"OniqYellowLineLog", {PERSISTENT, BOOL, "1"}},  // oniq: record where the yellow line on our left is (oniq/yellowline), a log only, default on
    {"OniqUpdateApplyRequest", {CLEAR_ON_MANAGER_START, JSON}},  // oniq update: {time, branch, commit} of the user's 재부팅해서 적용, consumed by the manager
    {"OniqUpdateAuto", {PERSISTENT, BOOL, "0"}},  // oniq: retired 2026-12-25 (built in, no setting any more), not read; kept so that an older version finds its value
    {"OniqUpdateRequest", {CLEAR_ON_MANAGER_START, JSON}},  // oniq update: {id, kind: check|fetch, pick} from the update screen
    {"OniqUpdateScreen", {CLEAR_ON_MANAGER_START, INT}},  // oniq update: the update screen's lease in shm params, monotonic milliseconds
    {"OniqUpdateTaken", {CLEAR_ON_MANAGER_START, INT}},  // oniq update: the request id updated's pass took, written before it checks
    {"OniqUpdaterPass", {CLEAR_ON_MANAGER_START, JSON}},  // oniq update: {done, pick, ok, remote} of updated's last finished pass
    {"OnroadCycleRequested", {CLEAR_ON_MANAGER_START, BOOL}},
    {"OpenpilotEnabledToggle", {PERSISTENT, BOOL, "1"}},
    {"PandaHeartbeatLost", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"PairingEmail", {PERSISTENT, STRING}},
    {"PairingProvider", {PERSISTENT, STRING}},
    {"PrimeType", {PERSISTENT, INT}},
    {"RecordAudio", {PERSISTENT, BOOL}},
    {"RecordFront", {PERSISTENT, BOOL}},
    {"RecordFrontLock", {PERSISTENT, BOOL}},  // for the internal fleet
    {"SecOCKey", {PERSISTENT | DONT_LOG, STRING}},
    {"Notifications", {PERSISTENT, JSON}},
    {"ShowDebugInfo", {PERSISTENT, BOOL}},
    {"RouteCount", {PERSISTENT, INT, "0"}},
    {"SmoothStop", {PERSISTENT, BOOL, "1"}},  // oniq: retired 2026-12-25 (built in, no setting any more), not read; kept so that an older version finds its value
    {"StandstillSteerTest", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},  // oniq: parked-lot steering test at a standstill (opendbc hyundai standstill_steer_test.py); off at every ignition off
    {"StandstillSteerRequest", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, STRING}},  // oniq: an angle asked of that test over ssh (oniq/steer_test.py), good for 3 s
    {"StandstillSteerStop", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, STRING}},
    {"SnoozeUpdate", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"SpeedCameraSlowdown", {PERSISTENT, BOOL, "1"}},
    {"FollowRoadSpeedLimit", {PERSISTENT, BOOL, "1"}},
    {"SpeedLimitOffsetKph", {PERSISTENT, INT, "0"}},
    {"SshEnabled", {PERSISTENT, BOOL}},
    {"UbloxAvailable", {PERSISTENT, BOOL}},
    {"UpdateAvailable", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, BOOL}},
    {"UpdateFailedCount", {CLEAR_ON_MANAGER_START, INT}},
    {"UpdaterAvailableBranches", {PERSISTENT, STRING}},
    {"UpdaterCurrentDescription", {CLEAR_ON_MANAGER_START, STRING}},
    {"UpdaterCurrentReleaseNotes", {CLEAR_ON_MANAGER_START, BYTES}},
    {"UpdaterFetchAvailable", {CLEAR_ON_MANAGER_START, BOOL}},
    {"UpdaterNewDescription", {CLEAR_ON_MANAGER_START, STRING}},
    {"UpdaterNewReleaseNotes", {CLEAR_ON_MANAGER_START, BYTES}},
    {"UpdaterState", {CLEAR_ON_MANAGER_START, STRING}},
    {"UpdaterTargetBranch", {CLEAR_ON_MANAGER_START, STRING}},
    {"UpdaterLastFetchTime", {PERSISTENT, TIME}},
    {"UptimeOffroad", {PERSISTENT, FLOAT, "0.0"}},
    {"UptimeOnroad", {PERSISTENT, FLOAT, "0.0"}},
    {"ChestnutActive", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION | CLEAR_ON_IGNITION_ON, BOOL}},
    {"ChestnutLoading", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION | CLEAR_ON_IGNITION_ON, BOOL}},
    {"ChestnutRetry", {CLEAR_ON_MANAGER_START | CLEAR_ON_IGNITION_ON, BOOL}},
    {"Version", {PERSISTENT, STRING}},
};
