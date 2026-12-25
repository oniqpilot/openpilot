"""No comma prime or pairing UI in the comma four settings of our unregistered device (user request 2026-12-17).

On the comma four (mici) the only way into prime is the device panel's pair button ("pair to connect" /
connect.comma.ai, then "paired" / "upgrade to prime" / "prime"): it opens PrimeScroller, which holds the pairing QR, the
prime adverts and "manage prime". test_registration_alerts.py hides that button on an unregistered device and keeps it
on a registered one. This test renders every settings screen the way the device shows them (oniq/ko/render_check.py,
fresh params, so DongleId is unset, i.e. unregistered) and fails if any of them draws prime or pairing text. The
release of 2026-12-16 (b5f3039c) showed its "pair" button in both the settings list and the device panel; it gated
only the cloud fetch (COMMA_CONNECT_ENABLED).
"""
import os
import re
import subprocess
import sys

from openpilot.common.parameterized import parameterized
from openpilot.common.test import OpenpilotTestCase

from openpilot.oniq.tests.test_ko_render import check
from openpilot.oniq.tests.test_registration_block import POLICY_DONGLE_ID

# the settings list and every screen under it (firehose is not reachable on an unregistered device, see below)
SETTINGS_SCREENS = ("settings", "driving", "network", "device", "software", "firehose", "developer")
# "comma connect" alone is allowed: the microphone toggle's description says recordings are in comma connect
PRIME_CARDS = {"PairBigButton", "PrimeScroller", "PrimeManagementScroller"}
PRIME_TEXT = re.compile(r"prime|pair|connect\.comma\.ai|finish setup", re.IGNORECASE)


class TestNoPrimeUi(OpenpilotTestCase):
  @parameterized.expand(SETTINGS_SCREENS)
  def test_settings_screen_shows_no_prime_or_pairing(self, screen: str):
    result = check(screen)
    # the Korean screen draws the same cards translated ("계정 연결" for "pair to connect"), so the text check reads the
    # English one; the card check covers both
    found = [(card["card"], d["text"]) for card in result["en"] for d in card["drawn"] if PRIME_TEXT.search(d["text"])]
    found += [(language, card["card"]) for language, cards in result.items() for card in cards if card["card"] in PRIME_CARDS]
    self.assertEqual(found, [], screen)

  def test_settings_list_has_no_firehose_entry_while_unregistered(self):
    # Firehose uploads driving data to comma; uploads are blocked on our device, so its entry would do nothing
    found = [(language, card["card"], d["text"]) for language, cards in check("settings").items() for card in cards
             for d in card["drawn"] if re.search(r"firehose|파이어호스", d["text"], re.IGNORECASE)]
    self.assertEqual(found, [])

  def test_firehose_entry_hidden_only_while_unregistered(self):
    self.assertEqual(_firehose_entry_visible(POLICY_DONGLE_ID), False)
    self.assertEqual(_firehose_entry_visible(None), False)
    self.assertEqual(_firehose_entry_visible("0123456789abcdef"), True)
    self.assertEqual(_firehose_entry_visible("0123456789abcdef", uploads=False), False)


def _firehose_entry_visible(dongle_id: str | None, uploads: bool = True) -> bool:
  """Build the real settings list in a fresh process with this DongleId and report its firehose entry."""
  code = "\n".join([
    "import os, sys",
    "os.environ['SCALE'] = '1'",
    "os.environ['OFFSCREEN'] = '1'",
    "from openpilot.common.prefix import OpenpilotPrefix",
    "with OpenpilotPrefix():",
    "  from openpilot.common.params import Params",
    "  if sys.argv[1]:",
    "    Params().put('DongleId', sys.argv[1], block=True)",
    f"  Params().put_bool('OniqCommaUpload', {uploads}, block=True)",
    "  import raylib_nb as rl",
    "  from openpilot.system.ui.lib.application import gui_app",
    "  rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)",
    "  gui_app.init_window('firehose entry')",
    "  from openpilot.selfdrive.ui.mici.layouts.settings.settings import SettingsLayout",
    "  from openpilot.system.ui.lib.multilang import tr",
    "  entries = [w for w in SettingsLayout()._scroller.items if getattr(w, 'text', None) == tr('firehose')]",
    "  print('VISIBLE', len(entries), entries[0].is_visible if entries else None)",
  ])
  out = subprocess.run([sys.executable, "-c", code, dongle_id or ""], capture_output=True, text=True, env=dict(os.environ), timeout=120)
  assert out.returncode == 0, out.stderr[-3000:]
  _, count, visible = next(line for line in out.stdout.splitlines() if line.startswith("VISIBLE ")).split()
  assert count == "1", "the settings list no longer has exactly one firehose entry"
  return visible == "True"
