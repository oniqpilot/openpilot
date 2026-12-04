"""Recovery server: tmux logs leave the device only for an opt-in collector."""
from pathlib import Path

from openpilot.selfdrive.carrot.recovery import server as recovery


def forbid_network(monkeypatch):
  calls = []
  monkeypatch.setattr(recovery.urllib.request, "urlopen", lambda *args, **kwargs: calls.append(args))
  return calls


def test_server_tmux_log_is_disabled_by_default(monkeypatch, tmp_path):
  monkeypatch.delenv("ONIQPILOT_COLLECTOR_URL", raising=False)
  tmux_log = tmp_path / "tmux.log"
  tmux_log.write_bytes(b"tmux-data")
  calls = forbid_network(monkeypatch)
  monkeypatch.setattr(recovery, "TMUX_LOG_PATH", str(tmux_log))
  monkeypatch.setattr(recovery, "_capture_tmux_log", lambda path: Path(path).write_bytes(b"captured") and (0, ""))

  result = recovery._tool_action("server_tmux_log", {})

  assert result == {"ok": False, "configured": False, "error": recovery.UPLOAD_NOT_CONFIGURED, "file": "/download/tmux.log"}
  assert calls == []


def test_server_tmux_log_uses_only_the_configured_collector(monkeypatch, tmp_path):
  monkeypatch.setenv("ONIQPILOT_COLLECTOR_URL", "https://collector.invalid/")
  monkeypatch.delenv("ONIQPILOT_COLLECTOR_TOKEN", raising=False)
  tmux_log = tmp_path / "tmux.log"
  tmux_log.write_bytes(b"tmux-data")
  calls = []
  payload = {"tmux_why": "tmux_send", "dongle_id": "device-id"}
  monkeypatch.setattr(recovery, "TMUX_LOG_PATH", str(tmux_log))
  monkeypatch.setattr(recovery, "_tmux_upload_payload", lambda reason: payload)
  monkeypatch.setattr(recovery, "_post_json", lambda url, body: calls.append(url) or {
    "ok": True, "status": 200, "body": {"ok": True, "token": "session-token"},
  })
  monkeypatch.setattr(recovery, "_post_tmux_upload", lambda url, headers, body, raw: calls.append((url, headers, raw)) or {
    "ok": True, "status": 200,
  })

  assert recovery._send_tmux_destinations("tmux_send", str(tmux_log)) == {"ok": True, "error": ""}
  assert calls == [
    "https://collector.invalid/api/v1/session",
    ("https://collector.invalid/api/v1/tmux/upload", {"Authorization": "Bearer session-token"}, b"tmux-data"),
  ]


def test_recovery_support_notification_is_disabled_by_default(monkeypatch):
  monkeypatch.delenv("ONIQPILOT_WEBHOOK_URL", raising=False)
  monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://legacy.invalid/hook")
  calls = forbid_network(monkeypatch)

  assert recovery._send_support_webhook({"url": "https://tunnel.invalid", "pin": "1234"}) == {
    "configured": False, "ok": False, "skipped": True,
  }
  assert calls == []


def test_recovery_upload_sends_its_own_capture_not_the_shared_log(monkeypatch, tmp_path):
  monkeypatch.setenv("ONIQPILOT_COLLECTOR_URL", "https://collector.invalid")
  shared = tmp_path / "tmux.log"
  monkeypatch.setattr(recovery, "TMUX_LOG_PATH", str(shared))

  def capture(path=None):
    with open(path, "w", encoding="utf-8") as f:
      f.write("requested capture")
    return 0, ""

  sent = []

  def send(_base, _payload, raw):
    sent.append(raw)
    return {"ok": True}

  real_destinations = recovery._send_tmux_destinations

  def overwritten_meanwhile(reason, path):
    assert shared.read_text() == "requested capture"
    shared.write_text("an automatic diagnostic")
    return real_destinations(reason, path)

  monkeypatch.setattr(recovery, "_capture_tmux_log", capture)
  monkeypatch.setattr(recovery, "_send_tmux_collector", send)
  monkeypatch.setattr(recovery, "_send_tmux_destinations", overwritten_meanwhile)
  monkeypatch.setattr(recovery, "_tmux_upload_payload", lambda reason: {})
  assert recovery._tool_action("server_tmux_log", {})["ok"]
  assert sent == [b"requested capture"]


def test_recovery_upload_fails_without_sending_when_the_local_copy_cannot_be_saved(monkeypatch, tmp_path):
  monkeypatch.setenv("ONIQPILOT_COLLECTOR_URL", "https://collector.invalid")
  (tmp_path / "media").write_text("not a directory")
  monkeypatch.setattr(recovery, "TMUX_LOG_PATH", str(tmp_path / "media" / "tmux.log"))
  monkeypatch.setattr(recovery, "_capture_tmux_log", lambda path: Path(path).write_bytes(b"captured") and (0, ""))
  sent = []
  monkeypatch.setattr(recovery, "_send_tmux_destinations", lambda *args: sent.append(args))

  result = recovery._tool_action("server_tmux_log", {})

  assert not result["ok"] and "tmux log save failed" in result["error"]
  assert "file" not in result and sent == []
