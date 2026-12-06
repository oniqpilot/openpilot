import ast
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from openpilot.selfdrive.hioniq.bridged import PORT
from openpilot.selfdrive.ui import hioniq_pairing as pairing
from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, load_translations

UI_DIR = Path(__file__).resolve().parents[1]
KO, KO_PLURALS = load_translations(TRANSLATIONS_DIR / "app_ko.po")


def ko_tr(text: str) -> str:
  return KO.get(text) or text


def ko_trn(singular: str, plural: str, n: int) -> str:
  forms = KO_PLURALS.get(singular)
  return forms[0] if forms and forms[0] else (singular if n == 1 else plural)


class FakeParams:
  def __init__(self, **store) -> None:
    self.store = dict(store)
    self.puts: list[tuple[str, object]] = []

  def get(self, key):
    return self.store.get(key)

  def put(self, key, value):
    self.store[key] = value
    self.puts.append((key, value))


# --- the QR payload: unit 3 (the Hioniq app) parses exactly this


def test_the_payload_is_the_connect_deep_link_with_both_values_percent_encoded():
  assert pairing.connect_url("192.168.43.1", "Ab-_9xYz") == \
    "hioniq://connect?u=ws%3A%2F%2F192.168.43.1%3A8765%2F&t=Ab-_9xYz"


@pytest.mark.parametrize("addr", ["192.168.43.1", "10.47.3.9", "172.20.10.2"])
@pytest.mark.parametrize("token", ["Ab-_9xYz012345", "a+b/c=d&e?f#g %", "토큰"])
def test_the_payload_round_trips(addr, token):
  url = pairing.connect_url(addr, token)
  parts = urlsplit(url)
  assert (parts.scheme, parts.netloc, parts.path) == ("hioniq", "connect", "")
  query = parse_qs(parts.query, keep_blank_values=True, strict_parsing=True)
  assert query == {"u": [f"ws://{addr}:{PORT}/"], "t": [token]}
  # every reserved character is escaped, so a plain split on & and = is enough for the app
  fields = dict(field.split("=") for field in parts.query.split("&"))
  assert unquote(fields["u"]) == f"ws://{addr}:{PORT}/"
  assert unquote(fields["t"]) == token


@pytest.mark.parametrize("addr", [None, "", "0.0.0.0", "::1", "fe80::1", "2001:db8::1", "not an ip", "300.1.1.1"])
def test_no_payload_without_a_specific_ipv4_address(addr):
  assert pairing.connect_url(addr, "tok") is None


@pytest.mark.parametrize("token", [None, ""])
def test_no_payload_without_a_token(token):
  assert pairing.connect_url("10.0.0.5", token) is None


def test_the_typed_address_has_no_trailing_slash():
  assert pairing.ws_address("10.0.0.5") == "ws://10.0.0.5:8765"


# --- which address goes in the QR


def lookup_of(addr):
  seen = []

  def lookup(iface):
    seen.append(iface)
    return addr
  return lookup, seen


@pytest.mark.parametrize("state", ["starting", "serving"])
def test_a_running_bridge_gives_its_own_address(state):
  lookup, seen = lookup_of("10.9.9.9")
  status = {"state": state, "addr": "10.0.0.5", "port": PORT, "clients": 0}
  assert pairing.pairing_address(status, started=True, lookup=lookup) == "10.0.0.5"
  assert seen == []


@pytest.mark.parametrize("status", [
  None, {}, "garbage", {"state": "no_wifi", "addr": ""}, {"state": "serving", "addr": ""},
  {"state": "serving", "addr": "0.0.0.0"}, {"state": "cpu", "addr": "10.0.0.5"}, {"state": "limit", "addr": ""},
])
def test_otherwise_it_is_the_current_wlan0_address(status):
  lookup, seen = lookup_of("10.9.9.9")
  assert pairing.pairing_address(status, started=True, lookup=lookup) == "10.9.9.9"
  assert seen == ["wlan0"]


def test_offroad_a_stale_serving_status_is_not_trusted():
  lookup, _ = lookup_of("10.9.9.9")
  assert pairing.pairing_address({"state": "serving", "addr": "10.0.0.5"}, started=False, lookup=lookup) == "10.9.9.9"


@pytest.mark.parametrize("addr", [None, "0.0.0.0", "fe80::1"])
def test_no_wifi_no_address(addr):
  lookup, _ = lookup_of(addr)
  assert pairing.pairing_address(None, started=False, lookup=lookup) is None


# --- the status line, in Korean


