from openpilot.selfdrive.ioniq9_link_check.observations import ObservationAccumulator, SIGNATURES
from openpilot.selfdrive.ioniq9_link_check.rules import evaluate


class TestRules:
  def healthy(self):
    obs = ObservationAccumulator()
    for i in range(1000):
      t = i / 100
      frames = [(1, 0x1A0, 32)] if i % 2 == 0 else []
      obs.add_can(t, frames)
      obs.add_car_state(t, True, 0, "park")
      if i % 10 == 0:
        obs.add_panda(t, [{"ignition": True, "harnessStatus": "flipped", "safetyModel": "hyundaiCanfd"}])
    return obs

  def result(self, obs):
    return evaluate(obs.finish(), {"selectedConnection": "adas", "recognition": "recognized"}, 1000, "test")

  def test_health_and_motion(self):
    obs = self.healthy()
    assert obs.finish()['healthStatus'] == 'healthy'
    assert obs.finish()['motion'] == 'parked'
    assert self.result(obs)['evidence']['sccControlBuses'] == [1]

  def test_invalid_and_stale(self):
    obs = self.healthy()
    obs.add_can(9.999, [], valid=False)
    assert self.result(obs)['status'] == 'incomplete'
    assert ObservationAccumulator().finish()['motion'] == 'unknown'

  def test_startup_trace_fault_outranks_scc(self):
    # The tracked timeline reports CAM SCC, bus-2 bus-off at 6.489 s,
    # a 5.332 s SCC gap, then heartbeat loss and persistent noOutput.
    obs = ObservationAccumulator()
    for i in range(1000):
      t = i / 100
      obs.add_can(t, [(2, 0x1A0, 32)] if t < 6.489 and i % 2 == 0 else [])
      obs.add_car_state(t, True, 0, "park")
      if i == 649:
        obs.add_panda(6.489, [{"ignition": True, "busOff": [False, False, True]}])
      if i % 10 == 0:
        obs.add_panda(t, [{"ignition": True, "heartbeatLost": t >= 7, "safetyModel": "noOutput" if t >= 7 else "hyundaiCanfd"}])
    result = self.result(obs)
    assert result["status"] == "health_fault"
    assert result["evidence"]["details"]["topology"]["seenSccSources"] == [2]
    assert result["evidence"]["details"]["linkHealth"]["firstFaultAtMs"] == 6489
    assert all(f["recommended"] is None for f in result["findings"])

  def test_startup_trace_safety_failure_persists_after_can_recovers(self):
    obs = ObservationAccumulator()
    for i in range(1000):
      t = i / 100
      obs.add_can(t, [(2, 0x1A0, 32)] if i % 2 == 0 else [])
      if i % 10 == 0:
        obs.add_panda(t, [{"ignition": True, "safetyModel": "noOutput", "safetyMismatch": True}])
    result = self.result(obs)
    assert result["status"] == "health_fault"
    assert result["evidence"]["sccControlBuses"] == [2]
    assert all(f["recommended"] is None for f in result["findings"])

  def test_counter_reset_and_transport_loss(self):
    for first, last in ((2, 3), (2, 0)):
      obs = self.healthy()
      obs.add_panda(9.98, [{"ignition": True, "busOffCnt": [0, 0, first]}])
      obs.add_panda(9.99, [{"ignition": True, "busOffCnt": [0, 0, last]}])
      assert obs.finish()['healthStatus'] != 'healthy'

  def test_filters_wrong_dlc_returns_rejects_and_flood(self):
    obs = ObservationAccumulator()
    for i in range(10000):
      obs.add_can(.5, [(0x81, 0x1A0, 32), (0xC1, 0x1A0, 32), (1, 0x1A0, 8), (1, i, 64)])
    assert len(obs.signatures) == 0
    for address, size in SIGNATURES:
      obs.add_can(1, [(bus, address, size) for bus in range(256)])
    assert len(obs.signatures) <= 12 * len(SIGNATURES)

  def test_partial_groups_do_not_combine(self):
    obs = self.healthy()
    for i in range(100):
      obs.add_can(i / 10, [(1, 0x235, 32), (2, 0x236, 32)])
    evidence = self.result(obs)["evidence"]
    assert evidence['corner235ByBus'] == {'0': 0, '1': 1, '2': 1}

  def test_movement_and_multiple_pandas(self):
    obs = self.healthy()
    obs.add_car_state(9.99, True, 1, "drive")
    obs.add_panda(9.99, [{"ignition": True}, {"ignition": True}])
    assert obs.finish()['motion'] == 'moving'
    assert obs.finish()['multiplePandas']


  def test_candidate_cadence_and_cp_inputs(self):
    obs = self.healthy()
    for i in range(100):
      obs.add_can(i / 10, [(2, 0x161, 32), (2, 0x162, 32), (0, 0x210, 32)])
    result = evaluate(obs.finish(), {"cpFresh": True, "cpTopology": {"ecan": 0, "acan": 1, "cam": 2},
                                   "openpilotLongitudinal": True, "activeCameraScc": True}, 1, "test")
    detail = result['evidence']['details']
    assert detail['sccCandidates']['1']['cadenceQualified'] is True
    assert detail['sccCandidates']['1']['ratesHz'] == [50] * 5
    assert detail['sccCandidates']['0']['cadenceQualified'] is False
    assert detail['ccnc']['input161OnCam'] is True
    assert detail['ccnc']['input162OnCam'] is True
    assert detail['inventories']['front210Dlc32']['0'] == 1
    assert detail['preset']['actionable'] is False
    result = evaluate(obs.finish(), {"cpFresh": False, "cpTopology": {"cam": 2}}, 1, "test")
    assert result['evidence']['details']['ccnc']['expectedCam'] is None

  def test_separate_health_deltas_and_faults(self):
    obs = self.healthy()
    obs.add_panda(9.97, [{"ignition": True, "rxLoss": [1, 2, 3]}])
    obs.add_panda(9.98, [{"ignition": True, "rxLoss": [1, 4, 3], "errorWarning": [False, True, False],
                        "errorPassive": [False, False, True], "relayFault": True}])
    result = self.result(obs)
    detail = result['evidence']['details']['linkHealth']
    assert detail['deltas']['rxLoss'] == [0, 2, 0]
    assert set(detail['codes']) == {'rxLoss', 'errorWarning', 'errorPassive', 'relayFault'}
    assert result['status'] == 'health_fault'
    assert detail['channels']['errorPassive'] == [False, False, True]

  def test_result_size_with_all_bounded_health_codes(self):
    import json
    obs = self.healthy().finish()
    obs['linkHealth']['codes'] = ['heartbeatLost', 'relayFault', 'safetyRxChecksInvalid', 'safetyMismatch',
                                 'busOff', 'errorWarning', 'errorPassive', 'counterReset', 'rxLoss',
                                 'txLoss', 'reset', 'totalError']
    result = evaluate(obs, {'recognition': 'recognized', 'selectedConnection': 'adas',
                           'settings': {'HyundaiCameraSCC': 1, 'CanfdHDA2': 1, 'SpeedFromPCM': 0,
                                        'EnableRadarTracks': 0}, 'cpFresh': True,
                           'cpTopology': {'ecan': 0, 'acan': 1, 'cam': 2}}, 1, 'test')
    assert len(json.dumps(result).encode()) < 8192
    assert all(finding['recommended'] is None for finding in result['findings'])


  def test_secondary_panda_heartbeat_loss_has_fault_details(self):
    obs = self.healthy()
    obs.add_panda(9.99, [{"ignition": True, "heartbeatLost": False}, {"heartbeatLost": True}])
    result = self.result(obs)
    assert result["status"] == "health_fault"
    assert result["health"]["heartbeatLost"] is True
    assert "health_heartbeatLost" in {finding["code"] for finding in result["findings"]}

  def test_corner235_uses_recognized_non_hda2_acan(self):
    obs = self.healthy()
    for i in range(100):
      obs.add_can(i / 10, [(1, address, 32) for address in range(0x235, 0x249)])
    context = {"recognition": "recognized", "cpFresh": True, "activeCameraScc": False,
               "cpTopology": {"ecan": 0, "acan": 1, "cam": 2}, "settings": {"EnableCornerRadar": 1, "CanfdHDA2": 0}}
    result = evaluate(obs.finish(), context, 1, "test")
    assert result["evidence"]["corner235ByBus"]["1"] == 20
    assert "corner235_missing_on_acan" not in {finding["code"] for finding in result["findings"]}
    context["cpTopology"] = {"ecan": 1, "acan": 0, "cam": 2}
    result = evaluate(obs.finish(), context, 1, "test")
    assert "corner235_missing_on_acan" in {finding["code"] for finding in result["findings"]}


  def test_secondary_panda_relay_fault_has_finding(self):
    obs = self.healthy()
    obs.add_panda(9.99, [{"ignition": True}, {"relayFault": True}])
    result = self.result(obs)
    assert result["status"] == "health_fault"
    assert "health_relayFault" in {finding["code"] for finding in result["findings"]}

  def test_secondary_panda_invalid_safety_rx_has_finding(self):
    obs = self.healthy()
    obs.add_panda(9.99, [{"ignition": True}, {"safetyRxChecksInvalid": True}])
    result = self.result(obs)
    assert "health_safetyRxChecksInvalid" in {finding["code"] for finding in result["findings"]}

  def test_corner235_missing_warning_requires_fresh_acan(self):
    context = {"recognition": "recognized", "cpFresh": False, "activeCameraScc": False,
               "cpTopology": {"ecan": 1, "acan": 0, "cam": 2}, "settings": {"EnableCornerRadar": 1}}
    result = evaluate(self.healthy().finish(), context, 1, "test")
    assert result["evidence"]["corner235ByBus"] == {"0": 0, "1": 0, "2": 0}
    assert "corner235_missing_on_acan" not in {finding["code"] for finding in result["findings"]}


