import itertools
import math
import string

import pytest

from openpilot.oniq.boot.spinner_status import (DEFAULT_LABEL, GLYPHS, SWING_DEGREES, SWING_PERIOD, SpinnerStatus,
                                                indeterminate_span, swing_angle, wrap_words)

def test_spinner_starts_with_the_english_label_from_params(monkeypatch, tmp_path):
  from openpilot.common.params import Params
  from openpilot.oniq.boot import spinner

  monkeypatch.setenv("PARAMS_ROOT", str(tmp_path))
  Params().put("LanguageSetting", "main_en")
  monkeypatch.setattr(spinner, "load_font", lambda: None)
  monkeypatch.setattr(spinner, "start_ip_monitor", lambda: None)
  assert spinner.Spinner().status.label == "Getting ready"


# Every human-written message the build, eGPU model and registration code sends to the spinner today.
KNOWN_MESSAGES = [
  "USB eGPU big model\nChecking precompiled model",
  "USB eGPU big model\nDownloading precompiled model 40%",
  "USB eGPU big model\nValidating precompiled model",
  "USB eGPU big model\nWaiting for USB · 07s",
  "USB eGPU big model\nChecking GPU · 2/6 · up to 30s",
  "USB eGPU transient readiness error: GPU check timed out; retrying in 3s (2/6)",
  "USB eGPU not ready for optional model compilation: 12V / PCIe not ready",
  "USB eGPU big model\nCompiling · 03:12 · keep ignition on",
  "USB eGPU PCIe link not ready; retrying in 2s (1/6)",
  "USB eGPU model unavailable; using the internal model",
  "Repairing empty build files; retrying without cache",
  "SCons cache lock failed; cache preserved. Reboot to let the launcher repair /data/scons_cache, or check for another running build.",
  "USB eGPU model\nDownloading 55%",
  "USB eGPU model\nWaiting for network (network); retrying in 30s",
  "USB eGPU model\nchecking model and runtime package",
  "USB eGPU model\ninstalling verified eGPU runtime package",
  "USB eGPU model\nverified model and runtime installed; used on next model start",
  "USB eGPU model\ncompiled",
  "USB eGPU model\nready",
  "USB eGPU model\nmodel rejected after an earlier runtime failure; see diagnostic report",
  "registering device",
  "registering device - serial: 1a2b3c4d, IMEI: (0123456789, 9876543210)",
]


def feed(status: SpinnerStatus, message: str) -> SpinnerStatus:
  # The spinner process reads its stdin line by line, so a message with "\n" arrives as several lines.
  for line in message.split("\n"):
    status.feed(line)
  return status


def test_numeric_line_sets_the_bar():
  status = SpinnerStatus()
  status.feed("40")
  assert status.progress == 40
  assert status.label == DEFAULT_LABEL
  status.feed("250")
  assert status.progress == 100


@pytest.mark.parametrize("raw", [
  "SETLEN=1 panda/crypto/sign.py panda/board/obj/bootstub.panda.bin.signed",
  "clang++ -o openpilot/selfdrive/ui/qt/ui.o -c -std=c++1z openpilot/selfdrive/ui/qt/ui.cc",
  "scons: Building targets ...",
  "Removed empty build output: openpilot/common/params.o",
  "checking out openpilot/third_party",
  "installing openpilot/tools/foo.py",
])
def test_raw_build_output_is_never_shown(raw):
  status = SpinnerStatus()
  status.feed("10")
  status.feed(raw)
  assert (status.progress, status.label, status.detail, status.error) == (10, DEFAULT_LABEL, "", [])


def test_build_sequence_keeps_bar_and_hides_commands():
  status = SpinnerStatus()
  for line in ("0", "scons: Reading SConscript files ...", "35", "gcc -c foo.c", "40"):
    status.feed(line)
  assert status.progress == 40
  assert status.label == DEFAULT_LABEL
  assert not status.error


