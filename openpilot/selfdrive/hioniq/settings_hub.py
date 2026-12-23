"""The comma's settings on the phone: the list with the car's values, and changes both ways.

  app -> car  {"type": "subscribeSettings"}                              once per connection; without it nothing below is sent
              {"type": "setSetting", "id", "key", "value", "base"}       base: the value the app last got from the car
  car -> app  {"type": "settings", "full", "items": [...], "acks": [{"id", "ok", "reason"}]}

An item is store.item(): all the app needs to draw it, so a new setting needs no app change. full replaces the whole
list, otherwise items replace the ones with their key. A refused change comes with the current item. The rules are the
registry's (oniq/settings/registry.py) and the one write is store.change(). Values are only what is on disk.

Costs nothing without a subscriber. With one, a stat of each settings file every POLL_S, off the event loop, and a read
only of a file that changed.
"""
from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from openpilot.common.swaglog import cloudlog
from openpilot.oniq.settings import store
from openpilot.oniq.settings.registry import BRIDGE_OFF, NOT_SAVED
from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, load_translations

POLL_S = 0.25
MAX_ID = 64


def korean() -> Callable[[str], str]:
  """The app is Korean whatever language the comma shows."""
  try:
    texts, _ = load_translations(Path(str(TRANSLATIONS_DIR)) / "app_ko.po")
  except Exception:
    cloudlog.exception("hioniq settings: no Korean texts")
    texts = {}
  return lambda text: texts.get(text) or text


class Client:
  """One subscribed phone: what it still has to be told, merged, so a slow phone only gets the newest values."""

  def __init__(self, ws: Any) -> None:
    self.ws = ws
    self.full = False
    self.items: dict[str, dict] = {}
    self.acks: list[dict] = []
    self.wake = asyncio.Event()
    self.task: asyncio.Task | None = None

  def take(self) -> str:
    message = {"type": "settings", "full": self.full, "items": list(self.items.values()), "acks": self.acks}
    self.full, self.items, self.acks = False, {}, []
    self.wake.clear()
    return json.dumps(message, ensure_ascii=False, separators=(",", ":"))

  async def pump(self) -> None:
    try:
      while True:
        await self.wake.wait()
        await self.ws.send_str(self.take())
    except (ConnectionResetError, RuntimeError, OSError):
      pass  # the connection's own loop ends it


class SettingsHub:
  """One per bridge; it outlives the sessions, which are rebuilt with every drive."""

  def __init__(self, params: Any, poll_s: float = POLL_S) -> None:
    self.params = params
    self.poll_s = poll_s
    self._clients: dict[Any, Client] = {}
    self._reader: store.ParamsReader | None = None
    self._tr: Callable[[str], str] | None = None
    self._latest: dict[str, dict] = {}  # as last read, in display order
    self._items: dict[str, dict] = {}  # as last told
    self._lock = asyncio.Lock()  # a change's result is told before the next one starts
    self._files = threading.Lock()  # a session ending cancels the waiting task, not its worker thread
    self._watching: asyncio.Task | None = None

  def messages(self, ws: Any, other: Callable[[str], Any] | None) -> Callable[[str], Awaitable[Any]]:
    """The connection's text handler: settings messages here, anything else to `other`."""
    async def on_text(text: str) -> Any:
      if "Setting" in text:
        try:
          request = json.loads(text)
        except (ValueError, RecursionError):
          return None
        kind = request.get("type") if isinstance(request, dict) else None
        if kind == "subscribeSettings":
          await self._subscribe(ws)
          return None
        if kind == "setSetting":
          await self._set(ws, request)
          return None
      reply = other(text) if other is not None else None
      return await reply if isinstance(reply, Awaitable) else reply
    return on_text

  def leave(self, ws: Any) -> None:
    client = self._clients.pop(ws, None)
    if client is not None and client.task is not None:
      client.task.cancel()
    if not self._clients and self._watching is not None:
      self._watching.cancel()
      self._watching = None

  async def _subscribe(self, ws: Any) -> None:
    if ws in self._clients:
      return
    async with self._lock:
      await asyncio.to_thread(self._read)
      self._tell()
      if ws.closed:
        return
      client = self._clients[ws] = Client(ws)
      client.full, client.items = True, dict(self._items)
      client.wake.set()
      client.task = asyncio.create_task(client.pump())
    if self._watching is None:
      self._watching = asyncio.create_task(self._watch())

  async def _set(self, ws: Any, request: dict) -> None:
    client = self._clients.get(ws)
    ident = request.get("id")
    if client is None or request.keys() != {"type", "id", "key", "value", "base"} or not isinstance(ident, str):
      return
    if len(ident) > MAX_ID or not ident.isascii():  # it goes back in the ack: half a surrogate pair could not be sent
      return
    async with self._lock:
      reason = await asyncio.to_thread(self.change, request["key"], request["value"], request["base"])
      self._tell()
      if reason is not None and isinstance(request["key"], str) and request["key"] in self._items:
        client.items[request["key"]] = self._items[request["key"]]
      client.acks.append({"id": ident, "ok": reason is None, "reason": reason or ""})
      client.wake.set()

  async def _watch(self) -> None:
    while True:
      await asyncio.sleep(self.poll_s)
      try:
        async with self._lock:
          await asyncio.to_thread(self._read)
          self._tell()
      except Exception:
        cloudlog.exception("hioniq settings: read failed")

  # in a worker thread

  def _read(self) -> None:
    with self._files:
      self._refresh()

  def _refresh(self) -> store.ParamsReader:
    if self._tr is None:
      self._tr = korean()
    if self._reader is None:
      self._reader = store.ParamsReader(self.params)
    if self._reader.refresh():
      self._latest = {item["key"]: item for item in store.items(self._reader, self._tr)}
    return self._reader

  def change(self, key: Any, value: Any, base: Any) -> str | None:
    """None when stored, else why not, in Korean."""
    with self._files:
      ctx = self._refresh().ctx  # the rules look at now, not at the last poll
      try:
        reason = store.change(self.params, ctx, key, value, base) if ctx.flag("HioniqFrame") else BRIDGE_OFF
      except (OSError, RuntimeError):
        cloudlog.exception("hioniq settings: could not be written")
        reason = NOT_SAVED
      self._refresh()
      return self._tr(reason) if reason and self._tr is not None else reason

  # on the event loop

  def _tell(self) -> None:
    items, told = self._latest, self._items
    if items is told:
      return
    full = list(items) != list(told)
    changed = {key: item for key, item in items.items() if full or item != told[key]}
    self._items = items
    for client in self._clients.values():
      if full:
        client.full, client.items = True, dict(items)
      elif changed:
        client.items.update(changed)
      else:
        continue
      client.wake.set()
