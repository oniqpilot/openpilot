"""Metadata for the existing cereal msgq files. No registration or creation."""

import os
import struct
import sys


def ring_path(service):
  prefix = os.environ.get("OPENPILOT_PREFIX")
  directory = "/tmp" if sys.platform == "darwin" else "/dev/shm"
  return f"{directory}/msgq_{prefix + '/' if prefix else ''}{service}"


def publisher_epoch(service):
  # write_uid is the third uint64_t in msgq_header_t, covered by the native ABI assertion.
  try:
    fd = os.open(ring_path(service), os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
      uid = struct.unpack("=Q", os.pread(fd, 8, 16))[0]
      return (os.fstat(fd).st_ino, uid) if uid else None
    finally:
      os.close(fd)
  except (OSError, struct.error):
    return None
