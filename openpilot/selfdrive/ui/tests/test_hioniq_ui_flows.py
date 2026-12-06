"""The device screens through their real callbacks, in a hidden window (hioniq_ui_driver.py, one process per case)."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from openpilot.common.prefix import OpenpilotPrefix

DRIVER = Path(__file__).with_name("hioniq_ui_driver.py")
REPO = Path(__file__).resolve().parents[4]  # the driver must import this checkout, not whatever the venv points at
TOKEN = "Qm3x-T9pL_aZ2kVw"

pytestmark = pytest.mark.skipif(sys.platform != "darwin" and not os.environ.get("DISPLAY"),
                                reason="needs a display for a hidden raylib window")


def drive(scenario: str, **env) -> dict:
  proc = subprocess.run([sys.executable, str(DRIVER), scenario], capture_output=True, text=True, timeout=120,
                        env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, (str(REPO), os.environ.get("PYTHONPATH")))),
                             **env})
  lines = [line for line in proc.stdout.splitlines() if line.startswith("RESULT ")]
  assert proc.returncode == 0 and lines, proc.stdout[-2000:] + proc.stderr[-4000:]
  return json.loads(lines[-1][len("RESULT "):])


def test_mici_pairing_is_first_in_toggles_and_restores_bridge_on_pop():
  r = drive("mici_panel")
  assert r["developer_has_pairing"] is False
  assert r["first"] == [True, True, True]
  assert r["before"] == [False, False, False]
  assert r["opened_False"] == ["HioniqConnectLayout", False, False, True, True, ["직접 입력용 보기"]]
  assert r["opened_True"] == ["HioniqConnectLayout", True, False, True, True, ["직접 입력용 보기"]]
  assert r["manual"] == ["BigDialog", f"ws://192.0.2.17:8765\n{TOKEN}"]
  assert r["after_dialog"] == [True, False, True]
  assert r["closed_False"] == r["closed_True"] == [False, False, False, False]
  assert r["toggled_on"] == [True, False, False]


def test_mici_driving_hud_owns_its_view_and_keeps_alerts_and_clock_settings():
  result = drive("mici_clock", IONPILOT_UI_LANGUAGE="main_ko")
  weekdays = ("목요일", "금요일", "토요일", "일요일", "월요일", "화요일", "수요일")
  assert result["date_layouts"] == [f"12월 {day}일 {weekday}" for day, weekday in enumerate(weekdays, 25)] * 2
  assert result["date_state"] == "default"
  assert {"eco", "41", "43"} <= set(result["eco_hud"])
  assert not result["clock_on_eco_hud"]
  assert not result["clock_on_driving_hud"]
  assert {"72", "92"} <= set(result["steady_speed_text"])
  assert result["steady_animation"] == []
  for animation in (result["first_animation"], result["seconds_animation"]):
    assert len(animation) == 1
    x, y, size = animation[0]
    assert 490 <= x <= 516 and y - size / 2 >= 145 and size <= 24
  egpu_x, egpu_y, egpu_size = result["badges"]["eGPU"]
  s3_x, s3_y, _ = next(pos for label, pos in result["badges"].items() if label.startswith("S3"))
  assert egpu_x < s3_x and egpu_y + egpu_size + 5 <= s3_y
  assert result["dm_labels"]
  qr_x, qr_y, qr_w, qr_h = result["dragged_qr"]
  badge_x, badge_y, badge_w, badge_h = result["centered_badge"]
  assert qr_x - result["centered_qr"][0] == pytest.approx(120, abs=1)
  assert qr_x < badge_x + badge_w and badge_x < qr_x + qr_w
  assert qr_y < badge_y + badge_h and badge_y < qr_y + qr_h
  assert result["dragged_badges"] == []
  assert result["wheel"] and result["exclamation"]
  assert result["safety_text"] == "pay attention" and result["alert_over_hud"]
  assert not result["clock_on_alert"]
  assert not result["date_on_alert"]
  assert not result["dm_during_alert"]
  assert result["toggle_on"] and result["toggle_off"]


def test_mici_traffic_light_status_fits_and_stays_above_the_driving_overlays():
  result = drive("mici_traffic_light")
  expected = {
    "off": "감지 꺼짐",
    "idle": "신호 없음",
    "red": "빨강",
    "retained-veto": "출발 보류",
    "pairing-countdown": "신호 없음",
    "pairing-right-arrow": "신호 없음",
    "green": "초록",
    "mixed": "신호 혼재",
    "wide-brake-hold": "신호 혼재",
    "paused": "감지 일시 정지",
    "stop": "정지 요청",
    "stop-uncontrolled": "정지 요청·미제어",
    "alert": "신호 없음",
    "alert-fade": "신호 없음",
  }
  assert result.keys() == expected.keys()
  positions = set()
  for state, text in expected.items():
    assert result[state].keys() == {"carrot", "mici"}
    for frame in result[state].values():
      label, = frame["labels"]
      gpu_badge, = frame["badges"]
      alert_labels = frame["alerts"]
      rendered, x, y, width, height = label
      assert rendered == text  # no elision, including the stock-cruise qualifier
      assert 92 <= x < x + width
      assert x + width + 8 <= gpu_badge[0] or y + height <= gpu_badge[1]
      assert 0 <= y < y + height < 36  # protected speed and pairing overlay starts at y=36
      positions.add((x, y, width, height))
      if state in ("mixed", "wide-brake-hold"):
        assert 0 <= gpu_badge[0] < gpu_badge[0] + gpu_badge[2] <= 476
        assert gpu_badge[2] > 128
        assert frame["jetson"] == [["Jetson 업데이트 필요 · 인터넷 연결 대기", 22]]
      if state in ("alert", "alert-fade"):
        assert len(alert_labels) == 2
        assert [text.replace(" ", "") for text, _, _ in alert_labels] == ["즉시운전대를잡으세요", "시스템이응답하지않습니다"]
        assert all(y + height <= top < top + text_height <= 240 for _, top, text_height in alert_labels)
  assert len(positions) == 1
  pairing_frame = result["pairing-countdown"]["carrot"]
  _, lamp_top, _, lamp_height = pairing_frame["countdowns"][0]
  hint = pairing_frame["pairing"][0]
  assert lamp_top + lamp_height <= hint[1]
  (seconds,) = [label for label in pairing_frame["styled_labels"] if label[0] == "8"]
  assert seconds[2] + seconds[4] <= hint[1]

  right_arrow = result["pairing-right-arrow"]
  assert right_arrow["carrot"]["pairing"] and right_arrow["carrot"]["qr"]
  assert right_arrow["carrot"]["badges"][0][2] <= 128
  # The right arrow's shadow reaches the pairing hint, so suppress both parts.
  assert right_arrow["carrot"]["styled_labels"] == []
  assert [label[0] for label in right_arrow["mici"]["styled_labels"]] == ["->", "8"]

  wide_carrot = result["mixed"]["carrot"]
  badge, = wide_carrot["badges"]
  qr, = wide_carrot["qr"]
  s3, = wide_carrot["s3"]
  assert badge[1] + badge[3] <= min(qr[1], s3[1])
  lamp, = wide_carrot["countdowns"]
  seconds, = wide_carrot["styled_labels"]
  assert lamp == [12, 76, 24, 24]
  assert seconds[0] == "8"
  assert badge[1] + badge[3] <= min(lamp[1], seconds[2])
  assert seconds[1] + seconds[3] <= wide_carrot["pairing"][0][0]

  brake_hold = result["wide-brake-hold"]["carrot"]
  assert [label[0] for label in brake_hold["styled_labels"]] == ["브레이크 홀드"]
  assert not brake_hold["countdowns"]

  wide_mici = result["mixed"]["mici"]
  badge, = wide_mici["badges"]
  vision, = wide_mici["vision"]
  assert badge[1] + badge[3] <= vision[1]
  assert len(wide_mici["countdowns"]) == 1
  assert [label[0] for label in wide_mici["styled_labels"]].count("8") == 1
  confidence_x, confidence_y, radius = result["red"]["mici"]["confidence"][0]
  assert 476 <= confidence_x - radius < confidence_x + radius <= 536
  assert 0 <= confidence_y - radius < confidence_y + radius <= 240


def test_mici_parked_clock_hides_date_when_disabled():
  result = drive("mici_parked_clock_date", IONPILOT_UI_LANGUAGE="main_ko")
  assert result["enabled"] == ["12월 6일 일요일"]
  assert result["disabled"] == []


def test_mici_clock_date_toggle_refreshes_on_reopen():
  result = drive("mici_clock_date_settings")
  assert result["before"] is True
  assert result["after"] is False


def test_big_ui_toggles_write_their_params_and_make_the_token():
  r = drive("big_toggles", BIG="1", SCALE="0.5")
  assert r["bridge_on"] == [True, True]
  assert r["settings_no_setup"] == [False, False]
  assert r["bridge_off"] is False
  assert r["terminal_on"][0] is True and r["terminal_off"] is False


def test_the_qr_card_shows_the_payload_and_follows_address_and_token():
  r = drive("qr_updates")
  assert r["qr"] == [r["expected"], True]
  assert r["qr_draws"] >= 3, "the card draws its QR texture at full size every frame"
  assert r["qr_light_on_dark"] is True
  assert min(r["qr_top_edges"]) >= r["nav_handle_bottom"], "the navigation handle must clear the QR quiet zone"
  assert r["status_top"] == pytest.approx(r["qr_modules_top"], abs=0.01)
  assert r["moved"] == [r["expected"].replace("10.0.0.5", "10.0.0.6"), True]
  assert r["retokened"][0].endswith("&t=other-token-0001") and "10.0.0.6" in r["retokened"][0] and r["retokened"][1]
  assert r["no_wifi"] == ["", False]
  assert r["no_wifi_draws"] == 0


def test_a_bridge_turned_off_on_the_web_keeps_the_settings_pairing_qr():
  r = drive("bridge_off")
  assert r["qr"][1] is True
  assert r["off"] == [*r["qr"], "하이오닉 브리지가 꺼져 있어요"]
  assert r["off_draws"] >= 3
  assert r["qr_draws"] >= 3


def test_confirming_the_dialog_rotates_the_token_and_the_qr():
  r = drive("rotate_confirm")
  assert r["dialog"] == "_NewTokenDialog"
  assert r["token_while_open"] == TOKEN, "opening the dialog does not rotate"
  screen, token, qr = r["after"]
  assert screen == "HioniqConnectLayout" and token != TOKEN and qr.endswith("&t=" + token)


def test_cancelling_the_dialog_keeps_the_token():
  r = drive("rotate_cancel")
  assert r["dialog"] == "_NewTokenDialog"
  assert r["after"] == ["HioniqConnectLayout", TOKEN, r["expected"]]


def test_the_update_screen_follows_updated_and_sends_its_signals():
  r = drive("update_screen")
  assert r["new"] == {"status": "새 버전 있음 · 2026.12.1 · 후방 차량을 더 빨리 보여줘요", "check": True, "fetch": True, "reboot": False}
  assert r["versions"] == "0.0.0-dev → 2026.12.1"
  assert r["downloading"] == {"status": "받는 중…", "check": False, "fetch": False, "reboot": False}
  assert r["ready"] == {"status": "업데이트 준비됨 · 재부팅하면 적용돼요", "check": True, "fetch": False, "reboot": True}
  assert r["ready_card"] == ["0.0.0-dev → 2026.12.1", ["준비된 빌드의 변경 사항"], "2026.12.1"], "the finalized build's own RELEASE.json"
  assert r["ready_and_newer"] == {"status": "업데이트 준비됨 · 재부팅하면 적용돼요", "check": True, "fetch": True, "reboot": True}
  assert r["ready_and_newer_card"] == ["0.0.0-dev → 2026.12.1", ["준비된 빌드의 변경 사항", "더 새 버전 있음 · 2026.12.1"],
                                       "2026.12.1", "2026.12.1"]
  assert r["staged_and_newer_commits"] == "커밋 ccccccc | 새 버전 커밋 ddddddd"
  assert r["reboot_param"] is True


def test_taps_write_request_then_signal():
  r = drive("update_screen")
  assert r["signals"] == ["check", "fetch"], "each wake finds its request already written"
  for key, label, enabled in (
    ("check_button", "지금 확인", True),
    ("checking_button", "확인하는 중…", False),
    ("download_button", "받기", True),
    ("waiting_download_button", "받는 중…", False),
    ("downloading_button", "받는 중…", False),
    ("finalizing_button", "설치 준비 중…", False),
    ("install_button", "설치", True),
    ("restarting_button", "재부팅합니다", False),
  ):
    assert r[key][:3] == [label, enabled, True]
    assert "".join(r[key][3]).replace(" ", "") == label.replace(" ", "")
  assert r["installing_button"] == ["설치 중…", False, True]
  assert r["fetch_request"] == {"id": 2, "kind": "fetch", "pick": "feature/staging"}, "받기 names the pick it was shown for"


def test_reboot_tap_rechecks_and_refreshes():
  r = drive("update_screen")
  assert r["reboot_stale_tap"] == [False, False, True], "no reboot into nothing; the card offers 받기 again"


def test_settings_reboot_rejects_a_replacement_before_tap_or_during_press():
  r = drive("update_screen")
  assert r["reboot_replaced"] == [False, False, ["feature/staging", "d" * 40]]
  assert r["settings_card_offscreen"] is True
  assert r["reboot_before_draw"] == [False, False, ["feature/staging", "d" * 40], "2026.12.2"]
  assert r["reboot_after_draw"] == [True, True]
  assert r["reboot_replaced_during_press"] == [False, False, ["feature/staging", "c" * 40]]


def test_settings_reboot_accepts_a_clipped_label_but_requires_the_card_for_the_same_version():
  r = drive("update_settings_visibility")
  assert r["card_clipped"] and r["trailing_space_clipped"]
  assert r["clipped_label_approved"] == [True, True]
  assert r["same_version_rejected"] == [False, False, ["release", "c" * 40], "2026.12.1"]
  assert r["card_after_return"] == [["release", "d" * 40], "2026.12.1"]
  assert r["after_card_approved"] == [True, True]


def test_settings_reboot_rejects_a_clipped_version_until_the_full_text_is_visible():
  r = drive("update_settings_visibility")
  assert 0 < r["version_sliver_width"] <= 4.1
  assert r["version_sliver_rejected"] == [False, False, ["release", "c" * 40]]
  assert r["full_version_approved"] == [True, True]


def test_settings_card_does_not_record_the_staged_build_when_showing_a_download():
  r = drive("update_settings_visibility")
  assert r["downloading_card"] == ["0.0.0-dev", [],
                                   [["release", "c" * 40], "2026.12.1"]]
  assert r["card_after_return"] == [["release", "d" * 40], "2026.12.1"]


def test_settings_reboot_accepts_a_long_version_already_shown_on_the_card():
  r = drive("update_settings_long_version")
  card_text, card_box = r["card_widths"]
  button_text, button_box = r["button_widths"]
  assert 0 < card_text <= card_box
  assert button_text > button_box > 0
  assert r["rendered_card"] == [["release", "d" * 40], "2026.12.4-rc.1234"]
  assert r["card_offscreen"]
  assert r["approved"] == [True, True]


def test_settings_rejects_indistinguishable_elided_versions_until_a_visible_note_changes():
  r = drive("update_settings_elided")
  assert r["card_text_a"] == r["card_text_b"] and r["card_text_a"].endswith("...")
  assert r["card_commit_a"] == r["card_commit_b"] == "커밋 ccccccc"
  assert r["button_text_a"] and r["button_text_a"] == r["button_text_b"]
  assert r["card_after_replacement"] == [["release", "c" * 40], "W" * 39 + "A"]
  assert r["indistinguishable_rejected"] == [False, False]
  assert r["card_after_note_change"] == [["release", "c" * 7 + "d" * 33], "W" * 39 + "B"]
  assert r["visible_note_approved"] == [True, True]


def test_settings_approve_a_replacement_distinguished_only_by_its_visible_commit():
  r = drive("update_settings_changed_commit")
  assert r["card_text_a"] == r["card_text_b"] and r["card_text_a"].endswith("...")
  assert r["button_text_a"] == r["button_text_b"]
  assert (r["card_commit_a"], r["card_commit_b"]) == ("커밋 ccccccc", "커밋 ddddddd")
  assert r["visible_commit_approved"] == [True, True]


def test_settings_check_warning_does_not_identify_an_indistinguishable_replacement():
  r = drive("update_settings_elided")
  assert r["warning_notes"] == ["준비된 빌드의 변경 사항", "업데이트를 확인하지 못했어요"]
  assert r["card_after_warning"] == [["release", "c" * 40], "W" * 39 + "A"]
  assert r["indistinguishable_with_warning_rejected"] == [False, False]
  assert r["visible_note_approved"] == [True, True]


def test_settings_rejects_indistinguishable_replacement_when_warning_displaces_third_note():
  r = drive("update_settings_note_displacement")
  assert r["card_text_a"] == r["card_text_b"] and r["card_text_a"].endswith("...")
  assert r["all_initial_notes_visible"]
  assert r["initial_rendered_notes"] == ["· 첫 번째 변경 사항", "· 두 번째 변경 사항", "· 세 번째 변경 사항"]
  assert r["replacement_card_notes"] == ["첫 번째 변경 사항", "두 번째 변경 사항", "업데이트를 확인하지 못했어요"]
  assert r["card_after_replacement"] == [["release", "c" * 40], "W" * 39 + "A"]
  assert r["indistinguishable_rejected"] == [False, False]


def test_the_update_settings_write_their_params_and_follow_the_web():
  r = drive("update_screen")
  assert r["mode_start"] == ["자동으로 받아 두기", 0]
  assert r["mode_tapped"] == ["확인 후 받기", 1]
  assert r["mode_web"] == "자동으로 받아 두기"
  assert r["mode_odd"] == "자동으로 받아 두기"
  assert r["metered_tapped"] is False, "on by default, the tap turns it off"


def test_the_channel_keeps_an_unlisted_branch_until_the_user_picks():
  r = drive("update_screen")
  assert r["channel_start"] == "feature/staging"
  assert r["picker"] == "_ChannelPicker"
  assert r["picker_kept"] == ["feature/staging", "feature/staging"], "opening the picker writes nothing"


def test_picker_writes_slot_request_then_wakes():
  r = drive("update_screen")
  assert r["picked"] == ["release", ["check"], "IonpilotUpdateLayout", "Release",
                         {"id": 3, "kind": "check", "pick": "release"}], "the stock slot, a check request, then the wake"
  assert r["picker_branches"] == ["release"]
  assert r["picked_pending"] == ["확인하는 중…", False], "until the pick is adopted, no button acts on the old one"
  assert r["staged_after_pick"] == [True, True, True], "the staged Release build is offered after adoption"
  assert r["staged_after_pick_back"] == [True, "feature/staging", False], "another branch cannot install the staged Release build"


def test_driving_update_settings_with_apply_revocation():
  r = drive("update_parked")
  assert r["parked"] == [[True] * 3, True]
  assert r["check"] == {"id": 1, "kind": "check", "pick": "release"}
  assert r["driving_inputs"] == ["release", 1, ["check", "check", "fetch"]]
  for state in ("drive", "moving", "stale"):
    assert r[state] == [[False, True, True], True]
  assert r["back_in_park"] == [[True] * 3, True]
  assert r["apply_queued"] is True
  assert r["reboot_after_shift"] == [False, False, False]
  assert r["apply_after_slow_check_in_drive"] is False
  assert r["apply_after_slow_check_in_park"] is True
  assert r["apply_in_park"] is True
  assert r["offroad"] == [[True] * 3, True]
  assert r["apply_during_start_transition"] is False
  assert r["closed"] is True


def test_unrecognized_update_revokes_on_fresh_movement():
  r = drive("update_unrecognized")
  assert r["selection_hint"] is True
  assert r["stationary"] == [[True] * 3, True]
  assert r["moving_apply"] is False
  assert r["moving"] == [[False, True, True], True]
  assert r["no_current_speed"] == [[True] * 3, True]
  assert r["thermal_stop"] == [[False, True, True], True]
  assert r["ignition_off"] == [[True] * 3, True]
  assert r["no_current_speed_apply"] is True


def test_onroad_update_settings_enabled_with_apply_gate():
  r = drive("update_screen")
  assert r["onroad_enabled"] == {"_primary_btn": True, "_mode_toggle": True, "_channel_btn": True, "_metered_toggle": True}


def test_the_device_panel_opens_the_update_screen():
  r = drive("update_entry")
  assert "IonpilotUpdateBigButton" in r["items"] and "UpdateOpenpilotBigButton" not in r["items"]
  assert r["items"].index("IonpilotUpdateBigButton") == 1, "where the stock update button was"
  assert r["unchecked_entry"] == ["오닉파일럿", ["버전 2026.12.1"], False]
  assert r["entry"] == ["오닉파일럿", ["버전 2026.12.1"], True]
  assert r["opened"] == "IonpilotUpdateLayout"
  assert r["installed_detail_drawn"]


def test_check_now_says_why_it_cannot_run_and_when_updated_does_not_answer():
  r = drive("update_feedback")
  assert r["before_check"] == ["확인 전", "확인 전"]
  assert r["disabled"] == ["BigDialog", "이 기기에서는 업데이트가 꺼져 있어요", []]
  assert r["no_clock"] == ["BigDialog", "인터넷에 연결하면 업데이트를 확인할 수 있어요", []]
  assert r["tapped"] == ["IonpilotUpdateLayout", None, ["check"]]
  assert r["request"] == {"id": 1, "kind": "check", "pick": "release"}
  assert r["waiting"] == ["확인하는 중…", False]
  assert r["no_answer"] == ["업데이트 프로그램이 응답하지 않아요", True]
  assert r["answered"] == "확인하는 중…"
  assert r["checked"] == ["최신 버전이에요", "지금 확인", True]
  assert r["acknowledged"] == "최신 버전이에요", "the pass that took the request acknowledges it, even during the dispatch"
  assert r["failed"] == ["업데이트를 확인하지 못했어요", ["command failed: ['git', 'ls-remote', '--heads']"]]
  assert r["failed_with_new"] == ["업데이트를 확인하지 못했어요", False], "a failed check knows no remote: 지금 확인 again"


def test_pending_pick_times_out_with_blocker_text():
  r = drive("update_feedback")
  assert r["pick_blocked"] == ["release", "이 기기에서는 업데이트가 꺼져 있어요", [], True], \
    "the choice is kept, no request is sent, and the screen says why"
  assert r["pick_sent"] == ["release", None, ["check"]]
  assert r["pick_pending"] == ["확인하는 중…", False]
  assert r["pick_no_answer"] == ["업데이트 프로그램이 응답하지 않아요", False, False]


def test_download_asks_for_the_branch_of_the_offer_on_screen():
  """Gate r4 item 4: the LTS offer is on screen, beta is picked elsewhere and adopted before the next refresh, then 받기
  is tapped. The request names LTS, so updated (whose pick is now beta) only checks: no beta download unseen."""
  r = drive("update_offer")
  assert r["offer"] == ["새 버전 있음", True]
  assert r["request"] == {"id": 1, "kind": "fetch", "pick": "release"}
  assert r["signals"] == ["fetch"]


def test_newer_update_can_be_downloaded_while_driving_with_an_older_build_staged():
  r = drive("update_newer_offer")
  assert r["initial"] == ["설치", True]
  assert r["changed_during_press"] == ["받기", "2026.12.2", "fetch"]
  assert r["released"] == [None, []], "releasing the held Install press must not request Download"
  assert r["driving"] == ["받기", True]
  assert r["downloaded_request"] == [{"id": 1, "kind": "fetch", "pick": "release"}, ["fetch"]]
  assert r["staged_in_drive"] == ["설치", "2026.12.2", False]
  assert r["staged_in_park"] == ["설치", True]


@pytest.mark.parametrize("blocker", ["disabled", "clock"])
def test_update_can_install_staged_build_when_newer_download_is_blocked(blocker):
  r = drive("update_install_when_blocked", DOWNLOAD_BLOCKER=blocker)
  assert r["before"] == ["받기", "2026.12.2"]
  assert r["blocked"] == ["설치", "2026.12.1", True]
  assert r["applied"] == [True, True, []]


def test_channel_picker_accepts_selection_after_download_completes_before_refresh():
  r = drive("update_picker_after_fetch")
  assert r["before"] == ["받는 중…", "feature/staging"]
  assert r["after"] == ["IonpilotUpdateLayout", "release", {"id": 2, "kind": "check", "pick": "release"}, ["fetch", "check"]]


def test_update_picker_preserves_fetch_that_started_after_the_display_timed_out():
  r = drive("update_picker_during_late_fetch")
  assert r["before"] == ["업데이트 프로그램이 응답하지 않아요", "feature/staging"]
  assert r["after"] == ["BigDialog", "feature/staging", {"id": 1, "kind": "fetch", "pick": "feature/staging"}, ["fetch"]]
  assert r["message"] == "받는 중…"


def test_one_pick_sample_per_render():
  """Gate r4 open item a: the manager adopts beta between the screen's pick sample and the rest of the render. The card
  is LTS's offer and 받기 names LTS: one sample, never a card for one branch and a 받기 for another."""
  r = drive("update_one_sample")
  assert r["view"] == ["새 버전 있음", True, "release"]


