"""Stock-navi items on the driving screen (selfdrive/ui/mici/onroad/oniq_navi_hud.py), built from OniqNavi field names."""
from types import SimpleNamespace as NS

from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.ui.mici.onroad.oniq_navi_hud import SPOT_CAMERA, SPOT_SCHOOL, NaviView, distance_text, navi_view


def spot(valid=False, distance=0.0, kph=0, onPath=True):
  return NS(valid=valid, distance=distance, kph=kph, kind=0, onPath=onPath)


def navi(**over):
  base = {
    "enabled": True, "error": "",
    "hda": NS(valid=False, limitKph=0, linkClass=0, frwInfo=0, mapSource=0, tunnel=False),
    "guidance": NS(valid=False, state=0, pathIndex=0),
    "nextTurn": NS(valid=False, direction=0, distance=0.0),
    "clusterSign": NS(valid=False, kph=0), "statusSign": NS(valid=False, kph=0),
    "camera": spot(), "bump": spot(), "schoolZone": spot(),
    "curve": NS(valid=False, distance=0.0, curvature=0.0, refKph=0.0, roadAllowed=False),
  }
  base.update(over)
  return NS(**base)


class TestNaviView(OpenpilotTestCase):
  def test_nothing_valid_shows_nothing(self):
    self.assertEqual(navi_view(navi()), NaviView())
    self.assertEqual(navi_view(None), NaviView())

  def test_disabled_or_errored_shows_nothing(self):
    self.assertEqual(navi_view(navi(enabled=False, clusterSign=NS(valid=True, kph=60))), NaviView())
    self.assertEqual(navi_view(navi(error="boom", clusterSign=NS(valid=True, kph=60))), NaviView())

  def test_limit_priority_and_absent_is_not_zero(self):
    self.assertEqual(navi_view(navi(clusterSign=NS(valid=True, kph=80), statusSign=NS(valid=True, kph=60))).limit_kph, 80)
    self.assertEqual(navi_view(navi(statusSign=NS(valid=True, kph=60))).limit_kph, 60)
    hda = NS(valid=True, limitKph=50, linkClass=0, frwInfo=0, mapSource=0, tunnel=False)
    self.assertIsNone(navi_view(navi(hda=hda, camera=spot(True, 50, 50))).limit_kph)
    self.assertIsNone(navi_view(navi(clusterSign=NS(valid=True, kph=0))).limit_kph)  # valid but no limit
    self.assertIsNone(navi_view(navi(clusterSign=NS(valid=False, kph=80))).limit_kph)  # stale value ignored

  def test_turn_needs_guidance_and_range(self):
    turn = NS(valid=True, direction=1, distance=230.0)
    self.assertIsNone(navi_view(navi(nextTurn=turn)).turn)
    guided = NS(valid=True, state=1, pathIndex=0)
    self.assertEqual(navi_view(navi(nextTurn=turn, guidance=guided)).turn, ("right", 230.0))
    self.assertEqual(navi_view(navi(nextTurn=NS(valid=True, direction=0, distance=40.0), guidance=guided)).turn, ("left", 40.0))
    self.assertIsNone(navi_view(navi(nextTurn=NS(valid=True, direction=0, distance=-5.0), guidance=guided)).turn)  # just passed
    self.assertIsNone(navi_view(navi(nextTurn=NS(valid=True, direction=0, distance=1800.0), guidance=guided)).turn)

  def test_spot_nearest_wins_and_past_is_dropped(self):
    v = navi_view(navi(camera=spot(True, 400.0, 80), schoolZone=spot(True, 250.0, 30), bump=spot(True, 120.0)))
    self.assertEqual(v.spot, (SPOT_SCHOOL, 250.0, 30))
    assert v.bump is not None
    self.assertEqual(v.bump.distance, 120.0)
    v = navi_view(navi(camera=spot(True, 400.0, 80), schoolZone=spot(True, 250.0, 30)))
    self.assertEqual(v.spot, (SPOT_SCHOOL, 250.0, 30))
    self.assertEqual(navi_view(navi(camera=spot(True, 90.0, 60))).spot, (SPOT_CAMERA, 90.0, 60))
    self.assertIsNone(navi_view(navi(camera=spot(True, -12.0, 60))).spot)
    self.assertIsNone(navi_view(navi(bump=spot(True, 600.0))).bump)  # bump only inside 300 m

  def test_spot_off_path_hidden_while_route_guided(self):
    guided = NS(valid=True, state=1, pathIndex=0)
    self.assertIsNone(navi_view(navi(camera=spot(True, 90.0, 60, onPath=False), guidance=guided)).spot)
    self.assertIsNotNone(navi_view(navi(camera=spot(True, 90.0, 60, onPath=False))).spot)

  def test_curve_only_where_allowed(self):
    c = NS(valid=True, distance=200.0, curvature=0.01, refKph=75.4, roadAllowed=True)
    self.assertEqual(navi_view(navi(curve=c)).curve, (200.0, 75))
    self.assertIsNone(navi_view(navi(curve=NS(valid=True, distance=200.0, curvature=0.01, refKph=75.0, roadAllowed=False))).curve)

  def test_distance_text(self):
    self.assertEqual(distance_text(37.0), "37m")
    self.assertEqual(distance_text(234.0), "230m")
    self.assertEqual(distance_text(1250.0), "1.2km")


