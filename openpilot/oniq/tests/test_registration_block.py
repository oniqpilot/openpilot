"""Roadmap 0.0: comma registration, athena and uploads stay blocked on our device config (user decision 2026-12-16).

The device runs stock v1.0 with two locks, both set outside this repo by the installer
(openpilot-lab `.work/bench/oniq-install/`):
  1. params: DongleId = UnregisteredDevice (in the `d_oniq` params directory)
  2. `/data/oniq/launch.env`, sourced before the stock launcher: BLOCK and a dead API_HOST
This test drives the real stock code with exactly that policy, so a stock change (or an upstream bump) that lifts
either lock fails here. It cannot see the device files themselves: a change to launch.env or to the installer's params
is checked by the installer's own tests and by reading the device (see the 0.0 report).
"""
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.system.athena.registration import UNREGISTERED_DONGLE_ID, register

# Mirror of the device policy (launch.env + d_oniq). Changing one of these is a policy change, not a refactor.
POLICY_DONGLE_ID = "UnregisteredDevice"
POLICY_BLOCK = "manage_athenad,uploader,statsd,updated"
POLICY_API_HOST = "http://127.0.0.1:9"
# the stock v1.0 processes that talk to comma's servers and must not run while registration is undecided.
# launch.env also lists "statsd", which v1.0 no longer has (a harmless leftover, see the 0.0 report).
NETWORK_PROCESSES = {"manage_athenad", "uploader", "updated"}


# BaseException, so stock's retry loops (`except Exception`) cannot swallow them and spin
class _Stop(BaseException):
  pass


class _NetworkWhileBlocked(BaseException):
  pass


def _no_network(endpoint, *args, **kwargs):
  raise _NetworkWhileBlocked(f"network call while blocked: {endpoint}")


def _write_keys(persist: Path) -> None:
  from cryptography.hazmat.primitives import serialization
  from cryptography.hazmat.primitives.asymmetric import rsa
  k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
  (persist / "id_rsa").write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                                   serialization.NoEncryption()))
  (persist / "id_rsa.pub").write_bytes(k.public_key().public_bytes(serialization.Encoding.PEM,
                                                                   serialization.PublicFormat.SubjectPublicKeyInfo))


def _manager_not_run(mocker, block: str | None) -> set[str]:
  """What manager_thread hands ensure_running as not_run, with the given BLOCK env."""
  from openpilot.system.manager import manager
  if block is None:
    os.environ.pop("BLOCK", None)
  else:
    os.environ["BLOCK"] = block
  os.environ.pop("NOBOARD", None)
  mocker.patch.object(manager.messaging, "SubMaster")
  mocker.patch.object(manager.messaging, "PubMaster")
  seen = {}

  def capture(procs, started, params=None, CP=None, not_run=None):
    seen["not_run"] = set(not_run or [])
    raise _Stop

  mocker.patch.object(manager, "ensure_running", side_effect=capture)
  try:
    manager.manager_thread()
  except _Stop:
    return seen["not_run"]
  raise AssertionError("manager_thread never reached ensure_running")