def test_reopened_after_an_interrupted_download_it_never_saw_offers_download_again():
  """Gate r6, through the screen's real poll: 받기 (request 2) was taken by a pass that was killed before publishing
  (only request 1 is published) and updated is idle again; the screen never saw it busy. Reopened, the tap is over and
  the card offers 받기 again: not 「받는 중…」, not the timeout message."""
  r = drive("update_reopen")
  assert r["tapped"] == [2, "받는 중…", 1]
  assert r["closed"] == ["Parent"], "the screen really left the stack"
  assert r["reopened"] == ["IonpilotUpdateLayout", 2, "새 버전 있음", True, True], "re-entered: show_event ran, before any frame"


def test_left_open_through_an_interrupted_download_the_poll_offers_download_again():
  """Gate r8: the same interrupted download (request 2 taken, only request 1 published, updated idle) while the screen
  stays open: no show_event runs, and the periodic poll ends the tap: 「새 버전 있음」 + 받기, not the timeout."""
  r = drive("update_stays_open")
  assert r["tapped"] == [2, "받는 중…"]
  assert r["polled"] == ["IonpilotUpdateLayout", 0, "새 버전 있음", True, True]


def test_mici_home_shows_the_name_once_with_the_symbol_bottom_right_and_channel_and_version():
  r = drive("mici_home")
  assert r["title"] == "오닉파일럿"
  assert r["version"] == "Release 2026.12.4"
  assert [t for t in r["texts"] if "오닉파일럿" in t] == ["오닉파일럿"], "the name appears once"
  assert len(r["brand_draws"]) == 1, "one symbol on the screen: the footer copy is gone"
  mark_x, mark_y, mark_w, mark_h = r["symbol"]
  title_x, title_y, title_w, title_h = r["title_rect"]
  version_x, version_y, version_w, version_h = r["version_rect"]
  ip_x, ip_y, ip_w, ip_h = r["ip_rect"]
  assert title_x == version_x == ip_x == 8, "the title starts at the left padding"
  assert (mark_w, mark_h) == (120, 82)
  assert mark_x + mark_w == 536 - 10 and mark_y + mark_h == 240 - 8, "bottom-right"
  for x, y, w, h in (r["title_rect"], r["version_rect"], r["ip_rect"]):
    assert x + w <= mark_x - 12 or y + h <= mark_y, "text stays clear of the symbol"
  assert r["ip_font"] < r["version_font"], "the IP line stays small"
  assert not [t for t in r["textures"] if "carrot" in t]
  assert not any("2025/11/28" in t or "14e868f" in t for t in r["texts"]), "date and commit moved to device info"


