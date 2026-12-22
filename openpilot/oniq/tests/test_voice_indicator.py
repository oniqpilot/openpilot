from openpilot.oniq.voice_indicator import PULSE_NS, STALE_NS, VoiceIndicator


def test_heartbeat_refresh_pause_and_expiry(tmp_path):
  path = tmp_path / "voice"
  indicator = VoiceIndicator(path)
  start = 10_000_000_000
  assert indicator.status(start) == ("", 0)
  path.write_text(f"L {start} 0")
  assert indicator.status(start + 250_000_000) == ("listening", 0)
  paused = start + 2_000_000_000
  path.write_text(f"P {paused} 0")
  assert indicator.status(paused) == ("paused", 0)
  assert indicator.status(paused + STALE_NS - 1) == ("paused", 0)
  assert indicator.status(paused + STALE_NS) == ("", 0)


def test_sent_pulse_expires_without_hiding_listening(tmp_path):
  path = tmp_path / "voice"
  sent = 10_000_000_000
  path.write_text(f"L {sent} {sent}")
  indicator = VoiceIndicator(path)
  assert indicator.status(sent) == ("listening", 1)
  assert indicator.status(sent + PULSE_NS // 2) == ("listening", 0.5)
  assert indicator.status(sent + PULSE_NS) == ("listening", 0)


def test_invalid_future_and_missing_snapshots_stay_hidden(tmp_path):
  path = tmp_path / "voice"
  indicator = VoiceIndicator(path)
  for i, data in enumerate(("garbage", "Z 1 0", "L 999999999999 0"), 1):
    path.write_text(data)
    assert indicator.status(i * 1_000_000_000) == ("", 0)
  path.unlink()
  assert indicator.status(4_000_000_000) == ("", 0)
