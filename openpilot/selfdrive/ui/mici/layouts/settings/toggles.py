import time

from openpilot.cereal import log

from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.selfdrive.ui.mici.layouts.flip_clock import SHOW_DATE, SHOW_SECONDS
from openpilot.selfdrive.controls.lib.desire_lib.turn_yield import BLINKER_TURN_DESIRE_PARAM, blinker_turn_desire_enabled
from openpilot.selfdrive.controls.lib.desire_lib.turn_speed_cap import BLINKER_TURN_SPEED_CAP_PARAM, blinker_turn_speed_cap_enabled
from openpilot.selfdrive.ui.mici.layouts.settings.hioniq import HangulParamControl, HioniqBridgeToggle, HioniqConnectLayout
from openpilot.system.ui.lib.multilang import tr
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl, BigMultiParamToggle
from openpilot.system.ui.lib.application import gui_app
from openpilot.selfdrive.ui.layouts.settings.common import restart_needed_callback
from openpilot.selfdrive.ui.ui_state import ui_state

PERSONALITY_TO_INT = log.LongitudinalPersonality.schema.enumerants


class TogglesLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()

    self._hioniq_connect_btn = BigButton(tr("connect Hioniq"))
    self._hioniq_connect_btn.set_click_callback(lambda: gui_app.push_widget(HioniqConnectLayout(self._refresh_bridge)))
    self._hioniq_toggle = HioniqBridgeToggle()
    self._next_bridge_poll = 0.0

    personalities = [tr("aggressive"), tr("standard"), tr("relaxed"), tr("moreRelaxed")]
    self._personality_toggle = BigMultiParamToggle(tr("driving personality"), "LongitudinalPersonality", personalities)
    self._experimental_btn = BigParamControl(tr("experimental mode"), "ExperimentalMode")
    is_metric_toggle = BigParamControl(tr("use metric units"), "IsMetric")
    ldw_toggle = BigParamControl(tr("lane departure warnings"), "IsLdwEnabled")
    always_on_dm_toggle = BigParamControl(tr("always-on driver monitor"), "AlwaysOnDM")
    record_front = BigParamControl(tr("record & upload driver camera"), "RecordFront", toggle_callback=restart_needed_callback)
    record_mic = BigParamControl(tr("record & upload mic audio"), "RecordAudio", toggle_callback=restart_needed_callback)
    enable_openpilot = BigParamControl(tr("enable openpilot"), "OpenpilotEnabledToggle", toggle_callback=restart_needed_callback)

    clock_seconds = HangulParamControl(tr("Show seconds"), SHOW_SECONDS)
    clock_seconds.set_value(tr("Show seconds on the flip clock"))

    self._clock_date = HangulParamControl(tr("Show date"), SHOW_DATE)
    self._clock_date.set_value(tr("Show the date and weekday on the flip clock"))
    self._clock_date.set_checked(bool(ui_state.params.get(SHOW_DATE, return_default=True)))

    # A missing value means the constant default (on), which get_bool would read as off.
    self._blinker_turn = HangulParamControl(tr("Blinker turn assist"), BLINKER_TURN_DESIRE_PARAM)
    self._blinker_turn.set_value(tr("Steers intersection turns when you signal at low speed"))
    self._blinker_turn.set_checked(blinker_turn_desire_enabled(ui_state.params))
    self._turn_speed_cap = HangulParamControl(tr("Turn speed limit"), BLINKER_TURN_SPEED_CAP_PARAM)
    self._turn_speed_cap.set_value(tr("Slows right turns to 11 km/h when the curb is not seen"))
    self._turn_speed_cap.set_checked(blinker_turn_speed_cap_enabled(ui_state.params))

    self._scroller.add_widgets([
      self._hioniq_connect_btn,
      self._hioniq_toggle,
      clock_seconds,
      self._clock_date,
      self._blinker_turn,
      self._turn_speed_cap,
      self._personality_toggle,
      self._experimental_btn,
      is_metric_toggle,
      ldw_toggle,
      always_on_dm_toggle,
      record_front,
      record_mic,
      enable_openpilot,
    ])

    # Toggle lists
    self._refresh_toggles = (
      (SHOW_SECONDS, clock_seconds),
      ("ExperimentalMode", self._experimental_btn),
      ("IsMetric", is_metric_toggle),
      ("IsLdwEnabled", ldw_toggle),
      ("AlwaysOnDM", always_on_dm_toggle),
      ("RecordFront", record_front),
      ("RecordAudio", record_mic),
      ("OpenpilotEnabledToggle", enable_openpilot),
    )

    enable_openpilot.set_enabled(lambda: not ui_state.engaged)
    record_front.set_enabled(False if ui_state.params.get_bool("RecordFrontLock") else (lambda: not ui_state.engaged))
    record_mic.set_enabled(lambda: not ui_state.engaged)

    if ui_state.params.get_bool("ShowDebugInfo"):
      gui_app.set_show_touches(True)
      gui_app.set_show_fps(True)

    ui_state.add_engaged_transition_callback(self._update_toggles)

  def _update_state(self):
    super()._update_state()

    # The web console can change the bridge setting while this screen is open.
    now = time.monotonic()
    if now >= self._next_bridge_poll:
      self._next_bridge_poll = now + 1.0
      self._refresh_bridge()

    if ui_state.sm.updated["selfdriveState"]:
      personality = PERSONALITY_TO_INT[ui_state.sm["selfdriveState"].personality]
      if personality != ui_state.personality and ui_state.started:
        self._personality_toggle.set_value(self._personality_toggle._options[personality])
      ui_state.personality = personality

  def show_event(self):
    super().show_event()
    self._update_toggles()

  def _update_toggles(self):
    ui_state.update_params()

    # CP gating for experimental mode
    if ui_state.CP is not None:
      if ui_state.has_longitudinal_control:
        self._experimental_btn.set_visible(True)
        self._personality_toggle.set_visible(True)
      else:
        # no long for now
        self._experimental_btn.set_visible(False)
        self._experimental_btn.set_checked(False)
        #self._personality_toggle.set_visible(False)
        ui_state.params.remove("ExperimentalMode")

    # Refresh toggles from params to mirror external changes
    self._refresh_bridge()
    self._clock_date.set_checked(bool(ui_state.params.get(SHOW_DATE, return_default=True)))
    self._blinker_turn.set_checked(blinker_turn_desire_enabled(ui_state.params))
    self._turn_speed_cap.set_checked(blinker_turn_speed_cap_enabled(ui_state.params))
    for key, item in self._refresh_toggles:
      item.set_checked(ui_state.params.get_bool(key))

  def _refresh_bridge(self):
    self._hioniq_toggle.set_checked(ui_state.params.get_bool("HioniqBridgeEnabled"))
