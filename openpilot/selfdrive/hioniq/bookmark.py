"""A bookmark from the Hioniq car screen: the app's bookmark button becomes openpilot's standard userBookmark.

The bridge does not publish it. msgq has one publisher per service: the UI already holds the userBookmark and
bookmarkButton publishers for its whole life (selfdrive/ui/*/layouts/main.py _on_bookmark_clicked), and a second
publisher would take the queue over, so the UI's next swipe would raise MultiplePublishersError
(msgq_repo/msgq/msgq.cc msgq_init_publisher, msgq_msg_send). The bridge also publishes nothing by design
(tests/test_read_only.py). So the request goes through a Param and the UI sends it the way a swipe does:

  app  --{"type":"bookmark"} on the authenticated WebSocket-->  bridged: BookmarkRequests (rate limit)
       --Params HioniqBookmarkRequest = CLOCK_MONOTONIC ms-->     UI: BookmarkTick  -->  _on_bookmark_clicked()
       --> bookmarkButton + userBookmark --> selfdrived "Bookmark Saved", loggerd keeps the segment.

Nothing here touches CAN or any other process's state.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from openpilot.common.swaglog import cloudlog

MESSAGE = '{"type":"bookmark"}'  # the one text the app sends (BridgeClient.BOOKMARK_MESSAGE); anything else is dropped
CAPABILITY = "bookmark.v1"  # advertised in Hioniq-Capabilities so the app knows this bridge accepts it
KEY = "HioniqBookmarkRequest"  # CLOCK_MONOTONIC ms of the accepted request; cleared on manager start and onroad
MIN_INTERVAL_S = 1.5  # across every client; below the app's 2 s debounce, so a press the app toasts as saved is never
# dropped here because its frame arrived a little sooner than the previous one
FRESH_MS = 5000  # the UI ignores a request older than this (a UI that was not ticking, or a restart)
POLL_S = 0.25


def monotonic_ms() -> int:
  """CLOCK_MONOTONIC in ms: the bridge and the UI run on one device, so both read the same clock."""
  return time.monotonic_ns() // 1_000_000


class BookmarkRequests:
  """The bridge side: the WebSocket text callback for every client of every session. Only exactly MESSAGE counts; the
  token was checked at the upgrade, before any frame could arrive. Never raises into the connection."""

  def __init__(self, params: Any, clock_ms: Callable[[], int] = monotonic_ms, min_interval_s: float = MIN_INTERVAL_S) -> None:
    self.params = params
    self.clock_ms = clock_ms
    self.min_interval_ms = int(min_interval_s * 1000)
    self._last_ms: int | None = None
    self.accepted = 0

  def __call__(self, text: str) -> bool:
    if text != MESSAGE:
      return False
    now = self.clock_ms()
    if self._last_ms is not None and now - self._last_ms < self.min_interval_ms:
      cloudlog.info("hioniq bridge: bookmark request inside the rate limit, dropped")
      return False
    self._last_ms = now
    try:
      self.params.put("HioniqBookmarkRequest", now)  # stock put is asynchronous: never blocks the event loop
    except Exception:
      cloudlog.exception("hioniq bridge: bookmark request could not be written")
      return False
    self.accepted += 1
    cloudlog.info("hioniq bridge: bookmark requested")
    return True


class BookmarkTick:
  """The UI side, a nav stack tick: polls the Param every POLL_S and calls `on_bookmark` (the layout's own swipe
  handler) once for each new, fresh request while onroad. The value seen at start is never replayed."""

  def __init__(self, on_bookmark: Callable[[], None], started: Callable[[], bool], params: Any = None,
               clock_ms: Callable[[], int] = monotonic_ms, poll_s: float = POLL_S, fresh_ms: int = FRESH_MS) -> None:
    if params is None:
      from openpilot.common.params import Params
      params = Params()
    self.params = params
    self.on_bookmark = on_bookmark
    self.started = started
    self.clock_ms = clock_ms
    self.poll_ms = int(poll_s * 1000)
    self.fresh_ms = fresh_ms
    self._next_ms = 0
    self._seen = self._read()

  def _read(self) -> int | None:
    try:
      value = self.params.get(KEY)
      return int(value) if value is not None else None
    except Exception:
      return None

  def __call__(self) -> None:
    try:
      now = self.clock_ms()
      if now < self._next_ms:
        return
      self._next_ms = now + self.poll_ms
      value = self._read()
      if value is None or value == self._seen:
        return
      self._seen = value
      if not self.started() or not 0 <= now - value <= self.fresh_ms:
        cloudlog.info("hioniq bookmark request ignored (offroad or stale)")
        return
      self.on_bookmark()
      cloudlog.info("hioniq bookmark sent as userBookmark")
    except Exception:
      cloudlog.exception("hioniq bookmark tick failed")  # never take the UI down for a bookmark