def test_mici_home_symbol_opens_the_web_dialog_and_the_rest_opens_settings():
  r = drive("mici_home")
  x, y, w, h = r["web_rect"]
  sx, sy, sw, sh = r["symbol"]
  assert x <= sx and y <= sy and sx + sw <= x + w and sy + sh <= y + h, "the tap target covers the whole mark"
  assert (x, y, w, h) == (sx, sy, sw, sh), "the hit-box is exactly the drawn mark: right/bottom edges do not grow"
  assert r["tap_right_in"] == r["tap_bottom_in"] == "web"
  assert r["tap_right_out"] == r["tap_bottom_out"] == "settings"
  assert x > 536 / 2 and y > 240 / 2, "the target sits bottom-right; the title and version keep tap-for-settings"
  assert r["tap_symbol"] == "web" and r["tap_symbol_edge"] == "web"
  assert r["tap_title"] == "settings" and r["tap_above_symbol"] == "settings"
  assert r["tap_version"] == r["tap_ip"] == "settings"


@pytest.mark.parametrize(("language", "personality", "value", "experimental"), [
  ("ko", ["주행 성향"], ["적극적"], ["실험 모드"]),
  ("en", ["driving", "personality"], ["aggressive"], ["experimental", "mode"]),
])
def test_mici_driving_buttons_fit_translated_labels(language, personality, value, experimental):
  r = drive("mici_driving_labels", IONPILOT_UI_LANGUAGE=f"main_{language}")
  assert r["language"] == language
  assert r["personality"] == personality
  assert r["value"] == value
  assert r["value_height"] >= r["required_value_height"]
  assert r["experimental"] == experimental


