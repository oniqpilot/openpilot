import asyncio
import json

import pytest
from aiohttp import web

from openpilot.selfdrive.hioniq_setup.cars import load_cars
from openpilot.selfdrive.hioniq_setup.cars import cached
from openpilot.selfdrive.hioniq_setup.intro import I18N_JS
from openpilot.selfdrive.hioniq_setup.stub import MemoryParams, MemoryRecord, seeded_params
from openpilot.selfdrive.hioniq_setup.tests.rig import (AUTH, FIXTURE_NAMES, GOOD, HKG, MODEL_X, OTHER, PRESET_KEYS, SMALL_LIST,
                                                          TOKEN, WRITTEN, Rig)

# The web's presets.py table, written out here so a test fails if either side changes it.
PRESETS = {
  "radar_long": [1, 0, 0, 0, 1, 1, 2],
}


def with_(**changes):
  body = dict(GOOD)
  body.update(changes)
  return body


def without(name):
  return {k: v for k, v in GOOD.items() if k != name}


def test_a_valid_hkg_apply_writes_exactly_the_setting_keys_and_the_preset():
  rig = Rig()
  status, body = rig.apply()
  assert (status, body) == (200, {"ok": True, "written": WRITTEN})
  assert rig.params.values["LanguageSetting"] == "main_ko"
  assert rig.params.values["CarSelected3"] == HKG
  assert rig.params.values["CanfdHDA2"] == 1
  fresh = Rig().params.values
  changed = {k for k, v in rig.params.values.items() if k not in fresh or fresh[k] != v}
  assert changed == set(WRITTEN) | {"HioniqSetupOpen"}
  assert rig.record.done()


@pytest.mark.parametrize("preset", ["radar_long"])
def test_each_preset_writes_the_web_values_as_ints(preset):
  rig = Rig()
  assert rig.apply(with_(preset=preset)) == (200, {"ok": True, "written": WRITTEN})
  assert [rig.params.values[k] for k in PRESET_KEYS] == PRESETS[preset]
  assert all(type(rig.params.values[k]) is int for k in PRESET_KEYS)


@pytest.mark.parametrize("preset", ["", "Radar_Long", "custom", None, 1, ["stock"], {"stock": 1}])
def test_an_unknown_preset_is_a_400_and_nothing_is_written(preset):
  rig = Rig()
  before = rig.snapshot()
  status, body = rig.apply(with_(preset=preset))
  assert status == 400 and body["field"] == "preset"
  assert rig.snapshot() == before and not rig.record.done()


def test_a_car_of_another_maker_takes_a_null_hda_and_leaves_it_alone():
  rig = Rig()
  rig.params.values["CanfdHDA2"] = 1
  status, body = rig.apply(with_(language="main_en", car=OTHER, hda=None, preset="radar_long"))
  assert (status, body) == (200, {"ok": True, "written": ["LanguageSetting", "CarSelected3", *PRESET_KEYS]})
  assert rig.params.values["CanfdHDA2"] == 1


@pytest.mark.parametrize("language", ["ko", "", "MAIN_KO", None, 1, True, ["main_ko"], {"a": 1}])
def test_language_outside_the_two_values_is_refused_and_nothing_is_written(language):
  rig = Rig()
  before = rig.snapshot()
  status, body = rig.apply(with_(language=language))
  assert status == 400 and body["field"] == "language"
  assert rig.snapshot() == before


@pytest.mark.parametrize("car", ["Hyundai Nonexistent 1999", MODEL_X, "hyundai sonata 2020", "", None, 5, [HKG]])
def test_a_car_missing_from_the_list_is_refused(car):
  rig = Rig()
  before = rig.snapshot()
  status, body = rig.apply(with_(car=car, hda=None))
  assert status == 400 and body["field"] == "car"
  assert rig.snapshot() == before


@pytest.mark.parametrize("car", [HKG, "Kia EV6 2022", "Genesis G80 2018"])
@pytest.mark.parametrize("hda", [None, 2, -1, True, False, "1", 1.0, [1]])
def test_hyundai_kia_and_genesis_need_a_zero_or_one(car, hda):
  rig = Rig()
  before = rig.snapshot()
  status, body = rig.apply(with_(car=car, hda=hda))
  assert status == 400 and body["field"] == "hda"
  assert rig.snapshot() == before


