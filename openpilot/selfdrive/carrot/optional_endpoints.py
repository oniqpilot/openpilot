"""Optional service endpoints.

This fork has no built-in telemetry, upload, notification or map host. Every
value below is empty unless the device owner sets the environment variable, so
nothing is sent anywhere by default. Automatic uploads were removed outright;
these only re-enable features the user triggers by hand.

Plugging in our own collector:
- manual uploads (dashcam, "send tmux log") work once COLLECTOR_URL_ENV points
  at a server speaking the protocol in web_upload.py;
- automatic diagnostics are only saved on the device. An opt-in sender would
  read /data/media/tmux.log after CarrotMan._finish_carrot_exception, and the
  reports process_crash.CrashCollector writes under REPORT_DIR.
"""
from __future__ import annotations

import os

# Base URL of our own collector (protocol: web_upload.py, /api/v1/...).
COLLECTOR_URL_ENV = "ONIQPILOT_COLLECTOR_URL"
COLLECTOR_TOKEN_ENV = "ONIQPILOT_COLLECTOR_TOKEN"
# Discord-compatible webhook for upload / diagnostic / remote support notices.
WEBHOOK_URL_ENV = "ONIQPILOT_WEBHOOK_URL"
# Page loaded by the opt-in KMap overlay. It receives the vehicle position.
KMAP_URL_ENV = "ONIQPILOT_KMAP_URL"

UPLOAD_NOT_CONFIGURED = f"외부 업로드가 꺼져 있습니다 ({COLLECTOR_URL_ENV} 미설정). 기기 안의 파일은 그대로 내려받을 수 있습니다."
WEBHOOK_NOT_CONFIGURED = f"외부 알림 전송이 꺼져 있습니다 ({WEBHOOK_URL_ENV} 미설정)."


def _env_url(name: str) -> str:
  value = os.environ.get(name, "").strip()
  return value if value.startswith(("http://", "https://")) else ""


def collector_url() -> str:
  return _env_url(COLLECTOR_URL_ENV).rstrip("/")


def collector_token() -> str:
  return os.environ.get(COLLECTOR_TOKEN_ENV, "").strip()


def webhook_url() -> str:
  return _env_url(WEBHOOK_URL_ENV)


def kmap_url() -> str:
  return _env_url(KMAP_URL_ENV)