def test_mici_personality_persisted_indices_and_cycle_in_korean():
  result = drive("mici_personality_cycle", IONPILOT_UI_LANGUAGE="main_ko")
  labels = [["적극적"], ["표준"], ["여유롭게"], ["더 여유롭게"]]
  assert result["persisted_labels"] == labels
  assert result["selections"] == [[label, index] for index, label in enumerate(labels)]


def test_mici_metered_cycle_writes_wifi_policy_in_korean():
  result = drive("mici_metered_cycle", IONPILOT_UI_LANGUAGE="main_ko")
  assert result["labels"] == [["기본"], ["데이터 제한"], ["데이터 제한 없음"], ["기본"]]
  assert result["writes"] == ["YES", "NO", "UNKNOWN"]


def test_mici_reboot_dialog_translates_both_paths_in_korean():
  result = drive("mici_reboot_dialog", IONPILOT_UI_LANGUAGE="main_ko")
  assert result == {"disengaged": "밀어서\n재부팅", "engaged": "주행 제어를 해제한 뒤 재부팅"}


def test_mici_home_renders_network_address_in_korean():
  result = drive("mici_home_address", IONPILOT_UI_LANGUAGE="main_ko")
  assert result["labels"] == [["오프라인"], ["오프라인"], ["192.0.2.10"]]


