import base64
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import hud_protocol as p
from hud_camera import preview_nv12, WIDTH, HEIGHT


def test_preview_preserves_full_camera_field_and_uv_order():
  width, height, stride = WIDTH * 2, HEIGHT * 2, WIDTH * 2 + 16
  y = np.arange(height * stride, dtype=np.uint8).reshape(height, stride)
  uv = np.zeros((height // 2, stride), np.uint8)
  uv[:, 0::2] = 71
  uv[:, 1::2] = 183
  frame = SimpleNamespace(width=width, height=height, stride=stride, uv_offset=height * stride,
                          data=y.tobytes() + uv.tobytes() + b'padding beyond NV12 planes')
  out = np.frombuffer(preview_nv12(frame), np.uint8)
  np.testing.assert_array_equal(out[:WIDTH * HEIGHT].reshape(HEIGHT, WIDTH), y[::2, :width:2])
  assert np.all(out[WIDTH * HEIGHT::2] == 71)
  assert np.all(out[WIDTH * HEIGHT + 1::2] == 183)


def test_stale_and_oversized_display_data_are_not_shown(tmp_path, monkeypatch):
  path = tmp_path / 'hud'
  monkeypatch.setattr(p, 'HUD_PACKET', path)
  monkeypatch.setattr(p.time, 'monotonic', lambda: 10.)
  for data in (p.HEADER.pack(9.) + b'{"version":1}', b'x' * (p.MAX_HUD_BYTES + 20), b'bad'):
    path.write_bytes(data)
    monkeypatch.setattr(p, '_next_snapshot_read', 0.)
    assert p.read_snapshot() is None
  path.write_bytes(p.HEADER.pack(9.9) + json.dumps({'version':1, 'params':{}}).encode())
  monkeypatch.setattr(p, '_next_snapshot_read', 0.)
  assert p.read_snapshot()[1]['version'] == 1


def test_publisher_does_not_replay_stale_or_duplicate_snapshots(tmp_path, monkeypatch):
  publisher = object.__new__(p.Publisher)
  publisher.path = tmp_path / 'publisher'
  publisher.last_sent = 0.
  monkeypatch.setattr(p.time, 'monotonic', lambda: 10.)
  assert publisher.packet() is None
  publisher.path.write_bytes(p.HEADER.pack(9.9) + b'latest')
  assert publisher.packet() == b'latest'
  assert publisher.packet() is None
  publisher.path.write_bytes(p.HEADER.pack(8.) + b'stale')
  assert publisher.packet() is None
  publisher.path.write_bytes(p.HEADER.pack(9.99) + b'x' * (96 * 1024 + 1))
  assert publisher.packet() is None


def test_vehicle_model_setting_reaches_the_jetson_renderer(monkeypatch):
  # Vehicle Params -> published snapshot -> Jetson DisplayParams -> the cluster's own setting reader.
  import hud
  import hud_signal
  from openpilot.common import indicator_display, jetlink_status
  from openpilot.common import params as params_module
  sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'openpilot/selfdrive/carrot/cluster'))
  from main import ClusterVehicleModelModeParamReader

  assert 'ClusterHudVehicleModels' in p.PARAMS
  monkeypatch.setattr(jetlink_status, 'badge', lambda: None)
  monkeypatch.setattr(hud_signal, 'signal_packet', lambda now: None)
  monkeypatch.setattr(indicator_display, 'current', lambda: None)
  vehicle = {}
  builder = object.__new__(p.SnapshotBuilder)
  builder.__dict__.update(
    sm=SimpleNamespace(update=lambda _: None, updated=dict.fromkeys(p.SERVICES, False), recv_time={}, logMonoTime={},
                       valid={}, alive={}),
    params=SimpleNamespace(get=vehicle.get), cached={}, settings={}, next_params=0., next_send=0.,
    host_release=None, camera=None, nav_map=None, network=SimpleNamespace(address=lambda: None))
  monkeypatch.setattr(builder, 'camera_previews', lambda: {})
  monkeypatch.setattr(params_module, 'Params', hud.DisplayParams)

  for stored, expected in ((0, 0), (1, 1), (0, 0)):
    vehicle['ClusterHudVehicleModels'] = stored  # INT params come back as int from the vehicle's Params
    builder.next_params = builder.next_send = 0.
    record = json.loads(builder.packet())
    monkeypatch.setattr(hud, 'read_snapshot', lambda record=record: (0., record))
    assert ClusterVehicleModelModeParamReader().read() == expected
