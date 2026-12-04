"""One switch: LanguageSetting = main_ko | main_en moves the screen text, soundd's voice and carrot web together."""
import pytest

from openpilot.common.params import Params
from openpilot.system.ui.lib import ionpilot_lang as lang
from openpilot.system.ui.lib.multilang import Multilang

BOTH = [(lang.KO, "ko", "sounds", "오닉파일럿"), (lang.EN, "en", "sounds_eng", "ONIQPILOT")]


def test_the_two_values_are_what_the_phone_wizard_writes():
  assert (lang.KO, lang.EN) == ("main_ko", "main_en") and lang.CHOICES == (lang.KO, lang.EN)


@pytest.mark.parametrize("raw,expected", [(None, "main_ko"), ("", "main_ko"), ("main_ko", "main_ko"), ("ko", "main_ko"), ("ja", "main_ko"),
                                          ("main_en", "main_en"), ("en", "main_en"), (b"main_en", "main_en"), ("en-US", "main_en"),
                                          ("MAIN_EN", "main_en")])
def test_any_stored_form_reads_as_one_of_the_two(raw, expected):
  assert lang.normalize(raw) == expected


def test_only_the_two_values_can_be_written():
  params = Params()
  for value in lang.CHOICES:
    lang.write(params, value)
    assert params.get("LanguageSetting") == value
  for bad in ("ko", "en", "main_ja", "", None):
    with pytest.raises(ValueError):
      lang.write(params, bad)
  assert params.get("LanguageSetting") == "main_en", "a refused write leaves the stored choice alone"


def test_an_unreadable_params_is_korean():
  class Broken:
    def get(self, *_, **__):
      raise RuntimeError("no params library yet")
  assert lang.read(Broken()) == lang.KO


def test_the_picker_names_each_language_in_its_own_words():
  assert lang.NAME == {"main_ko": "한국어", "main_en": "English"}


@pytest.mark.parametrize("stored,code,sound_dir,brand", BOTH)
def test_screen_text_follows_the_param(stored, code, sound_dir, brand):
  Params().put("LanguageSetting", stored)
  ml = Multilang()
  ml.setup()
  assert ml.language == code
  assert lang.brand_name(stored) == brand
  # an ONIQPILOT msgid: Korean has a translation, English draws the msgid itself
  assert ml.tr("check now") == ("지금 확인" if code == "ko" else "check now")
  assert ml.tr("ionpilot update") == ("오닉파일럿\n업데이트" if code == "ko" else "ONIQPILOT update")


@pytest.mark.parametrize("stored,code,sound_dir,brand", BOTH)
def test_soundd_follows_the_param(stored, code, sound_dir, brand):
  from openpilot.selfdrive.ui.soundd import read_sound_language_setting, sound_asset_dir_for_language
  params = Params()
  params.put("LanguageSetting", stored)
  assert params.get("SoundLanguageSetting", return_default=True) == "auto"
  assert sound_asset_dir_for_language(read_sound_language_setting(params)) == sound_dir


@pytest.mark.parametrize("stored,code,sound_dir,brand", BOTH)
def test_carrot_web_sound_follows_the_param(stored, code, sound_dir, brand):
  from openpilot.selfdrive.carrot.server.features.web_sound import _sound_directory
  params = Params()
  params.put("LanguageSetting", stored)
  assert _sound_directory(params) == sound_dir


@pytest.mark.parametrize("stored,code,sound_dir,brand", BOTH)
def test_the_cluster_and_navigation_accept_both_values(stored, code, sound_dir, brand):
  import sys
  from pathlib import Path
  sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "carrot/cluster"))
  from cluster_display import normalize_cluster_language
  assert normalize_cluster_language(stored) == code
  assert stored.replace("main_", "") == code  # navd: the Mapbox language parameter


# The picker's logic (no drawing): what a tap writes, when the UI restarts, and following an outside write.

def test_a_pick_writes_the_choice_and_restarts_the_ui_once_the_language_differs():
  from openpilot.selfdrive.ui.ionpilot_language import choose
  params, restarts = Params(), []
  assert choose(params, lang.EN, loaded="ko", offroad=True, restart=lambda: restarts.append(1)) is True
  assert (params.get("LanguageSetting"), restarts) == ("main_en", [1])
  # the same language the screen already shows: stored explicitly, nothing to restart
  assert choose(params, lang.KO, loaded="ko", offroad=True, restart=lambda: restarts.append(2)) is True
  assert (params.get("LanguageSetting"), restarts) == ("main_ko", [1])


def test_a_pick_is_refused_onroad_or_for_any_other_value():
  from openpilot.selfdrive.ui.ionpilot_language import choose
  params, restarts = Params(), []
  lang.write(params, lang.KO)
  assert choose(params, lang.EN, loaded="ko", offroad=False, restart=lambda: restarts.append(1)) is False
  assert choose(params, "main_ja", loaded="ko", offroad=True, restart=lambda: restarts.append(1)) is False
  assert (params.get("LanguageSetting"), restarts) == ("main_ko", [])