class TestRegistrationBlock(OpenpilotTestCase):
  def setup_method(self):
    self.params = Params()
    self.params.put_bool("OniqCommaUpload", True, block=True)  # the driver's own switch is on: the device policy alone has to hold
    self.persist = Path(Paths.persist_root()) / "comma"
    self.persist.mkdir(parents=True, exist_ok=True)
    _write_keys(self.persist)  # the device has a key pair, so stock would try to register without the block

  def test_register_makes_no_request_on_our_dongle_id(self, mocker):
    self.params.put("DongleId", POLICY_DONGLE_ID, block=True)
    api = mocker.patch("openpilot.system.athena.registration.api_get", side_effect=_no_network)
    assert register() == UNREGISTERED_DONGLE_ID == POLICY_DONGLE_ID
    assert not api.called
    assert self.params.get("DongleId") == POLICY_DONGLE_ID

  def test_manager_keeps_athena_and_uploader_off_by_dongle_id_alone(self, mocker):
    self.params.put("DongleId", POLICY_DONGLE_ID, block=True)
    assert {"manage_athenad", "uploader"} <= _manager_not_run(mocker, block=None)

  def test_manager_honours_the_block_list(self, mocker):
    self.params.put("DongleId", POLICY_DONGLE_ID, block=True)
    assert NETWORK_PROCESSES <= _manager_not_run(mocker, block=POLICY_BLOCK)

  def test_block_list_names_real_processes(self):
    from openpilot.system.manager.process_config import managed_processes
    assert NETWORK_PROCESSES <= set(POLICY_BLOCK.split(","))
    assert NETWORK_PROCESSES <= set(managed_processes), "a blocked name no longer matches a stock process"

  def test_ui_account_fetchers_stop_before_the_network(self, mocker):
    self.params.put("DongleId", POLICY_DONGLE_ID, block=True)
    from openpilot.selfdrive.ui.lib import notifications, prime_state
    from openpilot.selfdrive.ui.mici.layouts.settings import firehose
    for module in (prime_state, notifications, firehose):
      mocker.patch.object(module, "api_get", side_effect=_no_network)
      mocker.patch.object(module, "get_token", side_effect=_no_network)
    owner = SimpleNamespace(_params=self.params, _session=None, API_TIMEOUT=1)
    prime_state.PrimeState._fetch_prime_status(owner)
    prime_state.PrimeState._fetch_pairing_provider(owner)
    notifications.Notifications._fetch_notifications(owner)
    firehose.FirehoseLayoutBase._fetch_firehose_stats(owner)

  def test_api_host_from_the_environment_reaches_every_api_call(self):
    # second lock: every stock api_get / Api call goes to API_HOST, read from the environment at import
    env = dict(os.environ, API_HOST=POLICY_API_HOST)
    out = subprocess.check_output([sys.executable, "-c", "from openpilot.common import api; print(api.API_HOST)"], env=env, text=True)
    assert out.strip() == POLICY_API_HOST

  def test_clean_params_adopt_the_persist_dongle_id_without_a_request(self, mocker):
    # Our device (kcomma4) has /persist/comma/dongle_id. If the DongleId param is ever lost (new params directory,
    # reset), stock adopts the real dongle id with no request, and from then on only launch.env keeps athena,
    # the uploader and the account fetches off. Pinned so the report's finding stays true.
    self.params.remove("DongleId")
    (self.persist / "dongle_id").write_text("0123456789abcdef\n")
    api = mocker.patch("openpilot.system.athena.registration.api_get", side_effect=_no_network)
    assert register() == "0123456789abcdef"
    assert not api.called
    assert NETWORK_PROCESSES <= _manager_not_run(mocker, block=POLICY_BLOCK)
    assert {"manage_athenad", "uploader"}.isdisjoint(_manager_not_run(mocker, block=None)), \
      "without BLOCK a real dongle id starts athena: launch.env is then the only lock"

  def test_clean_params_without_persist_id_would_register(self, mocker):
    # Without either id, stock posts to v2/pilotauth/ at manager start (to API_HOST, dead on our device, so it retries).
    self.params.remove("DongleId")
    calls = []

    def refuse(endpoint, **kwargs):
      calls.append(endpoint)
      raise ConnectionError("dead API_HOST")

    mocker.patch("openpilot.system.athena.registration.api_get", side_effect=refuse)
    mocker.patch("openpilot.system.athena.registration.HARDWARE.get_imei", return_value="0")
    mocker.patch("openpilot.system.athena.registration.time.sleep", side_effect=_Stop)
    self.params.put_bool("OniqCommaUpload", False, block=True)
    assert register() == UNREGISTERED_DONGLE_ID and calls == []  # the driver's switch is off (test_public_start.py)
    self.params.put_bool("OniqCommaUpload", True, block=True)
    with self.assertRaises(_Stop):
      register()
    assert calls == ["v2/pilotauth/"]
