"""No comma prime or pairing UI in the comma four settings of our unregistered device (user request 2026-12-17).

On the comma four (mici) the only way into prime is the device panel's pair button ("pair to connect" /
connect.comma.ai, then "paired" / "upgrade to prime" / "prime"): it opens PrimeScroller, which holds the pairing QR, the
prime adverts and "manage prime". test_registration_alerts.py hides that button on an unregistered device and keeps it
on a registered one. This test renders every settings screen the way the device shows them (oniq/ko/render_check.py,
fresh params, so DongleId is unset, i.e. unregistered) and fails if any of them draws prime or pairing text. The
release of 2026-12-16 (b5f3039c) showed its "pair" button in both the settings list and the device panel; it gated
only the cloud fetch (COMMA_CONNECT_ENABLED).
"""
import re

from openpilot.common.parameterized import parameterized
from openpilot.common.test import OpenpilotTestCase

from openpilot.oniq.tests.test_ko_render import check

# every screen reachable from the settings list on an unregistered device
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
