"""Pure connection guidance from bounded, payload-free observations."""

from openpilot.selfdrive.hioniq_setup.cars import IONIQ9_PLATFORM, VEHICLE_DEFAULTS


def evaluate(observations, context, captured_at_ms, result_id):
  streams = observations.get("streams", {})
  offset = context.get("pandaOffset") or 0

  def recurring(bus, address, size):
    return all(n >= 10 for n in streams.get((offset + bus, address, size), {}).get("counts", [0] * 5))

  def buses(address, size):
    return [bus for bus in range(3) if recurring(bus, address, size)]

  def group(first, last, size):
    return {str(bus): sum(recurring(bus, address, size) for address in range(first, last + 1)) for bus in range(3)}

  scc = buses(0x1A0, 32)
  evidence = {"sccControlBuses": scc, "corner235ByBus": group(0x235, 0x248, 32),
              "front3a5ByBus": group(0x3A5, 0x3C4, 24), "ccnc161Buses": buses(0x161, 32),
              "ccnc162Buses": buses(0x162, 32), "legacySccBuses": {hex(a): buses(a, 8) for a in (0x420, 0x421, 0x50A, 0x389)},
              "corner180ByBus": group(0x180, 0x184, 32),
              "sccCadenceByBus": {str(bus): streams.get((offset + bus, 0x1A0, 32)) for bus in range(3)}}
  steering = {hex(address): buses(address, size) for address, size in (
    (0xCB, 24), (0x12A, 16), (0x1E0, 16), (0x160, 16), (0x110, 32), (0x50, 16),
    (0x2A4, 24), (0x2A2, 32), (0x2A3, 32), (0x1DA, 32), (0x1EA, 32), (0x200, 8), (0x345, 8))}
  stock_steering = recurring(2, 0x110, 32) and all(
    recurring(1, address, size) for address, size in ((0xCB, 24), (0x12A, 16), (0x1E0, 16), (0x160, 16)))
  modified_steering = recurring(1, 0x110, 32) and recurring(0, 0x160, 16) and recurring(2, 0x12A, 16)
  candidates = {}
  for bus in range(3):
    stream = streams.get((offset + bus, 0x1A0, 32))
    counts = stream["counts"] if stream else [0] * 5
    rates = [count / 2 for count in counts]
    gap = stream["maxGapMs"] if stream else None
    candidates[str(bus)] = {"ratesHz": rates, "maxGapMs": gap,
      "cadenceQualified": all(35 <= rate <= 65 for rate in rates) and gap is not None and gap <= 200,
      "competingCopy": any(other != bus for other in scc), "integrity": "unverified"}
  topology = context.get("cpTopology") if context.get("cpFresh") else None
  cam = topology.get("cam") if topology else None
  ccnc = {"expectedCam": cam, "input161OnCam": cam in evidence["ccnc161Buses"] if cam is not None else None,
          "input162OnCam": cam in evidence["ccnc162Buses"] if cam is not None else None,
          "cpFresh": bool(context.get("cpFresh")), "activeCameraScc": context.get("activeCameraScc"),
          "openpilotLongitudinal": context.get("openpilotLongitudinal"), "displayValidated": False}
  evidence["details"] = {
    "topology": {"steeringBuses": steering, "stockSteering": stock_steering,
                 "seenSccSources": [src for src in range(16) if (src, 0x1A0, 32) in streams],
                 "physicalSccSources": [src for src in range(16)
                                        if all(n >= 10 for n in streams.get((src, 0x1A0, 32), {}).get("counts", [0] * 5))],
                 "modifiedSteeringHint": modified_steering, "currentCp": topology},
    "sccCandidates": candidates,
    "inventories": {"front210Dlc24": group(0x210, 0x21F, 24), "front400Dlc24": group(0x400, 0x41D, 24),
                    "front210Dlc32": group(0x210, 0x21F, 32), "front400Dlc32": group(0x400, 0x41D, 32),
                    "experimental430Dlc32": group(0x430, 0x437, 32), "experimental440Dlc32": group(0x440, 0x447, 32)},
    "ccnc": ccnc,
    "preset": {"selectedConnection": context.get("selectedConnection"), "values": {
      "HyundaiCameraSCC": 1, **VEHICLE_DEFAULTS[IONIQ9_PLATFORM], "EnableRadarTracks": 0},
      "basis": "adas_preset", "actionable": False},
    "linkHealth": observations.get("linkHealth", {"codes": [], "channels": {}, "deltas": {}})}
  health_status = observations.get("healthStatus", "incomplete")
  if context.get("expectedSafetyMatches") is False:
    health_status = "fault"
  settings = context.get("settings", {})
  ignition = observations.get("ignition")
  findings = []

  def finding(code, severity="info", param=None, action="recheck"):
    item = {"code": code, "severity": severity, "confidence": "high", "recommended": None, "action": action}
    if param:
      item.update(param=param, current=settings.get(param))
    findings.append(item)

  stock = scc == [1] and stock_steering
  status = "inconclusive"
  if health_status == "fault":
    status = "health_fault"
    finding("link_health_fault", "critical")
  elif health_status != "healthy" or observations.get("abortReason"):
    status = "incomplete"
    finding(observations.get("abortReason") or "insufficient_capture", "warning")
  elif observations.get("multiplePandas") or observations.get("topologyChanged"):
    finding("panda_topology_ambiguous", "warning")
  elif not observations.get("ignition"):
    finding("ignition_off")
  elif not scc:
    finding("scc_missing", "warning")
  elif len(scc) != 1:
    finding("scc_placement_ambiguous", "warning")
  elif stock:
    status = "mismatch" if context.get("selectedConnection") == "adas" else "observed"
    finding("adas_scc_on_stock_bus" if status == "mismatch" else "stock_like_routing",
            "warning" if status == "mismatch" else "info", "HyundaiCameraSCC", "inspect_connection")
  elif scc == [2]:
    status = "observed"
    finding("scc_on_camera_bus", "warning", "HyundaiCameraSCC")
    finding("adas_install_validation_required")
  else:
    finding("topology_unresolved", "warning")
  for code in evidence["details"]["linkHealth"]["codes"]:
    finding("health_" + code, "critical" if code in ("busOff", "heartbeatLost", "relayFault", "safetyMismatch") else "warning")
  if context.get("expectedSafetyMatches") is False:
    finding("health_safety_mismatch", "critical")
  if observations.get("transportFault"):
    finding("panda_transport_warning", "warning")
  if context.get("recognition") != "recognized":
    finding("vehicle_unrecognized")
  if observations.get("motion") != "parked":
    finding("preview_only")
  acan = str(topology.get("acan")) if topology else None
  corner_by_bus = evidence["corner235ByBus"]
  if settings.get("EnableCornerRadar", 0) and acan in corner_by_bus and corner_by_bus[acan] != 20:
    finding("corner235_missing_on_acan", "warning", "EnableCornerRadar", "preserve")
  if context.get("platform") == IONIQ9_PLATFORM:
    for param, default in VEHICLE_DEFAULTS[IONIQ9_PLATFORM].items():
      if param in settings and settings[param] != default:
        finding("vehicle_default_mismatch", "warning", param, "reselect_vehicle")
    if context.get("selectedConnection") == "adas":
      for param in ("HyundaiCameraSCC", "EnableRadarTracks"):
        default = evidence["details"]["preset"]["values"][param]
        if param in settings and settings[param] != default:
          finding("adas_setting_mismatch", "warning", param, "use_preset")
  if status == "observed" and any(f["action"] in ("reselect_vehicle", "use_preset") for f in findings):
    status = "mismatch"
  # Healthy ADAS fixtures and integrity validation are prerequisites for value proposals.
  # This release records reception and preserves user preferences for optional features.
  return {"schemaVersion": 1, "rulesVersion": 1, "resultId": result_id,
          "capturedAtUnixMs": captured_at_ms, "expiresAtUnixMs": captured_at_ms + 300000,
          "capture": {"durationMs": observations.get("durationMs", 0),
                      "validCanEvents": observations.get("validCanEvents", 0),
                      "validPandaSamples": observations.get("validPandaSamples", 0),
                      "motion": observations.get("motion", "unknown"),
                      "ignition": None if ignition is None else "on" if ignition else "off",
                      "started": context.get("started", False)},
          "context": context.copy(), "health": {"status": health_status,
            "harnessStatus": observations.get("harnessStatus"), "safetyModel": observations.get("safetyModel"),
            "expectedSafetyMatches": context.get("expectedSafetyMatches"),
            "busOffDelta": observations.get("busOffDelta", [0, 0, 0]),
            "heartbeatLost": observations.get("heartbeatLost", False)},
          "evidence": evidence, "status": status, "findings": findings}