@pytest.mark.parametrize("hda", [0, 1, 2, "0", False])
def test_any_other_maker_must_send_null_hda(hda):
  rig = Rig()
  before = rig.snapshot()
  status, body = rig.apply(with_(car=OTHER, hda=hda))
  assert status == 400 and body["field"] == "hda"
  assert rig.snapshot() == before


@pytest.mark.parametrize("hda", [0, 1])
def test_both_hda_values_are_accepted_for_hkg(hda):
  rig = Rig()
  assert rig.apply(with_(hda=hda))[0] == 200
  assert rig.params.values["CanfdHDA2"] == hda


def test_an_extra_field_is_refused_by_name_and_nothing_is_written():
  rig = Rig()
  before = rig.snapshot()
  for extra in ("Preset", "HyundaiCameraSCC", "LanguageSetting", "IsOnroad"):
    status, body = rig.apply(with_(**{extra: "radar_long"}))
    assert status == 400 and body["field"] == extra
  assert rig.snapshot() == before


@pytest.mark.parametrize("name", ["language", "car", "hda", "preset"])
def test_a_missing_field_is_refused_by_name(name):
  rig = Rig()
  before = rig.snapshot()
  status, body = rig.apply(without(name))
  assert status == 400 and body["field"] == name
  assert rig.snapshot() == before


@pytest.mark.parametrize("body", [[], "main_ko", 3, None, [GOOD]])
def test_a_body_that_is_not_an_object_is_refused(body):
  rig = Rig()
  before = rig.snapshot()
  status, answer = rig.apply(body)
  assert status == 400 and answer["field"] == "body"
  assert rig.snapshot() == before


def test_malformed_json_is_refused():
  rig = Rig()
  before = rig.snapshot()
  status, body = rig.request("POST", "/setup/apply", data=b"{not json")
  assert status == 400 and body["field"] == "body"
  status, body = rig.request("POST", "/setup/apply", data=b"\xff\xfe")
  assert status == 400 and body["field"] == "body"
  assert rig.snapshot() == before


@pytest.mark.parametrize("path", ["/setup/state", "/setup/cars", "/setup/apply"])
@pytest.mark.parametrize("onroad", [False, True])
def test_a_device_set_up_once_answers_every_request_410_and_changes_nothing(path, onroad):
  rig = Rig(onroad=onroad, record=MemoryRecord(done=True))
  before = rig.snapshot()
  method = "POST" if path == "/setup/apply" else "GET"
  assert rig.request(method, path, json=GOOD) == (410, {"error": "done"})
  assert rig.snapshot() == before and rig.closed == []
  assert rig.request(method, path, headers=None) == (401, {"error": "token"})


def test_setup_is_once_a_second_window_gets_410_and_a_cleared_record_serves_again():
  rig = Rig()
  assert rig.apply()[0] == 200
  once = rig.snapshot()
  rig.window.closed = False  # the device guide opened the window again
  assert rig.apply(with_(language="main_en", car=OTHER, hda=None)) == (410, {"error": "done"})
  assert rig.snapshot() == once
  rig.record.is_done = False  # the device was wiped
  assert rig.apply(with_(language="main_en", car=OTHER, hda=None))[0] == 200
  assert rig.params.values["CarSelected3"] == OTHER


def test_a_done_record_that_does_not_land_is_a_500_with_setup_still_open_and_a_retry_finishes():
  rig = Rig()
  rig.record.mark = lambda: None
  assert rig.apply() == (500, {"error": "write", "written": WRITTEN, "bad": ["setup_done"]})
  assert rig.closed == [] and rig.params.values["HioniqSetupOpen"] is True and not rig.record.done()

  def raises():
    raise OSError("disk full")
  rig.record.mark = raises
  assert rig.apply()[1]["bad"] == ["setup_done"] and rig.closed == []
  rig.record.mark = lambda: MemoryRecord.mark(rig.record)
  assert rig.apply()[0] == 200 and rig.record.done() and rig.closed == ["applied"]


