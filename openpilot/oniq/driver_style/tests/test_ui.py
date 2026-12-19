"""Read-only manual-reference navigation and Korean rendering."""
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.oniq.update.tests import test_ui_screen as base_screen
from openpilot.oniq.driver_style import ui as reference_ui
from openpilot.system.ui.lib.multilang import multilang


def reference(**changes):
  values = {"following_s": 2.4, "stop_s": 1.2, "stop_cm": 18., "coast_s": 3.1, "offset_cm": -4.,
            "follow_count": 8, "stop_count": 5, "coast_count": 7, "lane_seconds": 120, "trip_count": 2}
  return SimpleNamespace(**(values | changes))


base_ui = base_screen.ui


@pytest.fixture
def screen(base_ui, monkeypatch):
  state = {"parked": True, "reference": reference()}
  monkeypatch.setattr(reference_ui.ui_state, "is_offroad", lambda: state["parked"])
  monkeypatch.setattr(reference_ui, "load_reference", lambda: state["reference"])
  base_ui.reset()
  previous = multilang.language
  multilang.change_language("ko")
  yield base_ui, state
  base_ui.reset()
  multilang.change_language(previous)


def test_button_requires_profile_and_parked(screen):
  ui, state = screen
  button = reference_ui.ManualReferenceButton()
  assert button.is_visible
  state["parked"] = False
  assert not button.is_visible
  button._open()
  assert not isinstance(ui.app.get_active_widget(), reference_ui.ManualReferencePage)
  state["parked"] = True
  state["reference"] = None
  button.refresh()
  assert not button.is_visible
  button._open()
  assert not isinstance(ui.app.get_active_widget(), reference_ui.ManualReferencePage)


def test_driving_settings_contains_reference_entry(screen):
  from openpilot.selfdrive.ui.mici.layouts.settings.driving import DrivingLayoutMici
  ui, _ = screen
  page = DrivingLayoutMici()
  assert page._manual_reference in page._scroller.items
  ui.show(page, scroll_to=page._manual_reference)
  ui.tap(page._manual_reference)
  ui.frames(20)
  assert isinstance(ui.app.get_active_widget(), reference_ui.ManualReferencePage)


def test_open_and_start_clears_reference(screen):
  ui, state = screen
  before = {key: ui.params.get(key) for key in ("LongitudinalPersonality", "SmoothStop", "OniqLaneCenterBias", "IsLdwEnabled")}
  button = reference_ui.ManualReferenceButton()
  button._open()
  page = ui.app.get_active_widget()
  assert isinstance(page, reference_ui.ManualReferencePage)
  assert any("0.3" in label.text for card in page.cards for label in card.labels)
  state["parked"] = False
  page._update_state()
  assert not page.is_visible
  assert all(label.text == "" for card in page.cards for label in card.labels)
  assert ui.app.get_active_widget() is not page
  assert before == {key: ui.params.get(key) for key in before}


@pytest.mark.parametrize("offset", [-4., 0., 5., None])
def test_korean_cards_fit_without_overlap(screen, tmp_path, offset):
  import raylib_nb as rl
  from PIL import Image
  ui, _ = screen
  page = reference_ui.ManualReferencePage(reference(offset_cm=offset))
  for index, card in enumerate(page.cards):
    ui.show(page, scroll_to=card)
    for current, following in zip(card.labels, card.labels[1:], strict=False):
      assert current.rect.y + current.get_content_height(430) <= following.rect.y + 1
    assert all(label.rect.x >= card.rect.x for label in card.labels)
    Image.fromarray(np.array(rl.cpu.screen())[::-1, :, :3]).save(tmp_path / f"card-{offset}-{index}.png")


def test_missing_metrics_remain_unmeasured(screen):
  _, _state = screen
  page = reference_ui.ManualReferencePage(reference(following_s=None, coast_s=None, stop_s=None, stop_cm=None, offset_cm=None))
  text = " ".join(label.text for card in page.cards for label in card.labels)
  assert "측정 없음" in text


def test_profile_removed_between_show_and_tap(screen):
  ui, state = screen
  button = reference_ui.ManualReferenceButton()
  assert button.is_visible
  state["reference"] = None
  button._open()
  assert not button.is_visible
  assert not isinstance(ui.app.get_active_widget(), reference_ui.ManualReferencePage)