def test_new_stage_without_numbers_makes_the_bar_indeterminate():
  status = SpinnerStatus()
  status.feed("100")
  feed(status, "USB eGPU big model\nCompiling · 03:12 · keep ignition on")
  assert status.progress is None
  assert status.label == "eGPU 모델 컴파일 중 · 03:12 · 시동을 켜 두세요"


def test_download_stage_carries_its_percentage():
  status = feed(SpinnerStatus(), "USB eGPU big model\nDownloading precompiled model 40%")
  assert (status.label, status.progress) == ("eGPU 모델 받는 중", 40)
  feed(status, "USB eGPU big model\nDownloading precompiled model 41%")
  assert (status.label, status.progress) == ("eGPU 모델 받는 중", 41)


def test_repeated_stage_keeps_known_progress():
  status = SpinnerStatus()
  feed(status, "USB eGPU model\nDownloading 55%")
  feed(status, "USB eGPU model")
  assert status.progress == 55


def test_error_is_shown_in_full():
  message = "SCons cache lock failed; cache preserved. Reboot to let the launcher repair /data/scons_cache, or check for another running build."
  status = SpinnerStatus()
  status.feed("30")
  status.feed(message)
  assert status.error == [message]
  assert status.label == "빌드 캐시를 쓸 수 없어요"


def test_next_stage_clears_an_error():
  status = SpinnerStatus()
  status.feed("SCons cache lock failed; cache preserved.")
  status.feed("Repairing empty build files; retrying without cache")
  assert status.error == []
  assert status.label == "빈 빌드 파일 정리 · 다시 빌드 중"


def test_registration_keeps_device_identifiers():
  status = feed(SpinnerStatus(), "registering device - serial: 1a2b3c4d, IMEI: (0123456789, 9876543210)")
  assert status.label == "기기 등록 중"
  assert status.detail == "serial: 1a2b3c4d, IMEI: (0123456789, 9876543210)"


@pytest.mark.parametrize("message", KNOWN_MESSAGES)
def test_every_known_message_gets_a_korean_label(message):
  status = feed(SpinnerStatus(), message)
  assert status.label != DEFAULT_LABEL
  assert any("가" <= c <= "힣" for c in status.label)


@pytest.mark.parametrize("message", KNOWN_MESSAGES)
def test_shown_text_only_uses_loaded_glyphs(message):
  # The spinner runs before SCons builds the Korean atlas, so it loads exactly these glyphs from the TTF.
  status = feed(SpinnerStatus(), message)
  shown = status.label + status.detail + "".join(status.error) + DEFAULT_LABEL
  assert set(shown) <= GLYPHS


def test_swing_turns_left_and_right_around_upright():
  assert swing_angle(0.0) == pytest.approx(0.0)
  assert swing_angle(SWING_PERIOD / 4) == pytest.approx(SWING_DEGREES)
  assert swing_angle(3 * SWING_PERIOD / 4) == pytest.approx(-SWING_DEGREES)
  assert swing_angle(1.234 + SWING_PERIOD) == pytest.approx(swing_angle(1.234))
  assert 15.0 <= SWING_DEGREES <= 25.0
  assert 1.6 <= SWING_PERIOD <= 2.0


def test_swing_is_smooth_at_the_spinner_frame_rate():
  frame = 1 / 20
  samples = [swing_angle(i * frame) for i in range(int(3 * SWING_PERIOD / frame))]
  assert max(abs(a) for a in samples) <= SWING_DEGREES + 1e-9
  assert max(abs(b - a) for a, b in itertools.pairwise(samples)) < 5.0
  # It eases: slower near the ends than through upright.
  assert abs(swing_angle(SWING_PERIOD / 4) - swing_angle(SWING_PERIOD / 4 - frame)) < \
         abs(swing_angle(frame) - swing_angle(0.0))


def test_indeterminate_bar_stays_inside_the_track_and_moves():
  spans = [indeterminate_span(i / 20) for i in range(80)]
  for start, end in spans:
    assert 0.0 <= start < end <= 1.0
    assert end - start == pytest.approx(spans[0][1] - spans[0][0])
  assert min(s for s, _ in spans) == pytest.approx(0.0, abs=0.02)
  assert max(e for _, e in spans) == pytest.approx(1.0, abs=0.02)