def test_the_car_starting_after_the_read_back_finishes_setup():
  rig = Rig()
  real_get = rig.params.get

  def get(key):
    if key == "AutoEngage":  # the last read-back
      rig.params.values["IsOnroad"] = True
    return real_get(key)
  rig.params.get = get
  assert rig.apply() == (200, {"ok": True, "written": WRITTEN})
  assert rig.record.done() and rig.closed == ["applied"]


def test_a_failed_write_answers_500_with_the_keys_so_far_and_a_retry_finishes():
  rig = Rig()
  real_put_int = rig.params.put_int

  def broken(key, value):
    raise OSError("disk full")
  rig.params.put_int = broken
  status, body = rig.apply()
  assert (status, body) == (500, {"error": "write", "written": ["LanguageSetting", "CarSelected3"], "bad": ["CanfdHDA2"]})
  assert rig.closed == [] and rig.params.values["HioniqSetupOpen"] is True, "the window stays open for the retry"
  rig.params.put_int = real_put_int
  assert rig.apply()[0] == 200
  assert rig.params.values["CanfdHDA2"] == 1
  assert rig.closed == ["applied"]


@pytest.mark.parametrize("method,path,status", [
  ("GET", "/setup/state", 200), ("GET", "/setup/cars", 200), ("POST", "/setup/apply", 200), ("GET", "/nothing", 404),
])
def test_onroad_requests_reach_their_routes(method, path, status):
  rig = Rig(onroad=True)
  kwargs = {"json": GOOD} if method == "POST" else {}
  assert rig.request(method, path, **kwargs)[0] == status
  if method == "POST":
    assert rig.record.done() and rig.closed == ["applied"]
  if path == "/setup/state":
    assert rig.request(method, path)[1]["offroad"] is False


def test_onroad_still_validates_the_body():
  rig = Rig(onroad=True)
  before = rig.snapshot()
  assert rig.request("POST", "/setup/apply", data=b"{not json")[0] == 400
  assert rig.request("POST", "/setup/apply", data=b"x" * 10_000)[0] == 413
  assert rig.snapshot() == before


def test_the_car_going_onroad_between_requests_allows_setup():
  rig = Rig()
  assert rig.request("GET", "/setup/state")[0] == 200
  rig.params.values["IsOnroad"] = True
  assert rig.apply() == (200, {"ok": True, "written": WRITTEN})
  assert rig.record.done()


def test_the_car_going_onroad_while_the_body_is_checked_allows_setup():
  rig = Rig()
  provider = cached(rig.params, lambda name: name != MODEL_X)

  def cars_then_onroad() -> dict[str, list[str]]:
    rig.params.values["IsOnroad"] = True
    return provider()

  from openpilot.selfdrive.hioniq_setup.app import make_app
  rig.app = make_app(rig.params, cars_then_onroad, rig.clock, rig.closed.append, TOKEN, rig.record)
  assert rig.apply() == (200, {"ok": True, "written": WRITTEN})
  assert rig.record.done() and rig.closed == ["applied"]


@pytest.mark.parametrize("headers", [
  None, {}, {"Authorization": "Bearer wrong"}, {"Authorization": "Bearer "}, {"Authorization": "Bearer"},
  {"Authorization": TOKEN}, {"Authorization": f"Basic {TOKEN}"}, {"Authorization": f"bearer {TOKEN}"},
  {"Authorization": f"Bearer {TOKEN}x"}, {"Authorization": f"Bearer {TOKEN[:-1]}"}, {"Authorization": f"Bearer {TOKEN} extra"},
  {"X-Token": TOKEN},
])
def test_without_the_exact_bearer_token_every_endpoint_is_a_401(headers):
  rig = Rig()
  before = rig.snapshot()
  for method, path in (("GET", "/setup/state"), ("GET", "/setup/cars"), ("POST", "/setup/apply"), ("GET", "/nothing")):
    kwargs = {"json": GOOD} if method == "POST" else {}
    assert rig.request(method, path, headers=headers, **kwargs) == (401, {"error": "token"})
  assert rig.snapshot() == before


def test_a_token_in_the_query_string_is_ignored():
  rig = Rig()
  before = rig.snapshot()
  assert rig.request("GET", f"/setup/state?token={TOKEN}", headers=None)[0] == 401
  assert rig.request("POST", f"/setup/apply?token={TOKEN}", headers=None, json=GOOD)[0] == 401
  assert rig.request("GET", f"/setup/state?token={TOKEN}", headers={"Authorization": "Bearer wrong"})[0] == 401
  assert rig.snapshot() == before