def test_device_settings_shows_the_update_entry_without_a_software_card():
  cards = drive("device_cards")["cards"]
  assert "IonpilotUpdateBigButton" in cards
  assert "SoftwareInfoLayoutMici" not in cards


# --- Item 7: 「업데이트 준비됐어요」 and 「지금 업데이트할까요?」 when parked


@pytest.fixture(scope="module")
def prompt_run():
  # The per-test sandbox has not started when this module fixture runs.
  with OpenpilotPrefix():
    return drive("update_prompt")


def test_the_notice_follows_the_staged_build_not_stock_flags(prompt_run):
  r = prompt_run
  assert r["before"] == ["Main", ["UpdateAvailable", False, "", ""]], "nothing staged: no notice, no question"
  assert r["notice"] == ["UpdateAvailable", True, "업데이트 준비됐어요", "0.0.0-dev → 2026.12.1\n눌러서 업데이트"], \
    "stock's alert slot, once, from the launcher's check (UpdateAvailable is still off)"


def test_parked_with_a_ready_build_the_device_asks(prompt_run):
  r = prompt_run
  assert r["prompted"] == "UpdatePrompt"
  assert r["question"].startswith("지금 업데이트할까요?\n약 ") and r["question"].endswith("분 걸려요\n(재부팅 후 빌드 포함)"), \
    "the staged tree has no prebuilt file: the build after the reboot is in the estimate"
  assert r["buttons"] == ["지금 업데이트", "나중에"]


