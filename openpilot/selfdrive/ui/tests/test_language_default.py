"""ionpilot is for Korean drivers: a fresh install starts in Korean, and a language the user picked stays."""
import pytest

from openpilot.common.params import Params
from openpilot.system.ui.lib.multilang import Multilang


def test_the_default_is_korean_in_the_form_every_reader_knows():
  # "main_ko", not "ko": carrot_serv only maps "main_ko", the others strip "main_"
  assert Params().get_default_value("LanguageSetting") == "main_ko"


def test_unset_reads_as_korean():
  assert Params().get("LanguageSetting") is None
  assert Multilang().language == "ko"


@pytest.mark.parametrize("stored,language", [("en", "en"), ("main_en", "en"), ("main_ko", "ko"), ("ko", "ko"), ("ja", "ja")])
def test_an_explicit_choice_stays(stored, language):
  Params().put("LanguageSetting", stored)
  assert Multilang().language == language


def test_the_manager_fills_korean_on_a_fresh_install():
  """manager_init writes each unset key's default; this is its loop."""
  params = Params()
  for k in params.all_keys():
    default_value = params.get_default_value(k)
    if default_value is not None and params.get(k) is None:
      params.put(k, default_value)
  assert params.get("LanguageSetting") == "main_ko"


def test_carrot_readers_agree_on_korean():
  from openpilot.selfdrive.carrot.server.features.web_sound import _sound_directory
  from openpilot.selfdrive.carrot.server.services.device_info import DEVICE_SETTING_DEFAULTS
  from openpilot.selfdrive.ui.soundd import read_sound_language_setting, sound_asset_dir_for_language
  params = Params()
  assert DEVICE_SETTING_DEFAULTS["LanguageSetting"] == "main_ko"
  assert sound_asset_dir_for_language(read_sound_language_setting(params)) == "sounds"
  assert _sound_directory(params) == "sounds"


def test_an_explicit_english_choice_survives_the_managers_default_fill():
  from openpilot.system.ui.lib import ionpilot_lang
  params = Params()
  ionpilot_lang.write(params, ionpilot_lang.EN)
  for k in params.all_keys():
    default_value = params.get_default_value(k)
    if default_value is not None and params.get(k) is None:
      params.put(k, default_value)
  assert params.get("LanguageSetting") == "main_en"
  assert Multilang().language == "en"
