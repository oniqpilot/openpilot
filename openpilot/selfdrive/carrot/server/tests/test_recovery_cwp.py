"""The CarrotPilot CWP recovery push (device id + LAN IP) is removed."""
from openpilot.selfdrive.carrot.recovery import server as recovery


def test_recovery_has_no_cwp_push_surface():
  assert not [name for name in vars(recovery) if "cwp" in name.lower()]
  for source in (recovery.HTML_PAGE, recovery.RECOVERY_JS):
    assert "cwp" not in source.lower()
