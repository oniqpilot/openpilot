from types import SimpleNamespace

from openpilot.selfdrive.ui.mici.layouts.settings import hioniq
from openpilot.system.ui.lib.application import MouseEvent, MousePos


def test_physical_stop_press_and_release_dispatch_local_stop(monkeypatch, mocker):
  now = 100.0
  app = SimpleNamespace(width=536, mouse_events=[])
  state = SimpleNamespace(
    started=False,
    params_memory={hioniq.STATUS_PARAM: {"state": "connected", "stamp": now, "deadline": now + 60}},
    sm={"selfdriveState": SimpleNamespace(alertSize=SimpleNamespace(raw=0), alertStatus=SimpleNamespace(raw=0))},
  )
  monkeypatch.setattr(hioniq, "gui_app", app)
  monkeypatch.setattr(hioniq, "ui_state", state)
  monkeypatch.setattr(hioniq, "boot_time", lambda: now)
  request = mocker.patch.object(hioniq, "remote_debug_request", return_value={"ok": True})
  overlay = hioniq.RemoteDebugStopOverlay()
  try:
    position = MousePos(overlay._rect.x + overlay._rect.width / 2, overlay._rect.y + overlay._rect.height / 2)
    app.mouse_events.append(MouseEvent(position, 0, True, False, True, now))
    overlay.tick()

    assert overlay._visible
    assert not app.mouse_events
    request.assert_not_called()

    app.mouse_events.append(MouseEvent(position, 0, False, True, False, now + 0.1))
    overlay.tick()

    assert not app.mouse_events
    assert overlay._request is not None
    overlay._request.result(timeout=2)
    request.assert_called_once_with("local_stop")
  finally:
    overlay._executor.shutdown(wait=True)
