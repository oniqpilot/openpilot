"""The phone's side of the encrypted link for tests: TLS with the pinned certificate, then the secret."""
import socket
import ssl
import tempfile
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from unittest.mock import patch

import websocket

from openpilot.selfdrive.hioniq import link_identity, ws

V2 = ["Hioniq-Protocol-Min: 1", "Hioniq-Protocol-Max: 2"]


@cache
def identity() -> link_identity.Identity:
  """One for a whole test run, with the plain link still showing the scene."""
  return link_identity.ensure(Path(tempfile.mkdtemp()) / "link", had_token=True)


def client_context() -> ssl.SSLContext:
  context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
  context.check_hostname, context.verify_mode = False, ssl.CERT_NONE  # the pin below is the check
  return context


def bearer(link: link_identity.Identity) -> str:
  return f"Authorization: Bearer {link.secret}"


def connect(port: int, link: link_identity.Identity, headers=V2, secret: str | None = None) -> websocket.WebSocket:
  raw = client_context().wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=3))
  try:
    der = raw.getpeercert(binary_form=True)
    assert der is not None and link_identity.pin_of(der) == link.pin, "not the paired comma"
    phone = websocket.create_connection(f"wss://127.0.0.1:{port}/", timeout=3, socket=raw,
                                     header=[f"Authorization: Bearer {link.secret if secret is None else secret}", *headers])
  except BaseException:
    raw.close()
    raise
  return phone


@contextmanager
def many_connections():
  """For a test that connects more often than a phone would."""
  with patch.object(ws.HandshakeLimit, "ONE", (1000, 1.0)), patch.object(ws.HandshakeLimit, "TOTAL", (1000, 1.0)):
    yield