def test_driving_off_closes_the_question_without_postponing_it(prompt_run):
  r = prompt_run
  assert r["onroad"] == "Main"
  assert r["powered_park_prompt"] == "UpdatePrompt"
  assert r["parked_again"] == "UpdatePrompt"


def test_later_keeps_the_notice_and_the_settings_card(prompt_run):
  r = prompt_run
  assert r["after_later"] == ["Main", ["UpdateAvailable", True, "업데이트 준비됐어요", "0.0.0-dev → 2026.12.1\n눌러서 업데이트"], True]
  assert r["later_approved"] is False
  assert r["later_stays"] == "Main", "not asked again for the same staged build"
  assert r["notice_tap"] == "UpdatePrompt", "the notice opens the question on request"


def test_later_holds_across_restaging_and_a_new_build_asks_again(prompt_run):
  r = prompt_run
  assert r["build_gone"] == ["Main", False]
  assert r["same_build_again"] == "Main"
  assert r["in_settings"] == "Settings", "never on top of another screen"
  assert r["new_build"] == "UpdatePrompt"


def test_prompt_buttons_do_not_act_on_a_replacement_build(prompt_run):
  assert prompt_run["replaced_now"] == [False, False]
  assert prompt_run["replaced_later"] == ["UpdatePrompt", ["release", "c" * 40]]


