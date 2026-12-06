"""Bounded, same-UID local RPC. The HTTPS app exposes only its explicit web operations."""
import json
import os
import socket
import struct
from pathlib import Path

ROOT = Path("/data/tailscale/managed")
SOCKET_PATH = ROOT / "manager.sock"
OWNER_SOCKET = ROOT / "owner.sock"
STATUS_PARAM = "OniqRemoteDebugStatus"
MAX_FRAME = 4096
LOCAL_COMMANDS = frozenset({"local_approve", "local_stop"})

WEB_COMMANDS = frozenset({"challenge", "claim", "status", "install", "cancel", "connect", "stop", "remove"})


def read_frame(sock):
  with sock.makefile("rb") as stream:
    data = stream.readline(MAX_FRAME + 1)
  if len(data) > MAX_FRAME or not data.endswith(b"\n"):
    raise ValueError("invalid frame")
  result = json.loads(data)
  if not isinstance(result, dict):
    raise ValueError("invalid object")
  return result


def send_frame(sock, value):
  data = json.dumps(value, separators=(",", ":")).encode()
  if len(data) >= MAX_FRAME:
    raise ValueError("invalid frame")
  sock.sendall(data + b"\n")


def peer_uid(sock):
  if hasattr(socket, "SO_PEERCRED"):
    return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
  # Darwin LOCAL_PEERCRED yields xucred: version, uid, group count, groups.
  cred = sock.getsockopt(0, 1, 76)
  version, uid = struct.unpack_from("II", cred)
  if version != 0:
    raise ValueError("unexpected credential version")
  return uid


def request(command, *, path=None, **data):
  if path is None:
    path = OWNER_SOCKET if command in LOCAL_COMMANDS else SOCKET_PATH
  with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
    client.settimeout(1.5)
    client.connect(os.fspath(path))
    if peer_uid(client) != os.getuid():
      raise OSError("unexpected manager peer")
    send_frame(client, {"command": command, **data})
    return read_frame(client)