@pytest.mark.parametrize("status,started,text", [
  (None, False, "차를 켜면 시작돼요"),
  ({"state": "starting"}, True, "시작하는 중"),
  (None, True, "시작하는 중"),  # enabled onroad, the manager has not launched it yet
  ({"state": "serving", "clients": 0}, True, "연결 기다리는 중"),
  ({"state": "serving", "clients": 1}, True, "연결 1대"),
  ({"state": "serving", "clients": 3}, True, "연결 3대"),
  ({"state": "no_wifi"}, True, "Wi-Fi 없음"),
  ({"state": "cpu"}, True, "CPU를 많이 써서 이번 주행 동안 멈췄어요"),
  ({"state": "error"}, True, "오류로 멈췄어요"),
  ({"state": "limit"}, True, "이번 주행에서 재시작 한도에 닿아 멈췄어요"),
  # cpu, error and limit stay after the drive, so the screen can say why it stopped
  ({"state": "cpu"}, False, "CPU를 많이 써서 이번 주행 동안 멈췄어요"),
  ({"state": "error"}, False, "오류로 멈췄어요"),
  ({"state": "limit"}, False, "이번 주행에서 재시작 한도에 닿아 멈췄어요"),
  # what a running bridge says is stale once the car is off (a hard kill leaves it behind)
  ({"state": "starting"}, False, "차를 켜면 시작돼요"),
  ({"state": "serving", "clients": 2}, False, "차를 켜면 시작돼요"),
  ({"state": "no_wifi"}, False, "차를 켜면 시작돼요"),
])
def test_every_state_has_its_line(status, started, text):
  assert pairing.status_text(status, started, tr=ko_tr, trn=ko_trn) == text


@pytest.mark.parametrize("status", [{}, "garbage", ["serving"], {"state": "launching"}, {"state": None}])
def test_a_malformed_or_unknown_status_is_read_as_no_status(status):
  assert pairing.status_text(status, False, tr=ko_tr, trn=ko_trn) == "차를 켜면 시작돼요"
  assert pairing.status_text(status, True, tr=ko_tr, trn=ko_trn) == "시작하는 중"


@pytest.mark.parametrize("clients", ["many", None, -1, 1.5])
def test_a_malformed_client_count_is_no_client(clients):
  assert pairing.status_text({"state": "serving", "clients": clients}, True, tr=ko_tr, trn=ko_trn) == "연결 기다리는 중"


def en_tr(text: str) -> str:
  return text


def en_trn(singular: str, plural: str, n: int) -> str:
  return singular if n == 1 else plural


def test_english_is_the_source_text():
  assert pairing.status_text({"state": "serving", "clients": 1}, True, tr=en_tr, trn=en_trn) == "1 phone connected"
  assert pairing.status_text({"state": "serving", "clients": 2}, True, tr=en_tr, trn=en_trn) == "2 phones connected"
  assert pairing.status_text(None, False, tr=en_tr, trn=en_trn) == "Starts when the car is on"


# --- the token


def test_rotation_writes_a_new_token_of_the_same_kind():
  params = FakeParams(HioniqBridgeToken="old-token-1234")
  token = pairing.rotate_token(params)
  assert token != "old-token-1234"
  assert params.puts == [("HioniqBridgeToken", token)]
  assert len(token) == 16 and all(c.isalnum() or c in "-_" for c in token)


def test_rotation_never_writes_the_same_token(mocker):
  mocker.patch.object(pairing.secrets, "token_urlsafe", side_effect=["same", "same", "fresh"])
  params = FakeParams(HioniqBridgeToken="same")
  assert pairing.rotate_token(params) == "fresh"
  assert params.puts == [("HioniqBridgeToken", "fresh")]


# --- the screen's state: params and wlan0 read at most once a second


class FakeStateParams(FakeParams):
  def __init__(self, **store) -> None:
    super().__init__(**({"HioniqBridgeEnabled": True} | store))
    self.reads = 0

  def get_bool(self, key):
    self.reads += 1
    return bool(self.store.get(key))

  def get(self, key):
    self.reads += 1
    return super().get(key)


def test_the_screen_state_makes_the_token_and_polls_once_a_second():
  params = FakeStateParams()
  lookups = []
  addr = ["10.0.0.5"]
  state = pairing.PairingState(params, started=lambda: False, lookup=lambda iface: lookups.append(iface) or addr[0])
  state.refresh(10.0)
  view = state.view
  assert params.store["HioniqBridgeToken"] == view.token and view.token
  assert view.addr == "10.0.0.5"
  assert view.url == pairing.connect_url("10.0.0.5", view.token)
  assert view.status == pairing.status_text(None, False)  # in the device's language

  reads, looked = params.reads, len(lookups)
  assert state.refresh(10.5) is False
  assert (params.reads, len(lookups)) == (reads, looked)

  addr[0] = None
  assert state.refresh(11.0) is True
  assert (state.view.addr, state.view.url) == (None, None)
  assert state.view.token == view.token