def test_prompt_buttons_reject_replacement_when_poll_refreshes_during_press(prompt_run):
  assert prompt_run["replaced_during_now_press"] == [["release", "c" * 40], False, False]
  assert prompt_run["replaced_during_later_press"] == [["release", "d" * 40], "UpdatePrompt", ["release", "c" * 40]]


def test_prompt_buttons_reject_a_polled_build_before_it_is_drawn(prompt_run):
  assert prompt_run["now_before_draw"] == [False, False, ["release", "c" * 40]]
  assert prompt_run["later_before_draw"] == ["UpdatePrompt", ["release", "c" * 40], ["release", "d" * 40]]


def test_modified_installed_git_blocks_update_offer_and_confirmation(prompt_run):
  assert prompt_run["dirty_installed_git"] == [False, False, False, False]


def test_update_now_rechecks_the_build_and_requires_park(prompt_run):
  r = prompt_run
  assert r["stale_tap"] is False, "the launcher's check failed on the tap: no reboot into nothing"
  assert r["stale_closed"] == "Main"
  assert r["onroad_tap"] is False
  assert r["confirmed"] is True, "DoReboot: the manager reboots and the launcher installs"
  assert r["approval_for_confirmed_build"] is True
  assert r["applying"] == ["UpdatePrompt", True]


