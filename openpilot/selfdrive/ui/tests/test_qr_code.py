from types import SimpleNamespace

import numpy as np
import pyray as rl
import qrcode

from openpilot.selfdrive.ui.widgets.qr_code import QRCodeTexture

PAYLOAD = "ionview://connect?u=ws%3A%2F%2F10.0.0.5%3A8765%2F&t=Qm3x-T9pL_aZ2kVw"


def test_qr_texture_polarity_and_quiet_zone(monkeypatch):
  uploaded = []

  def capture(image):
    rgba = rl.ffi.buffer(image.data, image.width * image.height * 4)
    uploaded.append(np.frombuffer(bytes(rgba), dtype=np.uint8).reshape(image.height, image.width, 4))
    return SimpleNamespace(id=1)

  monkeypatch.setattr(rl, "load_texture_from_image", capture)
  monkeypatch.setattr(rl, "set_texture_filter", lambda *_: None)
  monkeypatch.setattr(rl, "is_window_ready", lambda: False)

  qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
  qr.add_data(PAYLOAD)
  qr.make(fit=True)
  legacy = qr.make_image(fill_color="black", back_color="white").convert("RGBA")

  assert QRCodeTexture().set_data(PAYLOAD)
  assert QRCodeTexture(light_on_dark=True).set_data(PAYLOAD)
  default, inverted = uploaded
  assert default.tobytes() == legacy.tobytes()
  modules = default[:, :, 0] == 0
  assert np.all(inverted[modules] == (255, 255, 255, 255))
  assert np.all(inverted[~modules] == (0, 0, 0, 0))
  for edge in (inverted[:40], inverted[-40:], inverted[:, :40], inverted[:, -40:]):
    assert not edge.any()
  for edge in (inverted[40], inverted[-41], inverted[:, 40], inverted[:, -41]):
    assert edge[:, 3].any()