def test_the_screen_follows_a_language_written_from_outside():
  from openpilot.selfdrive.ui.ionpilot_language import LanguageWatcher
  params, now = Params(), [0.0]
  lang.write(params, lang.KO)
  watcher = LanguageWatcher(params, loaded="ko", clock=lambda: now[0])
  assert watcher.changed(offroad=True) is False
  lang.write(params, lang.EN)  # the phone wizard
  now[0] = 0.2
  assert watcher.changed(offroad=True) is False, "polled about once a second, not every frame"
  now[0] = 1.5
  assert watcher.changed(offroad=False) is False, "never restarts the screen while driving"
  now[0] = 3.0
  assert watcher.changed(offroad=True) is True
  lang.write(params, lang.KO)
  now[0] = 5.0
  assert watcher.changed(offroad=True) is False, "back to what the screen shows"


def test_restarted_ui_applies_the_new_locale_before_initializing_the_window(monkeypatch):
  from types import SimpleNamespace

  from openpilot.selfdrive.ui import ui

  params = Params()
  params.put("LanguageSetting", lang.KO)
  inherited = Multilang()
  inherited.setup()
  assert inherited.tr("language") == "언어"
  params.put("LanguageSetting", lang.EN)
  calls = []

  def init_window(_):
    assert inherited.language == "en"
    assert inherited.tr("language") == "language"
    # An external write during startup still differs from the language this window loaded.
    params.put("LanguageSetting", lang.KO)

  monkeypatch.setattr(ui, "multilang", inherited)
  monkeypatch.setattr(ui, "ui_state", SimpleNamespace(params=params, started=False, update=lambda: None, is_offroad=lambda: True))
  monkeypatch.setattr(ui, "DisplayScheduler", lambda *args, **kw: SimpleNamespace(update=lambda *args, **kw: None))
  monkeypatch.setattr(ui, "gc", SimpleNamespace(disable=lambda: None))
  monkeypatch.setattr(ui, "set_core_affinity", lambda _: None)
  monkeypatch.setattr(ui, "ensure_ui_sched_other", lambda: None)
  monkeypatch.setattr(ui, "MainLayout", lambda: None)
  monkeypatch.setattr(ui, "MiciMainLayout", lambda: None)
  monkeypatch.setattr(ui, "ImpactDashcamPrompt", lambda: None)
  monkeypatch.setattr(ui.gui_app, "init_window", init_window)
  monkeypatch.setattr(ui.gui_app, "render", lambda: iter((False,)))
  monkeypatch.setattr(ui.gui_app, "request_close", lambda: calls.append("restart"))
  ui.main()
  assert calls == ["restart"]


def test_the_stock_picker_stores_the_form_every_reader_knows():
  ml = Multilang()
  ml.change_language("en")
  assert Params().get("LanguageSetting") == "main_en" and ml.language == "en"
  ml.change_language("main_ko")
  assert Params().get("LanguageSetting") == "main_ko" and ml.language == "ko"


@pytest.mark.parametrize("stored,bullet", [(lang.KO, "· {}"), (lang.EN, "- {}")])
def test_the_update_notes_bullet_is_a_glyph_the_language_has(stored, bullet):
  """The English atlas has no middle dot: the note bullet is a msgid, so English draws a hyphen."""
  Params().put("LanguageSetting", stored)
  ml = Multilang()
  ml.setup()
  assert ml.tr("- {}") == bullet


@pytest.mark.parametrize("fixed,pick,after", [
  ("ko", lang.EN, "auto"), ("main_en", lang.KO, "auto"), ("zh-CHS", lang.KO, "auto"), ("en", lang.KO, "auto"),
  ("ko", lang.KO, "ko"), ("main_ko", lang.KO, "main_ko"), ("en-US", lang.EN, "en-US"),
  ("auto", lang.EN, "auto"), ("", lang.EN, ""),
])
def test_a_pick_resets_a_fixed_voice_language_that_differs(fixed, pick, after):
  """SoundLanguageSetting overrides LanguageSetting for the voice; a fixed one of another language would defeat the pick."""
  params = Params()
  params.put("SoundLanguageSetting", fixed)
  lang.write(params, pick)
  assert (params.get("SoundLanguageSetting") or "") == after
  assert params.get("LanguageSetting") == pick


def test_the_picker_and_the_web_toggle_both_make_the_voice_follow():
  from openpilot.selfdrive.carrot.server.services import web_settings
  from openpilot.selfdrive.ui.ionpilot_language import choose
  from openpilot.selfdrive.ui.soundd import read_sound_language_setting, sound_asset_dir_for_language
  params = Params()
  params.put("SoundLanguageSetting", "ko")
  assert choose(params, lang.EN, loaded="ko", offroad=True, restart=lambda: None)
  assert sound_asset_dir_for_language(read_sound_language_setting(params)) == "sounds_eng"
  params.put("SoundLanguageSetting", "en")
  assert web_settings._apply_device_language("ko") == "ko"
  assert sound_asset_dir_for_language(read_sound_language_setting(params)) == "sounds"