def test_saved_ioniq9_values_get_read_only_vehicle_and_adas_guidance():
  settings = {"CanfdHDA2": 0, "SpeedFromPCM": 2, "HyundaiCameraSCC": 3, "EnableRadarTracks": 0}
  context = {"platform": "HYUNDAI_IONIQ_9", "selectedConnection": "adas", "settings": settings}
  result = evaluate({}, context, 1, "test")
  assert [(row["param"], row["current"], row["action"], row["recommended"])
          for row in result["findings"] if row["code"].endswith("_mismatch")] == [
    ("CanfdHDA2", 0, "reselect_vehicle", None),
    ("SpeedFromPCM", 2, "reselect_vehicle", None),
    ("HyundaiCameraSCC", 3, "use_preset", None),
  ]
  assert settings == {"CanfdHDA2": 0, "SpeedFromPCM": 2, "HyundaiCameraSCC": 3, "EnableRadarTracks": 0}


def test_healthy_camera_bus_with_vehicle_default_difference_changes_observed_to_mismatch():
  observations = TestRules().healthy().finish()
  observations["streams"] = {(2 if bus == 1 else bus, address, size): stream
                             for (bus, address, size), stream in observations["streams"].items()}
  settings = {"CanfdHDA2": 1, "SpeedFromPCM": 0, "HyundaiCameraSCC": 1, "EnableRadarTracks": 0}
  context = {"platform": "HYUNDAI_IONIQ_9", "selectedConnection": "adas",
             "recognition": "recognized", "settings": settings}
  assert evaluate(observations, context, 1, "matching")["status"] == "observed"
  settings["SpeedFromPCM"] = 2
  result = evaluate(observations, context, 1, "mismatch")
  assert result["health"]["status"] == "healthy"
  assert result["evidence"]["sccControlBuses"] == [2]
  assert result["status"] == "mismatch"
  assert any(row["code"] == "vehicle_default_mismatch" and row["param"] == "SpeedFromPCM"
             for row in result["findings"])



