from types import SimpleNamespace

import pyray as rl

from openpilot.system.ui.lib.application import FontWeight, gui_app, is_mici_korean
from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, load_translations, multilang, tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets.label import MICI_KOREAN_MIN_SIZE, UnifiedLabel, gui_label


def assert_fit(label, max_lines):
  assert 0 < len(label.rendered_lines) <= max_lines
  assert label.get_content_height(int(label.rect.width), label.rect.height) <= label.rect.height + 0.01
  for line in label.rendered_lines:
    size = measure_text_cached(label._font, line, label._draw_size, label._spacing_pixels)
    assert size.x <= label.rect.width - 2 * label._text_padding + 0.01


def test_korean_catalog_renders_inside_mici_widgets(monkeypatch):
  from openpilot.selfdrive.ui.mici.layouts.settings.hioniq import _PairingCard
  from openpilot.selfdrive.ui.mici.layouts.settings.network.wifi_ui import WifiButton
  from openpilot.selfdrive.ui.mici.layouts.settings.settings import SettingsBigButton
  from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigToggle, GreyBigButton
  from openpilot.system.ui.lib.wifi_manager import Network, SecurityType
  from openpilot.system.ui.widgets.nav_widget import NAV_BAR_HEIGHT, NAV_BAR_MARGIN

  monkeypatch.setattr(type(gui_app), "big_ui", staticmethod(lambda: False))
  for attr, value in (("_width", 536), ("_height", 240), ("_scaled_width", 536), ("_scaled_height", 240), ("_scale", 1)):
    monkeypatch.setattr(gui_app, attr, value)
  set_flags = rl.set_config_flags
  monkeypatch.setattr(rl, "set_config_flags", lambda flags: set_flags(flags | rl.ConfigFlags.FLAG_WINDOW_HIDDEN))
  previous = multilang.language
  multilang.change_language("ko", persist=False)
  gui_app.init_window("mici Korean catalog", font_weights=(FontWeight.BOLD, FontWeight.DISPLAY, FontWeight.ROMAN, FontWeight.SEMI_BOLD))
  target = rl.load_render_texture(536, 240)
  try:
    translations, plurals = load_translations(TRANSLATIONS_DIR / "app_ko.po")
    texts = set(translations.values())
    texts.update(value for forms in plurals.values() for value in forms)
    korean = sorted(filter(is_mici_korean, texts))
    assert len(korean) > 300

    settings = SettingsBigButton("")
    toggle = BigToggle("")
    alert = GreyBigButton("", "")
    for text in korean:
      rl.begin_texture_mode(target)
      try:
        rl.clear_background(rl.BLACK)
        # Each PO translation is exercised in a compact title, a toggle, and a multiline description.
        for widget in (settings, toggle):
          widget.set_text(text)
          widget.render()
          assert_fit(widget._label, max(1, text.count("\n") + 1))
          assert widget._label._draw_size >= MICI_KOREAN_MIN_SIZE
          assert min(widget.rect.width, widget.rect.height) >= 48
        alert.set_value(text)
        alert.render()
        assert_fit(alert._sub_label, 5)
      finally:
        rl.end_texture_mode()

    rl.begin_texture_mode(target)
    try:
      for widget, key in ((settings, "firehose"), (toggle, "lane departure warnings")):
        widget.set_text(tr(key))
        widget.render()
        assert widget._label.rendered_lines == (tr(key),)
        assert_fit(widget._label, 1)
      toggle.set_text("공간이 아주 좁은 글자")
      toggle.render(rl.Rectangle(0, 0, 140, 80))
      assert toggle._label.rendered_lines[0].endswith("…")
      assert toggle._label._draw_size == MICI_KOREAN_MIN_SIZE
      assert_fit(toggle._label, 1)
      assert gui_label(rl.Rectangle(0, 0, 100, 22), "주소", 20) == "주소"

      from openpilot.selfdrive.ui.mici.onroad import calibration_progress
      with monkeypatch.context() as labels:
        rendered = []
        labels.setattr(calibration_progress, "gui_label", lambda *args, **kwargs: rendered.append(gui_label(*args, **kwargs)))
        calibration_progress.draw_calibration_progress(rl.Rectangle(0, 0, 536, 240), 100)
        assert rendered == ["100%", "보정 중"]

      commit = "커밋 1234567890"
      assert gui_label(rl.Rectangle(0, 0, 100, 30), commit, 19, elide_right=False) == commit
      assert gui_label(rl.Rectangle(0, 0, 100, 30), commit, 19).endswith("…")

      # Verify that both SSIDs retain their suffix and that it moves into the viewport.
      with monkeypatch.context() as clock:
        now = 0.0
        clock.setattr(rl, "get_time", lambda: now)
        wifi = SimpleNamespace(connected_ssid=None, connecting_to_ssid=None, is_connection_saved=lambda _: False)
        for ssid, rendered in (("가\n1", "가 / 1"), ("가\n2", "가 / 2")):
          wifi_button = WifiButton(Network(ssid, 80, SecurityType.WPA2, False), wifi)
          wifi_button.render()
          assert wifi_button._label.rendered_lines == (rendered,)
        for suffix in ("1", "2"):
          ssid = "가" + "W" * 28 + suffix
          wifi_button = WifiButton(Network(ssid, 80, SecurityType.WPA2, False), wifi)
          wifi_button.render()
          marquee = wifi_button._label
          marquee_width = marquee.rect.width
          assert marquee.rendered_lines == (ssid,)
          assert marquee.text_width > marquee_width
          now += 2.1
          wifi_button.render()
          for _ in range(2000):
            wifi_button.render()
            suffix_end = marquee.text_width + marquee._scroll_offset
            if 0 < suffix_end <= marquee_width - 20:
              break
          else:
            raise AssertionError(f"Marquee never showed the end of {ssid}")

      from openpilot.selfdrive.ui.hioniq_pairing import connect_url
      from openpilot.selfdrive.ui.mici.layouts.settings import hioniq

      addr, token = "192.0.2.17", "Qm3x-T9pL_aZ2kVw"
      view = SimpleNamespace(url=connect_url(addr, token), status="차를 켜면 시작돼요",
                             qr_unavailable_text="", addr=addr, token=token)
      card = _PairingCard(SimpleNamespace(view=view, refresh=lambda _: None))
      qr_rects, fields = [], []
      draw_qr = card._qr.render

      def record_label(rect, text, *args, **kwargs):
        fields.append((rect, gui_label(rect, text, *args, **kwargs)))
        return fields[-1][1]

      with monkeypatch.context() as draws:
        draws.setattr(card._qr, "render", lambda rect: qr_rects.append(rect) or draw_qr(rect))
        draws.setattr(hioniq, "gui_label", record_label)
        for y in (0, -25):
          fields.clear()
          card.render(rl.Rectangle(20, y, 496, 240))
          status = card._status
          qr = qr_rects.pop()
          assert qr.y == NAV_BAR_MARGIN + NAV_BAR_HEIGHT + 1
          assert qr.width == qr.height == y + 240 - qr.y
          quiet_zone = qr.height * card._qr.quiet_zone_fraction
          assert abs(status.rect.y - (qr.y + quiet_zone)) < 0.01
          assert status.rendered_lines == (view.status,)
          assert_fit(status, 3)
          assert [text for _, text in fields] == ["주소", "ws://192.0.2.17:8765"]
          assert_fit(card._manual, 1)
          assert card._manual.rendered_lines == ("직접 입력용 보기",)
          previous_rect = status.rect
          for field in [*(rect for rect, _ in fields), card._manual.rect]:
            assert field.x > qr.x + qr.width
            assert field.y >= previous_rect.y + previous_rect.height
            previous_rect = field
          assert abs(previous_rect.y + previous_rect.height - (qr.y + qr.height - quiet_zone)) < 0.01

      heading = "연결 상태\n네트워크 확인\n기기 설정"
      button = BigButton(heading, "연결됨")
      button.render()
      assert button._label.rendered_lines == tuple(heading.splitlines())
      assert button._sub_label.rendered_lines == ("연결됨",)
      assert_fit(button._label, 3)
      assert_fit(button._sub_label, 1)
      heading_bottom = button._label.rect.y + button._label.get_content_height(
        int(button._label.rect.width), button._label.rect.height)
      assert heading_bottom <= button._sub_label.rect.y + 0.01
      assert button._sub_label.rect.y + button._sub_label.rect.height <= button.rect.y + button.rect.height

      multilang.change_language("en", persist=False)
      label = UnifiedLabel("Firehose", font_size=64)
      label.render(rl.Rectangle(0, 0, 322, 134))
      assert label.rendered_lines == ("Firehose",)
      assert label._draw_size == 64
    finally:
      rl.end_texture_mode()
  finally:
    rl.unload_render_texture(target)
    gui_app.close()
    multilang.change_language(previous, persist=False)
