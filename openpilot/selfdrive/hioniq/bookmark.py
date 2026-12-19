"""A bookmark from the Hioniq car screen: the app's bookmark button becomes openpilot's standard userBookmark.

The bridge does not publish it. msgq has one publisher per service: the UI already holds the userBookmark and
bookmarkButton publishers for its whole life (selfdrive/ui/*/layouts/main.py _on_bookmark_clicked), and a second
publisher would take the queue over, so the UI's next swipe would raise MultiplePublishersError
(msgq_repo/msgq/msgq.cc msgq_init_publisher, msgq_msg_send). The bridge also publishes nothing by design
(tests/test_read_only.py). So the request goes through a Param and the UI sends it the way a swipe does:

  app  --{"type":"bookmark"} on the authenticated WebSocket-->  bridged: BookmarkRequests (rate limit)
       <--{"type":"bookmarkAck","ok":true|false} on the same socket (the app says 「북마크 저장」 only on ok)
  bridged --Params HioniqBookmarkRequest = [CLOCK_MONOTONIC ms, ...] (the recent requests)--> UI: BookmarkTick
       --> _on_bookmark_clicked() once per request --> bookmarkButton + userBookmark --> selfdrived "Bookmark Saved",
       loggerd keeps the segment.

The Param is a list, not one slot, so a request the UI has not read yet is never overwritten by the next one; the UI
keeps the newest time it has handled and sends every fresh, newer entry.

Nothing here touches CAN or any other process's state.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from openpilot.common.swaglog import cloudlog

MESSAGE = '{"type":"bookmark"}'  # the one text the app sends (BridgeClient.BOOKMARK_MESSAGE); anything else is dropped
ACK_OK = '{"type":"bookmarkAck","ok":true}'  # the reply to MESSAGE once the request is written for the UI
ACK_FAIL = '{"type":"bookmarkAck","ok":false}'  # the reply when it is not (rate limit, write failed)
CAPABILITY = "bookmark.v1"  # advertised in Hioniq-Capabilities so the app knows this bridge accepts it and acks
KEY = "HioniqBookmarkRequest"  # JSON list of CLOCK_MONOTONIC ms, oldest first; cleared on manager start and onroad
MIN_INTERVAL_S = 1.5  # across every client; below the app's 2 s debounce, so a press the app toasts as saved is never
# dropped here because its frame arrived a little sooner than the previous one
FRESH_MS = 5000  # the UI ignores a request older than this (a UI that was not ticking, or a restart)
MAX_KEPT = 8  # requests kept in the Param; at 1.5 s apart that covers more than FRESH_MS
POLL_S = 0.25


def monotonic_ms() -> int:
  """CLOCK_MONOTONIC in ms: the bridge and the UI run on one device, so both read the same clock."""
  return time.monotonic_ns() // 1_000_000


def _times(value: Any) -> list[int]:
  """The Param's request times, or [] for anything that is not a list of ints (an old INT value included)."""
  if not isinstance(value, list):
    return []
  return [int(t) for t in value if isinstance(t, int) and not isinstance(t, bool)]


class BookmarkRequests:
  """The bridge side: the WebSocket text callback for every client of every session. Only exactly MESSAGE counts and
  gets an ack (the returned reply); the token was checked at the upgrade, before any frame could arrive. Never raises
  into the connection."""

  def __init__(self, params: Any, clock_ms: Callable[[], int] = monotonic_ms, min_interval_s: float = MIN_INTERVAL_S) -> None:
    self.params = params
    self.clock_ms = clock_ms
    self.min_interval_ms = int(min_interval_s * 1000)
    self._last_ms: int | None = None
    self._kept: list[int] = []
    self.accepted = 0

  def __call__(self, text: str) -> str | None:
    if text != MESSAGE:
      return None
    now = self.clock_ms()
    if self._last_ms is not None and now - self._last_ms < self.min_interval_ms:
      cloudlog.info("hioniq bridge: bookmark request inside the rate limit, dropped")
      return ACK_FAIL
    kept = [t for t in self._kept if now - t <= FRESH_MS][-(MAX_KEPT - 1):] + [now]
    try:
      self.params.put("HioniqBookmarkRequest", kept)  # stock put is asynchronous: never blocks the event loop
    except Exception:
      cloudlog.exception("hioniq bridge: bookmark request could not be written")
      return ACK_FAIL
    self._last_ms, self._kept = now, kept
    self.accepted += 1
    cloudlog.info("hioniq bridge: bookmark requested")
    return ACK_OK


class BookmarkTick:
  """The UI side, a nav stack tick: polls the Param every POLL_S and calls `on_bookmark` (the layout's own swipe
  handler) once for each request newer than the newest one handled, while onroad and while fresh. What is in the Param
  when the UI starts is never replayed."""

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
    self._handled = max(self._read(), default=None)

  def _read(self) -> list[int]:
    try:
      return _times(self.params.get(KEY))
    except Exception:
      return []

  def __call__(self) -> None:
    try:
      if self.clock_ms() < self._next_ms:
        return
      times = self._read()
      now = self.clock_ms()  # after the read: a request written during it is never in the future
      self._next_ms = now + self.poll_ms
      new = [t for t in times if (self._handled is None or t > self._handled) and t <= now]
      if not new:
        return
      self._handled = max(new)
      started = self.started()
      for t in new:
        if not started or now - t > self.fresh_ms:
          cloudlog.info("hioniq bookmark request ignored (offroad or stale)")
          continue
        self.on_bookmark()
        cloudlog.info("hioniq bookmark sent as userBookmark")
    except Exception:
      cloudlog.exception("hioniq bookmark tick failed")  # never take the UI down for a bookmark