class TestHudFallback(OpenpilotTestCase):
  def test_only_metric_ioniq9_and_missing_service(self):
    from unittest.mock import Mock, patch
    from openpilot.selfdrive.ui.mici.onroad import oniq_hud

    cp = NS(carFingerprint="HYUNDAI_IONIQ_9")
    hud = Mock(on=True, _navi=Mock(return_value=None), _sign=None)
    with patch.object(oniq_hud, "ui_state") as ui, patch.object(oniq_hud, "HudSign") as reader:
      ui.started = ui.is_metric = True
      ui.sm.__getitem__.return_value = cp
      ui.sm.valid = {"carParams": True}
      ui.received_since_started.return_value = True
      reader.return_value.update.return_value = 50

      def shown():
        oniq_hud.OniqHudExtras.render_navi(hud, Mock())
        return hud._navi_hud.render.call_args.args[1].limit_kph

      self.assertEqual(shown(), 50)
      hud._navi.return_value = navi(clusterSign=NS(valid=True, kph=60))
      self.assertEqual(shown(), 60)
      ui.is_metric = False
      self.assertIsNone(shown())
      hud._navi.return_value = None
      self.assertIsNone(shown())
      ui.is_metric = True
      cp.carFingerprint = "other"
      self.assertIsNone(shown())
      reader.return_value.update.assert_called_once()

  def test_bump_visible_without_full_navigation_or_extras(self):
    from unittest.mock import Mock, patch
    from openpilot.selfdrive.ui.mici.onroad import oniq_hud

    published = navi(bump=spot(True, 28.0), camera=spot(True, 18.0, 50))
    hud = Mock(on=False, _show_navi=False, _navi=Mock(return_value=published))
    with patch.object(oniq_hud, "ui_state") as ui:
      ui.started = True
      oniq_hud.OniqHudExtras.render_navi(hud, Mock())
    view = hud._navi_hud.render.call_args.args[1]
    self.assertEqual(view.bump.distance, 28.0)
    self.assertIsNone(view.spot)

  def test_invalid_stale_or_future_service_is_unavailable(self):
    from unittest.mock import MagicMock, patch
    from openpilot.selfdrive.ui.mici.onroad import oniq_hud

    sm = MagicMock()
    hud = MagicMock()
    sm.alive = {"oniqNavi": True}
    sm.__getitem__.return_value = navi()
    now = 5_000_000_000
    with patch.object(oniq_hud.time, "monotonic_ns", return_value=now), patch.object(oniq_hud, "_navi_master", return_value=sm):
      for valid, age in ((False, 0), (True, -1), (True, 1_000_000_001), (True, 0)):
        sm.valid = {"oniqNavi": valid}
        sm.logMonoTime = {"oniqNavi": now - age}
        self.assertEqual(oniq_hud.OniqHudExtras._navi(hud) is not None, valid and age == 0)

  def test_one_can_subscription_across_service_toggles_offroad_and_new_widgets(self):
    from unittest.mock import Mock, patch
    from openpilot.oniq.navi import hud_sign
    from openpilot.selfdrive.ui.mici.onroad import oniq_hud

    hud_sign._can_socket.cache_clear()
    self.addCleanup(hud_sign._can_socket.cache_clear)
    with patch.object(oniq_hud, "ui_state") as ui, patch.object(hud_sign.messaging, "sub_sock") as subscribe:
      ui.sm.__getitem__.return_value = NS(carFingerprint="HYUNDAI_IONIQ_9")
      ui.sm.valid = {"carParams": True}
      ui.started = ui.is_metric = True
      ui.received_since_started.return_value = True
      subscribe.return_value.receive.return_value = None
      for i in range(40):
        ui.started_time = float(i)
        hud = Mock(on=True, _navi=Mock(return_value=None), _sign=None)
        for on, started, service in ((True, True, None), (True, True, navi()), (True, True, None),
                                     (False, True, None), (True, True, None), (True, False, None), (True, True, None)):
          hud.on, ui.started, hud._navi.return_value = on, started, service
          oniq_hud.OniqHudExtras.render_navi(hud, Mock())
      subscribe.assert_called_once_with("can", timeout=0)

  def test_service_subscriber_survives_failures_and_widget_rebuilds(self):
    from unittest.mock import Mock, patch
    from openpilot.selfdrive.ui.mici.onroad import oniq_hud

    for fails in (True, False):
      oniq_hud._navi_master.cache_clear()
      self.addCleanup(oniq_hud._navi_master.cache_clear)
      with patch.object(oniq_hud.messaging, "SubMaster") as subscribe, patch.object(oniq_hud.cloudlog, "exception"), \
           patch.object(oniq_hud, "report_read_failure"):
        if fails:
          subscribe.side_effect = oniq_hud.messaging.IpcError("setup")
        else:
          subscribe.return_value.update.side_effect = oniq_hud.messaging.IpcError("read")
        for _ in range(40):
          self.assertIsNone(oniq_hud.OniqHudExtras._navi(Mock()))
        subscribe.assert_called_once_with(["oniqNavi"])