def test_legacy_method_and_restored_unknown_have_distinct_adas_guidance(tmp_path, monkeypatch):
  from openpilot.common.params import Params
  from openpilot.selfdrive.hioniq_setup.cars import CONNECTION_METHOD_PARAM, IONIQ9, UNKNOWN_CONNECTION_METHOD
  from openpilot.selfdrive.ioniq9_link_check import daemon

  params = Params(str(tmp_path / "params"))
  params.put("CarSelected3", IONIQ9)
  params.put_int("CanfdHDA2", 1)
  params.put_int("SpeedFromPCM", 0)
  params.put_int("HyundaiCameraSCC", 0)
  params.put_int("EnableRadarTracks", 0)
  monkeypatch.setattr(daemon, "publisher_epoch", lambda _: None)
  runtime = daemon.RuntimeContext(params)
  observations = TestRules().healthy().finish()

  # An upgrade has no method key. Preserve the guidance it received before
  # connection-method tracking existed, including an empty legacy value.
  for saved in (None, ""):
    if saved is not None:
      params.put(CONNECTION_METHOD_PARAM, saved)
    context = runtime()
    assert context["selectedConnection"] == "adas"
    result = evaluate(observations, context, 1, "legacy")
    assert any(row["code"] == "adas_setting_mismatch" and row["param"] == "HyundaiCameraSCC"
               for row in result["findings"])

  # A backup without provenance receives an explicit unknown marker from the
  # restore path, so its deliberate stock-like settings stay read-only.
  params.put(CONNECTION_METHOD_PARAM, UNKNOWN_CONNECTION_METHOD)
  context = runtime()
  assert context["selectedConnection"] is None
  result = evaluate(observations, context, 1, "restored")
  assert not any(row["code"] == "adas_setting_mismatch" for row in result["findings"])
  assert params.get("HyundaiCameraSCC") == 0