def test_onroad_requests_still_require_the_token():
  rig = Rig(onroad=True)
  assert rig.request("GET", "/setup/state", headers=None) == (401, {"error": "token"})


def test_an_empty_token_cannot_build_the_app():
  from openpilot.selfdrive.hioniq_setup.app import make_app
  rig = Rig()
  with pytest.raises(ValueError):
    make_app(rig.params, dict, rig.clock, lambda reason: None, "", rig.record)


def test_other_paths_and_verbs_are_refused():
  rig = Rig()
  before = rig.snapshot()
  assert rig.request("GET", "/")[0] == 404
  assert rig.request("GET", "/setup")[0] == 404
  assert rig.request("GET", "/setup/apply")[0] == 405
  assert rig.request("PUT", "/setup/apply", json=GOOD)[0] == 405
  assert rig.request("DELETE", "/setup/apply")[0] == 405
  assert rig.request("POST", "/setup/state", json={})[0] == 405
  assert rig.request("POST", "/setup/cars", json={})[0] == 405
  assert rig.snapshot() == before


def test_a_body_over_4_kb_is_a_413_and_nothing_is_written():
  rig = Rig()
  before = rig.snapshot()
  assert rig.request("POST", "/setup/apply", json=with_(car="x" * 5000))[0] == 413
  assert rig.request("POST", "/setup/apply", data=b" " * 4097)[0] == 413
  assert rig.snapshot() == before
  assert rig.apply()[0] == 200


def test_state_on_a_fresh_device_reports_no_car():
  rig = Rig()
  assert rig.request("GET", "/setup/state") == (200, {"offroad": True, "language": "en", "car": None, "hda": None})
  rig.params.values["CarSelected3"] = ""
  assert rig.request("GET", "/setup/state")[1]["car"] is None


def test_state_reports_the_stored_values_and_hda_only_for_hkg():
  rig = Rig()
  rig.params.values.update(LanguageSetting="main_ko", CarSelected3=HKG, CanfdHDA2=1)
  assert rig.request("GET", "/setup/state") == (200, {"offroad": True, "language": "main_ko", "car": HKG, "hda": 1})
  rig.params.values.update(LanguageSetting="main_en", CarSelected3=OTHER)
  assert rig.request("GET", "/setup/state") == (200, {"offroad": True, "language": "main_en", "car": OTHER, "hda": None})


def test_cars_are_grouped_by_first_word_and_a_car_without_a_platform_is_dropped():
  rig = Rig()
  status, body = rig.request("GET", "/setup/cars")
  assert status == 200
  assert body["makers"] == {"Genesis": ["Genesis G80 2018"], "Hyundai": [HKG], "Kia": ["Kia EV6 2022"], "Toyota": [OTHER]}


def test_cars_carry_the_web_intros_legal_notice_verbatim_in_korean_and_english():
  legal = Rig().request("GET", "/setup/cars")[1]["legal"]
  source = I18N_JS.read_text(encoding="utf-8")
  assert set(legal) == {"ko", "en"}
  assert legal["ko"]["title"] == "법적 고지" and legal["ko"]["ack"] == "확인했습니다"
  assert legal["en"]["title"] == "Legal notice" and legal["en"]["ack"] == "I understand"
  assert legal["ko"]["body"][0].startswith("대한민국 자동차관리법 개정안에 따라")
  for lang in ("ko", "en"):
    assert len(legal[lang]["body"]) == 3
    assert all(json.dumps(p, ensure_ascii=False) in source for p in legal[lang]["body"])


def test_the_real_car_list_offers_only_ioniq9(monkeypatch):
  from openpilot.selfdrive.hioniq_setup import cars
  monkeypatch.setattr(cars, "resolves", lambda name: True)
  assert len(FIXTURE_NAMES) == 341
  rig = Rig(names=FIXTURE_NAMES)
  makers = load_cars(rig.params)
  assert makers == {"Hyundai": ["Hyundai Ioniq 9"]}


