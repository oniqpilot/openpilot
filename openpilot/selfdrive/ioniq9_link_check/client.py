"""Synchronous local API. Call from a web executor thread, never the UI loop."""
import json
import socket

from openpilot.selfdrive.ioniq9_link_check.broker import MAX_JSON_BYTES, SOCKET_PATH


def request(operation="status", socket_path=SOCKET_PATH, timeout=1.0):
  if operation not in ("start", "status", "clear"):
    raise ValueError("unsupported link check operation")
  with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
    connection.settimeout(timeout)
    connection.connect(socket_path)
    connection.sendall(json.dumps({"operation": operation}).encode() + b"\n")
    raw = bytearray()
    while b"\n" not in raw:
      chunk = connection.recv(1024)
      if not chunk:
        raise ConnectionError("incomplete broker response")
      raw.extend(chunk)
      if len(raw) > MAX_JSON_BYTES + 2048:
        raise ValueError("broker response too large")
    return json.loads(raw)