def test_a_bridge_turned_off_elsewhere_shows_no_qr_and_says_it_is_off():
  """carrot web can turn the bridge off while the screen is open: no QR to a bridge that will not start."""
  params = FakeStateParams(HioniqBridgeToken="tok")
  state = pairing.PairingState(params, started=lambda: False, lookup=lambda iface: "10.0.0.5")
  state.refresh(10.0)
  assert state.view.enabled and state.view.url
  params.store["HioniqBridgeEnabled"] = False
  assert state.refresh(11.0) is True
  assert (state.view.enabled, state.view.url, state.view.addr) == (False, None, None)
  assert state.view.status == pairing.status_text(None, False, enabled=False)
  assert pairing.status_text(None, False, enabled=False, tr=ko_tr, trn=ko_trn) == "하이오닉 브리지가 꺼져 있어요"
  assert pairing.status_text({"state": "serving", "clients": 2}, True, enabled=False, tr=ko_tr, trn=ko_trn) == \
    "하이오닉 브리지가 꺼져 있어요"
  params.store["HioniqBridgeEnabled"] = True
  state.refresh(12.0)
  assert state.view.enabled and state.view.url == pairing.connect_url("10.0.0.5", "tok")


def test_onroad_pairing_with_bridge_off_uses_wifi_instead_of_the_retained_serving_address():
  params = FakeStateParams(HioniqBridgeEnabled=False, HioniqBridgeToken="tok",
                           HioniqBridgeStatus={"state": "serving", "addr": "192.0.2.10", "clients": 1})
  wifi_addr = "192.0.2.20"
  state = pairing.PairingState(params, started=lambda: True, lookup=lambda _: wifi_addr, pairing_open=lambda: True)

  assert state.refresh(10.0)
  assert state.view.addr == wifi_addr
  assert state.view.url == pairing.connect_url(wifi_addr, "tok")


def test_a_disabled_bridge_gets_no_token_made_by_the_screen():
  params = FakeStateParams(HioniqBridgeEnabled=False)
  state = pairing.PairingState(params, started=lambda: False, lookup=lambda iface: "10.0.0.5")
  state.refresh(10.0)
  assert "HioniqBridgeToken" not in params.store and state.view.url is None


def test_the_screen_state_follows_a_rotation_at_once():
  params = FakeStateParams(HioniqBridgeToken="old")
  state = pairing.PairingState(params, started=lambda: True, lookup=lambda iface: "10.0.0.5")
  state.refresh(10.0)
  new = state.rotate(10.1)
  assert state.view.token == new != "old"
  assert state.view.url == pairing.connect_url("10.0.0.5", new)


# --- translations


SCREEN_STRINGS = {
  "Hioniq bridge": "하이오닉 브리지",
  "Hioniq Bridge": "하이오닉 브리지",
  "connect Hioniq": "하이오닉 연결",
  "Connect to Wi-Fi to show the QR code": "Wi-Fi에 연결하면 QR이 나와요",
  "make a new token": "토큰 새로 만들기",
  "Hioniq bridge is off": "하이오닉 브리지가 꺼져 있어요",
  "Turn on the Hioniq bridge to show the QR code": "하이오닉 브리지를 켜면 QR이 나와요",
  "Phones connected now will have to connect again with the new token.": "새 토큰을 만들면 휴대폰을 다시 연결해야 해요",
  "slide to make": "밀어서 만들기",
  "address": "주소",
  "token": "토큰",
}


@pytest.mark.parametrize("msgid,ko", SCREEN_STRINGS.items())
def test_the_screen_strings_are_in_korean(msgid, ko):
  assert KO[msgid] == ko


def test_the_big_ui_description_is_in_korean():
  from openpilot.selfdrive.ui.layouts.settings.developer import DESCRIPTIONS
  assert "하이오닉" in KO[DESCRIPTIONS["hioniq_bridge"]]


def _literal(node: ast.AST) -> str | None:
  """A string literal, also when written as "a " + "b" (the style of the settings descriptions)."""
  if isinstance(node, ast.Constant) and isinstance(node.value, str):
    return node.value
  if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
    left, right = _literal(node.left), _literal(node.right)
    return left + right if left is not None and right is not None else None
  return None


def _translated_literals(path: Path) -> set[str]:
  found = set()
  for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
    if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) in ("tr", "tr_noop", "trn"):
      found.update(text for text in map(_literal, node.args[:1]) if text is not None)
  return found


@pytest.mark.parametrize("path,only_hioniq", [
  ("hioniq_pairing.py", False),
  ("mici/layouts/settings/hioniq.py", False),
  ("mici/layouts/settings/toggles.py", True),
  ("layouts/settings/developer.py", True),
])
def test_every_hioniq_string_on_screen_has_a_korean_entry(path, only_hioniq):
  strings = _translated_literals(UI_DIR / path)
  if only_hioniq:
    strings = {s for s in strings if "hioniq" in s.lower()}
  assert strings
  assert not {s for s in strings if not (KO.get(s) or (KO_PLURALS.get(s) or [""])[0])}
