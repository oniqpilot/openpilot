"""ONIQPILOT names and logos on the device, driving HUD, external HUD, recovery page and web (unit 5a)."""
import re
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import numpy as np
import pytest
from PIL import Image

from openpilot.selfdrive.ui.layouts.home import HomeLayout
from openpilot.system.ui.lib import ionpilot_brand as brand
from openpilot.system.ui.lib.multilang import multilang

OPENPILOT = Path(__file__).resolve().parents[3]
ASSETS = OPENPILOT / "selfdrive/assets"
WEB = OPENPILOT / "selfdrive/carrot/web"

# CarrotPilot logo and mascot images. Nothing may load them and they are gone from the tree.
CARROT_LOGOS = ("icons/carrot_web.png", "img_spinner_comma.png", "img_spinner_track.png", "img_chffr_wheel.png",
                "carrot_wheel.png", "carrot_wheel_cap.png", "carrot_wheel_critical.png", "carrot_wheel_org.png",
                "carrot_cruse_gap_trimmed.png")
SOURCE_DIRS = ("selfdrive/ui", "system/ui", "selfdrive/carrot/cluster", "selfdrive/carrot/recovery",
               "selfdrive/carrot/web/src", "selfdrive/carrot/web/js", "selfdrive/carrot/web/css")
SOURCE_SUFFIXES = {".py", ".js", ".css", ".html"}


class FakeParams:
  def __init__(self, values):
    self.values = values

  def get(self, key):
    return self.values.get(key)


@pytest.mark.parametrize("language, name", [("ko", "오닉파일럿"), ("en", "ONIQPILOT")])
def test_big_home_header_names_ionpilot_and_keeps_the_version(monkeypatch, language, name):
  monkeypatch.setattr(multilang, "_language", language)
  layout = object.__new__(HomeLayout)
  description = "0.11.1 / release / 14e868f / Nov 28"
  layout.params = FakeParams({"UpdaterCurrentDescription": description})
  assert layout._get_version_text() == f"{name} {description}"
  layout.params = FakeParams({})
  assert layout._get_version_text() == name


def test_device_and_web_do_not_load_carrot_logos():
  sources = [p for d in SOURCE_DIRS for p in (OPENPILOT / d).rglob("*")
             if p.suffix in SOURCE_SUFFIXES and "tests" not in p.parts and "vendor" not in p.parts]
  sources.append(WEB / "index.html")
  found = [(p.relative_to(OPENPILOT).as_posix(), logo) for p in sources for logo in CARROT_LOGOS
           if logo in p.read_text(encoding="utf-8", errors="replace")]
  assert found == []
  left = [p.relative_to(OPENPILOT).as_posix() for root in (ASSETS, WEB / "assets") for p in root.rglob("*.png")
          if any(p.as_posix().endswith(logo) for logo in CARROT_LOGOS)]
  assert left == []


def test_hud_icons_exist(monkeypatch):
  monkeypatch.syspath_prepend(str(OPENPILOT / "selfdrive/carrot/cluster"))  # the cluster imports its siblings by name
  import cluster_renderer as cluster
  for path in (cluster.LFA_ICON_PATH, cluster.FOLLOW_VEHICLE_ICON_PATH, ASSETS / "ionpilot/symbol-mono.png",
               ASSETS / "ionpilot/symbol-small.png"):
    assert path.is_file(), path


@pytest.mark.parametrize("lat_active,torque,critical,expected", [
  (False, 0.0, False, brand.INK),
  (False, 1.0, True, brand.WARN),
  (True, 0.2, False, brand.OK),
  (True, 1.0, False, brand.WARN),
  (True, 0.2, True, brand.WARN),
])
def test_driving_wheel_keeps_its_state_colours_in_brand_colours(lat_active, torque, critical, expected):
  assert brand.wheel_tint(lat_active, torque, critical) == expected


def test_driving_wheel_blends_from_ok_to_warn_with_torque():
  mid = brand.wheel_tint(True, 0.875, False)
  assert all(min(a, b) <= m <= max(a, b) for a, b, m in zip(brand.OK, brand.WARN, mid, strict=True))
  assert mid not in (brand.OK, brand.WARN)


def test_tpms_car_has_no_carrot_on_the_roof():
  pixels = np.asarray(Image.open(OPENPILOT / "selfdrive/carrot/cluster/assets/images/tpms_toy_car.png").convert("RGBA")).astype(int)
  r, g, b, a = pixels[..., 0], pixels[..., 1], pixels[..., 2], pixels[..., 3]
  orange = (a > 128) & (r > 180) & (g < 160) & (b < 90)
  leaf = (a > 128) & (g > 110) & (r < 120) & (b < 90)
  assert orange.sum() == 0 and leaf.sum() == 0