def test_phone_catalog_does_not_change_existing_selection(monkeypatch):
  from openpilot.selfdrive.hioniq_setup import cars
  monkeypatch.setattr(cars, "resolves", lambda name: True)
  params = seeded_params(["Hyundai Ioniq 9", HKG])
  params.values["CarSelected3"] = HKG
  before = dict(params.values)
  assert cars.cached(params)() == {"Hyundai": ["Hyundai Ioniq 9"]}
  assert params.values == before


def test_the_list_reads_every_supported_cars_param_and_ignores_blank_lines():
  rig = Rig(names=[])
  rig.params.values["SupportedCars_gm"] = "\nBuick Regal Essence 2018\n\n  \nLonely\n"
  rig.params.values["SupportedCars_tesla"] = f"{MODEL_X}\n"
  assert load_cars(rig.params, lambda name: name != MODEL_X) == {"Buick": ["Buick Regal Essence 2018"]}


def test_every_apply_that_validates_closes_the_window_and_clears_its_param():
  rig = Rig()
  assert rig.params.values["HioniqSetupOpen"] is True
  assert rig.apply(with_(language="x"))[0] == 400
  assert rig.closed == [] and rig.params.values["HioniqSetupOpen"] is True
  assert rig.apply()[0] == 200
  assert rig.closed == ["applied"]
  assert rig.params.values["HioniqSetupOpen"] is False


def test_the_window_closes_after_15_minutes_without_an_authenticated_request():
  rig = Rig()
  rig.clock.now += 15 * 60 - 1
  rig.window.tick()
  assert rig.closed == []
  rig.clock.now += 1
  rig.window.tick()
  assert rig.closed == ["idle"]
  assert rig.params.values["HioniqSetupOpen"] is False
  rig.window.tick()
  assert rig.closed == ["idle"], "closing twice reports once"


def test_an_authenticated_request_restarts_the_idle_timer_and_a_refused_one_does_not():
  rig = Rig()
  rig.clock.now += 10 * 60
  assert rig.request("GET", "/setup/state", headers={"Authorization": "Bearer wrong"})[0] == 401
  rig.clock.now += 5 * 60
  rig.window.tick()
  assert rig.closed == ["idle"]

  rig = Rig()
  rig.clock.now += 10 * 60
  assert rig.request("GET", "/setup/state")[0] == 200
  rig.clock.now += 14 * 60
  rig.window.tick()
  assert rig.closed == []
  rig.clock.now += 60
  rig.window.tick()
  assert rig.closed == ["idle"]


def test_a_failing_param_write_still_closes_the_window_for_the_process():
  rig = Rig()

  def broken(key, value):
    raise OSError("disk full")
  rig.params.put_bool = broken
  rig.clock.now += 15 * 60
  with pytest.raises(OSError):
    rig.window.tick()
  assert rig.closed == ["idle"], "the server is told to stop even when clearing the param failed"


def test_bytes_that_are_not_utf8_in_the_authorization_header_are_a_401():
  rig = Rig()
  before = rig.snapshot()

  async def scenario(client):
    reader, writer = await asyncio.open_connection(client.server.host, client.server.port)
    writer.write(b"GET /setup/state HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer caf\xc3\xa9\xff\r\n\r\n")
    await writer.drain()
    status = (await reader.readline()).split()[1]
    writer.close()
    return status
  assert rig.run(scenario) == b"401"
  assert rig.snapshot() == before


def test_an_apply_that_waited_out_another_apply_gets_a_410_and_the_first_values_stand():
  rig = Rig()
  gate = None
  first_body = json.dumps(GOOD).encode()
  second = {"language": "main_en", "car": OTHER, "hda": None, "preset": "radar_long"}

  async def scenario(client):
    nonlocal gate
    gate = asyncio.Event()

    async def slow_body():
      yield first_body[:10]
      await gate.wait()
      yield first_body[10:]

    pending = asyncio.ensure_future(client.post("/setup/apply", data=slow_body(), headers=AUTH))
    await asyncio.sleep(0.05)
    async with client.post("/setup/apply", json=second, headers=AUTH) as response:
      assert response.status == 200
    gate.set()
    async with await pending as response:
      return response.status, await response.json()

  assert rig.run(scenario) == (410, {"error": "closed"})
  assert rig.params.values["CarSelected3"] == OTHER
  assert rig.params.values["LanguageSetting"] == "main_en"
  assert rig.closed == ["applied"]