def test_the_main_layout_runs_the_prompt():
  import ast
  source = (REPO / "openpilot/selfdrive/ui/mici/layouts/main.py").read_text()
  calls = [ast.unparse(node) for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call)]
  assert "gui_app.add_nav_stack_tick(PromptTick(self))" in calls


def test_the_language_picker_writes_the_choice_and_restarts_the_screen_only_when_it_changes():
  r = drive("language_picker")
  assert r["order"] == ["IonpilotUpdateBigButton", "IonpilotLanguageBigButton"], "update then language"
  assert r["entry"] == ["언어", "한국어"]
  assert r["opened"] == "_LanguagePicker"
  assert r["choices"] == [["한국어", "지금 언어"], ["English", ""]], "each in its own words; the one in use says so"
  assert r["onroad"] == ["main_ko", False, "_LanguagePicker"], "driving: nothing is written and the picker stays"
  assert r["same"][:2] == ["main_ko", False], "the language already shown is stored without a restart"
  assert r["english"][:2] == ["main_en", True], "English is written and the UI is asked to close for the manager to restart"

@pytest.mark.parametrize(("language", "title", "action", "qr_title", "onroad_signal"), [
  ("main_ko", "휴대폰으로 첫 설정", "휴대폰으로 설정", "하이오닉으로 스캔", "standstill"),
  ("main_en", "Phone setup", "Set up on phone", "Scan QR code", "manager-only"),
])
def test_phone_setup_guide_requires_a_tap_and_tracks_completion(language, title, action, qr_title, onroad_signal):
  from openpilot.selfdrive.ui.hioniq_pairing import connect_url

  r = drive("phone_setup", IONPILOT_UI_LANGUAGE=language, IONPILOT_FIRSTRUN_ONROAD=onroad_signal)
  assert r["before_training"] == "OnboardingWindow"
  assert r["during_training"] == "TrainingGuide"
  assert r["offered"] == "PhoneSetupGuide"
  assert r["before_tap"] == [False, False]
  assert (r["title"], r["action"]) == (title, action)
  assert r["not_now"] == ["MiciMainLayout", False, False]
  assert r["strip_setup_before"] is False and r["strip_setup_after"] is True
  assert r["opened_from_settings"] == "PhoneSetupGuide"
  assert r["waiting_for_wifi"] is True
  assert r["qr"] == [True, connect_url("192.168.1.7", TOKEN), qr_title]
  assert r["qr_light_on_dark"] is True
  assert r["qr_viewport"] == [536, 240]
  qr_x, qr_y, qr_w, qr_h = r["qr_rect"]
  title_x, title_y, _, _ = r["qr_title_rect"]
  close_x, close_y, close_w, close_h = r["qr_close_rect"]
  assert qr_w == qr_h and qr_y == title_y
  assert qr_y + qr_h == close_y + close_h
  assert 0 <= qr_x < qr_x + qr_w < title_x == close_x < close_x + close_w <= 536
  assert 0 <= qr_y < qr_y + qr_h <= 240
  assert " ".join(r["qr_hint_lines"]) == r["qr_hint"]
  assert len(r["qr_hint_lines"]) <= 2
  assert r["window_unchanged_after_render"] is True
  assert r["closed"] == "DeviceLayoutMici"
  assert r["onroad_first_frame"] == ["PhoneSetupGuide", True, True]
  assert r["ui_started"] is (onroad_signal == "standstill")
  assert r["completed_hidden"] and r["reset_visible"] and r["language_still_available"]


def test_mici_home_symbol_crop_of_the_constructed_layout_covers_the_whole_mark():
  from pathlib import Path

  from PIL import Image

  r = drive("mici_home")
  image = Image.open(Path(__file__).parents[2] / "assets" / "ionpilot" / "symbol.png").convert("RGBA")
  left, top, right, bottom = image.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
  canvas_w, canvas_h = r["symbol_canvas"]
  sx, sy, sw, sh = r["symbol_source"]
  scale = canvas_w / image.width
  assert sx <= left * scale + 1 and sy <= top * scale + 1
  assert sx + sw >= right * scale - 1 and sy + sh >= bottom * scale - 1
  assert sx + sw <= canvas_w and sy + sh <= canvas_h
  assert (sw, sh) == tuple(r["symbol"][2:]), "1:1 with the drawn size"
