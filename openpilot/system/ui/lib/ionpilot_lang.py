"""The one language switch: LanguageSetting = main_ko | main_en.

Screen text (multilang), soundd's voice directory, carrot web and the build spinner all read this param.
The phone wizard and the device picker write the same two values and nothing else.
"""
KO = "main_ko"
EN = "main_en"
CHOICES = (KO, EN)  # the device picker's order

SOUND_AUTO = "auto"  # SoundLanguageSetting: the voice follows LanguageSetting

NAME = {KO: "한국어", EN: "English"}  # each language in its own words, never translated
BRAND = {KO: "오닉파일럿", EN: "ONIQPILOT"}


def _locale_tag(raw) -> str:
  if isinstance(raw, (bytes, bytearray, memoryview)):
    raw = bytes(raw).decode("utf-8", errors="replace")
  return str(raw or "").strip().lower().replace("_", "-").removeprefix("main-")


def normalize(raw) -> str:
  """Any stored form (main_en, en, en-US, bytes, unset, a stock language) as main_ko or main_en. Not English = Korean."""
  value = _locale_tag(raw)
  return EN if value == "en" or value.startswith("en-") else KO


def code_of(setting) -> str:
  """main_ko -> "ko", main_en -> "en": the key the translation tables use."""
  return normalize(setting).removeprefix("main_")


def read(params) -> str:
  """The stored language. Unset, or a Params that cannot be read this early in boot, is Korean."""
  try:
    return normalize(params.get("LanguageSetting", return_default=True))
  except Exception:  # noqa: BROAD_EXCEPT_OK - the spinner starts before the params library may exist
    return KO


def write(params, language: str) -> None:
  if language not in CHOICES:
    raise ValueError(f"LanguageSetting is {' or '.join(CHOICES)}, not {language!r}")
  params.put("LanguageSetting", language)
  # SoundLanguageSetting overrides LanguageSetting for the voice: a fixed language other than the pick would keep the old voice
  if voice_requires_reset(params.get("SoundLanguageSetting", return_default=True), language):
    params.put("SoundLanguageSetting", SOUND_AUTO)


def voice_requires_reset(fixed, language: str) -> bool:
  """A fixed voice language (not auto, not unset) that is not the picked one."""
  value = _locale_tag(fixed)
  if value in ("", SOUND_AUTO):
    return False
  code = _locale_tag(language)
  if code.startswith(("en-", "ko-")):
    code = code.split("-", 1)[0]
  return value != code and not value.startswith(code + "-")


def brand_name(language: str) -> str:
  return BRAND[normalize(language)]