def test_indeterminate_bar_follows_the_wheel():
  # Moving right while the wheel turns right reads as one motion.
  t = SWING_PERIOD / 8
  assert swing_angle(t) > 0
  assert indeterminate_span(t)[0] > indeterminate_span(0.0)[0]
  assert math.isclose(sum(indeterminate_span(0.0)), 1.0)


def test_error_wrap_keeps_every_character():
  message = "SCons cache lock failed. Reboot to let the launcher repair /data/scons_cache/a_very_long_path_without_spaces, now."
  lines = wrap_words(message, len, 20)
  assert all(len(line) <= 20 for line in lines)
  assert "".join(lines).replace(" ", "") == message.replace(" ", "")
  assert wrap_words("one\ntwo", len, 20) == ["one", "two"]


# English: the same messages and rules, read from LanguageSetting = main_en.

EN_DEFAULT = "Getting ready"


def test_english_default_label_and_korean_stays_the_default():
  assert SpinnerStatus().label == DEFAULT_LABEL
  assert SpinnerStatus(language="main_ko").label == DEFAULT_LABEL
  assert SpinnerStatus(language="main_en").label == EN_DEFAULT


@pytest.mark.parametrize("message", KNOWN_MESSAGES)
def test_every_known_message_gets_an_ascii_english_label(message):
  status = feed(SpinnerStatus(language="main_en"), message)
  shown = status.label + status.detail
  assert status.label != EN_DEFAULT
  assert shown.isascii(), "the English atlas has no middle dot, arrow or ellipsis"
  assert not any("가" <= c <= "힣" for c in shown)


@pytest.mark.parametrize("message", KNOWN_MESSAGES)
def test_both_languages_label_the_same_message_in_the_same_way(message):
  ko, en = feed(SpinnerStatus(), message), feed(SpinnerStatus(language="main_en"), message)
  assert (ko.progress, ko.detail, ko.error) == (en.progress, en.detail, en.error)


def test_english_labels_fill_in_their_numbers():
  status = feed(SpinnerStatus(language="main_en"), "USB eGPU big model\nCompiling · 03:12 · keep ignition on")
  assert status.label == "Compiling eGPU model - 03:12 - keep the ignition on"
  status = feed(SpinnerStatus(language="main_en"), "registering device - serial: 1a2b3c4d")
  assert (status.label, status.detail) == ("Registering device", "serial: 1a2b3c4d")


def _fields(template: str) -> list[str]:
  return sorted(name for _, name, _, _ in string.Formatter().parse(template) if name)


def test_every_rule_has_an_english_label_with_the_same_fields():
  from openpilot.oniq.boot.spinner_status import _RULES
  assert _RULES
  for pattern, _kind, ko, en in _RULES:
    assert en.isascii() and en.strip() and ko != en, pattern.pattern
    assert _fields(ko) == _fields(en), pattern.pattern


@pytest.mark.parametrize("language,heartbeat,motto", [
  ("main_ko", "eGPU 모델 컴파일 중 · 03:12 · 시동을 켜 두세요", "품질 검사 중"),
  ("main_en", "Compiling eGPU model - 03:12 - keep the ignition on", "Checking quality"),
])
def test_pcie_retry_restores_build_motto_after_compile_heartbeat(language, heartbeat, motto):
  status = SpinnerStatus(language=language)
  status.feed("93")
  feed(status, "USB eGPU big model\nCompiling · 03:12 · keep ignition on")
  assert status.build_caption() == heartbeat

  status.feed("USB eGPU PCIe link not ready; retrying in 2s (1/6)")
  assert status.build_caption() == motto


def test_registration_status_is_the_caption_until_progress_arrives():
  status = SpinnerStatus(language="main_en")
  status.feed("registering device - serial: ABC")
  assert status.build_caption() == "Registering device"
  status.feed("40")
  assert status.build_caption() != "Registering device"