def test_recovery_page_is_ionpilot_recovery_korean_first():
  from openpilot.selfdrive.carrot.recovery import server as recovery
  assert "<title>오닉파일럿 복구</title>" in recovery.HTML_PAGE
  assert re.search(r'class="rc-brand">오닉파일럿 복구 · ONIQPILOT Recovery<', recovery.HTML_PAGE)
  assert "carrot recovery" not in recovery.HTML_PAGE.lower()


def test_web_title_favicon_and_tab_say_ionpilot():
  index = (WEB / "index.html").read_text(encoding="utf-8")
  assert "<title>오닉파일럿</title>" in index
  assert re.search(r'rel="icon"[^>]*href="/assets/oniqpilot/mark-dark.svg', index)
  assert ">오닉파일럿</span>" in index and "당근파일럿" not in index
  i18n = (WEB / "js/shared/i18n.js").read_text(encoding="utf-8")
  assert 'const brand = LANG === "ko" ? "오닉파일럿" : "ONIQPILOT"' in i18n
  for lang, name in (("ko", "오닉파일럿"), ("en", "ONIQPILOT"), ("zh", "ONIQPILOT")):
    text = (WEB / f"js/translations/{lang}.js").read_text(encoding="utf-8")
    assert re.search(rf'setting_tab_carrot: "{name}"', text), lang


@pytest.mark.parametrize("path", ["src/features/intro/steps/welcome.js", "js/generated/intro.js"])
def test_web_welcome_shows_the_symbol_with_its_name(path):
  text = (WEB / path).read_text(encoding="utf-8")
  assert "/assets/oniqpilot/lockup-" in text and 'alt="' in text


def test_mici_cruise_mode_label_is_ion_cruise(monkeypatch):
  from openpilot.selfdrive.ui.mici.onroad import hud_renderer
  car_state = SimpleNamespace(brakeHoldActive=False, softHoldActive=False, carrotCruise=True)
  monkeypatch.setattr(hud_renderer.ui_state, "sm", {"carState": car_state})
  text, _ = hud_renderer.HudRenderer._get_driving_mode_text_and_color(object.__new__(hud_renderer.HudRenderer))
  assert text == hud_renderer.tr("ion cruise")


def test_big_path_end_label_is_ion_cruise():
  from openpilot.selfdrive.ui.onroad.model_renderer import path_end_hold_label, tr
  assert path_end_hold_label(False, False, True) == tr("ion cruise")
  assert path_end_hold_label(True, True, True) == "AUTOHOLD"
  assert path_end_hold_label(False, True, True) == "SOFTHOLD"
  assert path_end_hold_label(False, False, False) == ""


def test_ion_cruise_is_translated():
  po = (OPENPILOT / "selfdrive/ui/translations/app_ko.po").read_text(encoding="utf-8")
  assert re.search(r'msgid "ion cruise"\nmsgstr "이온 크루즈"', po)


def test_pixel_horizon_geometry_and_sweep_match_the_approved_grid():
  assert len(brand.PIXEL_ROWS) == 9
  assert all(len(row) == 13 for row in brand.PIXEL_ROWS)
  assert brand.BG == (11, 18, 30)
  assert brand.ACCENT == (59, 130, 246)
  assert sum(duration for duration, _ in brand.DRL_FRAMES) == 1100
  assert brand.drl_levels(0.220) == (1.0, .25, 0.0)
  assert brand.drl_levels(0.420) == (.18, 1.0, .25)
  assert brand.drl_levels(0.620) == (0.0, .18, 1.0)
  assert brand.drl_levels(1.100) == (0.0, 0.0, 0.0)
  assert brand.drl_levels(0.220, animate=False) == (0.0, 0.0, 0.0)
  still, moving = list(brand.pixel_cells()), list(brand.pixel_cells(.220, animate=True))
  assert [(x, y) for x, y, _ in still] == [(x, y) for x, y, _ in moving]
  assert sum(a != b for a, b in zip(still, moving, strict=True)) == 4
  assert sum(cell == "B" for row in brand.PIXEL_ROWS for cell in row) == 6



def test_device_pixel_geometry_matches_the_deployed_svg():
  root = ElementTree.parse(ASSETS / "ionpilot/symbol.svg")
  cells = root.findall("{http://www.w3.org/2000/svg}rect")
  expected = [(float(cell.get("x")), float(cell.get("y")), cell.get("fill")) for cell in cells]
  actual = [(x, y, "#" + "".join(f"{channel:02X}" for channel in color)) for x, y, color in brand.pixel_cells()]
  assert sorted(actual) == sorted(expected)
  assert all(float(cell.get("width")) == brand.PIXEL_SIZE and float(cell.get("height")) == brand.PIXEL_SIZE for cell in cells)
