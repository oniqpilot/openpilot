"""Explicit integration suite for an already built link_check_ring.so."""

import ctypes

import pytest

from openpilot.cereal import log
from openpilot.selfdrive.ioniq9_link_check.capture import CanDecoder, CaptureLimit, MAX_FRAMES, ring_library


def event_data(inputs, valid=True):
  event = log.Event.new_message(logMonoTime=1_000_000_000, valid=valid)
  frames = event.init("can", len(inputs))
  for frame, (source, address, length) in zip(frames, inputs, strict=True):
    frame.src, frame.address, frame.dat = source, address, bytes(length)
  return event.to_bytes()


def read(raw):
  return CanDecoder(ring_library()).read(ctypes.create_string_buffer(raw), len(raw))


def test_capture_extracts_only_exact_dlc_rx_signatures():
  valid_frames = [(1, 0x1A0, 32), (6, 0x161, 32), (2, 0x421, 8), (0, 0x12A, 16)]
  excluded = [(0x81, 0x1A0, 32), (0xC1, 0x1A0, 32), (3, 0x1A0, 32),
              (1, 0x1A0, 24), (0, 0x7DF, 8), (1, 0x18DA0001, 32)]
  stamp, valid, frames = read(event_data(valid_frames + excluded))
  assert stamp == 1_000_000_000 and valid and list(frames) == valid_frames


def test_invalid_can_envelope_does_not_report_frames():
  _, valid, frames = read(event_data([(1, 0x1A0, 32)], valid=False))
  assert not valid and not list(frames)


def test_native_decoder_rejects_oversized_event_and_wrong_service():
  with pytest.raises(CaptureLimit, match="capture_queue_limit"):
    read(event_data([(1, 0x1A0, 32)] * (MAX_FRAMES + 1)))
  wrong_service = log.Event.new_message(valid=True)
  wrong_service.init("pandaStates", 1)
  with pytest.raises(CaptureLimit, match="invalid_telemetry"):
    read(wrong_service.to_bytes())