def test_the_car_starting_during_the_first_write_finishes_setup():
  class StartsDuringFirstWrite(MemoryParams):
    def put(self, key, value):
      super().put(key, value)
      if key == "LanguageSetting":
        self.values["IsOnroad"] = True

  rig = Rig(params=seeded_params(SMALL_LIST, False))
  rig.params.__class__ = StartsDuringFirstWrite
  assert rig.apply() == (200, {"ok": True, "written": WRITTEN})
  assert rig.record.done() and rig.closed == ["applied"]


def test_the_car_starting_during_the_last_write_finishes_setup():
  class StartsDuringLastWrite(MemoryParams):
    def put_int(self, key, value):
      super().put_int(key, value)
      if key == "AutoEngage":
        self.values["IsOnroad"] = True

  rig = Rig(params=seeded_params(SMALL_LIST, False))
  rig.params.__class__ = StartsDuringLastWrite
  assert rig.apply() == (200, {"ok": True, "written": WRITTEN})
  assert rig.record.done() and rig.closed == ["applied"]


@pytest.mark.parametrize("car,hda", [(HKG, 0), ("Kia EV6 2022", 0), ("Genesis G80 2018", 0), (OTHER, None)])
def test_state_reads_a_missing_hda_as_its_default_for_hyundai_kia_genesis_only(car, hda):
  rig = Rig()
  rig.params.values["CarSelected3"] = car
  del rig.params.values["CanfdHDA2"]
  assert rig.request("GET", "/setup/state")[1]["hda"] == hda


def test_a_write_that_does_not_stick_is_a_500_with_the_window_open_and_a_re_apply_finishes():
  rig = Rig()
  real_put_int = rig.params.put_int
  rig.params.put_int = lambda key, value: None if key == "CanfdHDA2" else real_put_int(key, value)
  assert rig.apply() == (500, {"error": "write", "written": WRITTEN, "bad": ["CanfdHDA2"]})
  assert rig.closed == [] and rig.params.values["HioniqSetupOpen"] is True
  rig.params.put_int = real_put_int
  assert rig.apply()[0] == 200
  assert rig.params.values["CanfdHDA2"] == 1 and rig.closed == ["applied"]


def test_a_read_back_that_raises_counts_as_a_bad_write():
  rig = Rig()

  real_get = rig.params.get

  def broken(key):
    if key == "CanfdHDA2":
      raise OSError("unreadable")
    return real_get(key)
  rig.params.get = broken
  status, body = rig.apply()
  assert status == 500 and body["bad"] == ["CanfdHDA2"]
  assert rig.closed == []


def test_a_transport_error_while_sending_the_200_still_closes_the_window(monkeypatch):
  rig = Rig()
  real_prepare = web.StreamResponse.prepare

  async def reset(self, request):
    if self.status == 200 and request.path == "/setup/apply":
      raise ConnectionResetError("peer went away")
    return await real_prepare(self, request)
  monkeypatch.setattr(web.StreamResponse, "prepare", reset)
  try:
    rig.apply()
  except Exception:
    pass
  assert rig.params.values["CarSelected3"] == HKG and rig.params.values["CanfdHDA2"] == 1
  assert rig.params.values["HioniqSetupOpen"] is False
  assert rig.closed == ["applied"]


@pytest.mark.parametrize("preset", ["camera_long", "stock", "ioniq9_adas"])
def test_phone_rejects_disabled_connection_presets_before_writing(preset):
  rig = Rig()
  before = rig.snapshot()
  status, body = rig.apply(with_(preset=preset))
  assert status == 400 and body["field"] == "preset"
  assert rig.snapshot() == before


