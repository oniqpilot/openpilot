from openpilot.oniq.voice_indicator import POLL_NS, PULSE_NS, STALE_NS, VoiceIndicator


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


def test_wake_ack_then_idle_and_pause(tmp_path):
  path = tmp_path / "voice"
  indicator = VoiceIndicator(path)
  now = 10_000_000_000
  for state, expected, sent in (("L", "listening", 0), ("W", "awake", 0),
                                ("L", "listening", now + 2 * POLL_NS), ("P", "paused", 0)):
    path.write_text(f"{state} {now} {sent}")
    result, pulse = indicator.status(now)
    assert result == expected
    assert pulse == (1.0 if sent else 0.0)
    now += POLL_NS


def test_awake_visible_within_poll_bound(tmp_path):
  path = tmp_path / "voice"
  indicator = VoiceIndicator(path)
  now = 10_000_000_000
  path.write_text(f"L {now} 0")
  assert indicator.status(now) == ("listening", 0)
  path.write_text(f"W {now} 0")
  assert indicator.status(now + POLL_NS - 1) == ("listening", 0)
  assert indicator.status(now + POLL_NS) == ("awake", 0)
