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
  from openpilot.selfdrive.ui.mici.layouts.settings.settings import SettingsBigButton
  from openpilot.selfdrive.ui.mici.widgets.button import BigToggle, GreyBigButton

  monkeypatch.setattr(type(gui_app), "big_ui", staticmethod(lambda: False))
  for attr, value in (("_width", 536), ("_height", 240), ("_scaled_width", 536), ("_scaled_height", 240), ("_scale", 1)):
    monkeypatch.setattr(gui_app, attr, value)
  set_flags = rl.set_config_flags
  monkeypatch.setattr(rl, "set_config_flags", lambda flags: set_flags(flags | rl.ConfigFlags.FLAG_WINDOW_HIDDEN))
  previous = multilang.language
  multilang.change_language("ko", persist=False)
  gui_app.init_window("mici Korean catalog", font_weights=(FontWeight.BOLD, FontWeight.DISPLAY, FontWeight.ROMAN))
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