@pytest.mark.parametrize("preset", ["radar_long"])
@pytest.mark.parametrize("hda", [0, 1])
def test_phone_ioniq9_adas_uses_vehicle_defaults_once(preset, hda):
  car = "Hyundai Ioniq 9"
  rig = Rig(names=[car])
  before = rig.snapshot()
  status, body = rig.apply(with_(car=car, hda=hda, preset=preset))
  assert status == 200
  assert body["written"].count("CanfdHDA2") == 1
  assert rig.params.get("Ioniq9ConnectionMethod") == "adas"
  assert set(body["written"]) == {"LanguageSetting", "CarSelected3", "CanfdHDA2", "HyundaiCameraSCC", "SpeedFromPCM", "EnableRadarTracks"}
  assert {key: rig.params.values[key] for key in ("CanfdHDA2", "HyundaiCameraSCC", "SpeedFromPCM", "EnableRadarTracks")} == {
    "CanfdHDA2": 1, "HyundaiCameraSCC": 1, "SpeedFromPCM": 0, "EnableRadarTracks": 0,
  }
  for key in ("EnableCornerRadar", "AutoCruiseControl", "AutoEngage", "DriverMonitoringMode"):
    assert rig.params.values.get(key) == before.get(key)


def test_ioniq9_phone_selection_rolls_back_if_car_write_fails():
  car = "Hyundai Ioniq 9"
  rig = Rig(names=[car])
  rig.params.values.update(CanfdHDA2=0, SpeedFromPCM=2, HyundaiCameraSCC=3, Ioniq9ConnectionMethod="stock")
  before = rig.snapshot()
  assert rig.request("GET", "/setup/state")[0] == 200
  assert rig.snapshot() == before
  real_put = rig.params.put

  def fail_after_write(key, value):
    real_put(key, value)
    if key == "CarSelected3" and value == car:
      raise OSError("injected post-write failure")

  rig.params.put = fail_after_write
  assert rig.apply(with_(car=car))[0] == 500
  assert rig.snapshot() == before
  assert not rig.record.done()


def test_pairing_window_only_allows_handshake_and_uses_current_token():
  from openpilot.selfdrive.hioniq_setup.app import make_app

  rig = Rig()
  rig.params.put("HioniqBridgeToken", TOKEN)
  rig.app = make_app(rig.params, dict, rig.clock, rig.closed.append, lambda: rig.params.get("HioniqBridgeToken"),
                     rig.record, pairing_only=True)
  before = rig.snapshot()

  async def scenario(client):
    async with client.get("/setup/state", headers=AUTH) as response:
      assert (response.status, await response.json()) == (410, {"error": "done"})
    async with client.get("/setup/cars", headers=AUTH) as response:
      assert response.status == 403
    async with client.post("/setup/apply", headers=AUTH, json=GOOD) as response:
      assert (response.status, await response.json()) == (403, {"error": "pairing_only"})
    assert rig.snapshot() == before
    assert not rig.record.done()

    rig.params.put("HioniqBridgeToken", "rotated-token")
    async with client.get("/setup/state", headers=AUTH) as response:
      assert (response.status, await response.json()) == (401, {"error": "token"})
    rotated = {"Authorization": "Bearer rotated-token"}
    async with client.get("/setup/state", headers=rotated) as response:
      assert (response.status, await response.json()) == (410, {"error": "done"})
    async with client.post("/setup/apply", headers=rotated, json=GOOD) as response:
      assert response.status == 403

  rig.run(scenario)


@pytest.mark.parametrize(("change", "expected"), [
  ("close", (410, {"error": "closed"})),
  ("rotate", (401, {"error": "token"})),
])
def test_first_run_apply_rechecks_authorization_after_reading_the_body(change, expected):
  from openpilot.selfdrive.hioniq_setup.app import make_app

  rig = Rig()
  rig.params.put("HioniqBridgeToken", TOKEN)
  checked_body = False

  def cars_after_authorization():
    nonlocal checked_body
    checked_body = True
    if change == "close":
      rig.params.put_bool("HioniqSetupOpen", False)
    else:
      rig.params.put("HioniqBridgeToken", "rotated-token")
    return {"Hyundai": [HKG]}

  rig.app = make_app(rig.params, cars_after_authorization, rig.clock, rig.closed.append,
                     lambda: rig.params.get("HioniqBridgeToken"), rig.record,
                     window_open=lambda: rig.params.get_bool("HioniqSetupOpen"))
  before = rig.snapshot()
  assert rig.apply() == expected
  assert checked_body
  if change == "close":
    before["HioniqSetupOpen"] = False
  else:
    before["HioniqBridgeToken"] = "rotated-token"
  assert rig.snapshot() == before
  assert not rig.record.done()
