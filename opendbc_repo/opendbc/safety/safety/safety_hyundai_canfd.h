#pragma once

#include "safety_declarations.h"
#include "safety_hyundai_common.h"
#include "safety_hyundai_spas.h"

// Upstream values (commaai/opendbc master modes/hyundai_canfd.h). The tx hook used to shadow these with
// max_steer 512 and rate 10/10 and then ignore the result.
const TorqueSteeringLimits HYUNDAI_CANFD_STEERING_LIMITS = {
  .max_steer = 270,
  .max_rt_delta = 112,
  .max_rt_interval = 250000,
  .max_rate_up = 2,
  .max_rate_down = 3,
  .driver_torque_allowance = 250,
  .driver_torque_multiplier = 2,
  .type = TorqueDriverLimited,

  // the EPS faults when the steering angle is above a certain threshold for too long. to prevent this,
  // we allow setting torque actuation bit to 0 while maintaining the requested torque value for two consecutive frames
  .min_valid_request_frames = 89,
  .max_invalid_request_frames = 2,
  .min_valid_request_rt_interval = 810000,  // 810ms; a ~10% buffer on cutting every 90 frames
  .has_steer_req_tolerance = true,
};

const CanMsg HYUNDAI_CANFD_HDA2_TX_MSGS[] = {
  {0x50, 0, 16},  // LKAS
  {0x1CF, 1, 8},  // CRUISE_BUTTON
  {0x2A4, 0, 24}, // CAM_0x2A4
};

const CanMsg HYUNDAI_CANFD_HDA2_ALT_STEERING_TX_MSGS[] = {
  {0x110, 0, 32}, // LKAS_ALT
  {0x1CF, 1, 8},  // CRUISE_BUTTON
  {0x362, 0, 32}, // CAM_0x362
  {0x1AA, 1, 16}, // CRUISE_ALT_BUTTONS , carrot
};

const CanMsg HYUNDAI_CANFD_HDA2_LONG_TX_MSGS[] = {
  {0x10B, 2, 16}, // ALT2 button intent; consumed, never sent directly
  {0x50, 0, 16},  // LKAS
  {0x1CF, 0, 8},  // CRUISE_BUTTON
  {0x1CF, 1, 8},  // CRUISE_BUTTON
  {0x1CF, 2, 8},  // CRUISE_BUTTON
  {0x1AA, 0, 16}, // CRUISE_ALT_BUTTONS , carrot
  {0x1AA, 1, 16}, // CRUISE_ALT_BUTTONS , carrot
  {0x1AA, 2, 16}, // CRUISE_ALT_BUTTONS , carrot
  {0x2A4, 0, 24}, // CAM_0x2A4
  {0x51, 0, 32},  // ADRV_0x51
  {0x730, 1, 8},  // tester present for ADAS ECU disable
  {0x12A, 1, 16}, // LFA
  {0x160, 1, 16}, // ADRV_0x160
  {0x1E0, 1, 16}, // LFAHDA_CLUSTER
  {0x1A0, 1, 32}, // CRUISE_INFO
  {0x1EA, 1, 32}, // ADRV_0x1ea
  {0x200, 1, 8},  // ADRV_0x200
  {0x345, 1, 8},  // ADRV_0x345
  {0x1DA, 1, 32}, // ADRV_0x1da

  {0x12A, 0, 16}, // LFA
  {0x1E0, 0, 16}, // LFAHDA_CLUSTER
  {0x160, 0, 16}, // ADRV_0x160
  {0x1EA, 0, 32}, // ADRV_0x1ea
  {0x200, 0, 8},  // ADRV_0x200
  {0x1A0, 0, 32}, // CRUISE_INFO
  {0x345, 0, 8},  // ADRV_0x345
  {0x1DA, 0, 32}, // ADRV_0x1da

  {0x362, 0, 32}, // CAM_0x362
  {0x362, 1, 32}, // CAM_0x362
  {0x2a4, 1, 24}, // CAM_0x2a4

  {0x110, 0, 32}, // LKAS_ALT (272)
  {0x110, 1, 32}, // LKAS_ALT (272)

  {0x50, 1, 16}, // 
  {0x51, 1, 32}, // 

  {353, 0, 32}, // ADRV_353
  {354, 0, 32}, // CORNER_RADAR_HIGHWAY
  {512, 0, 8}, // ADRV_0x200
  {1187, 2, 8}, // 4A3
  {1204, 2, 8}, // 4B4

  {203, 0, 24}, // CB
  {373, 2, 24}, // TCS(0x175)
  {506, 2, 32}, // CLUSTER_SPEED_LIMIT
  {234, 2, 24}, // MDPS
  {687, 2, 8}, // STEER_TOUCH_2AF

  {0x4BE, 2, 8}, // NEW_MSG_4BE (may be corner radar enabler x)
  {0x4B9, 2, 8}, // NEW_MSG_4B9 (may be corner radar enabler)
};

const CanMsg HYUNDAI_CANFD_HDA1_TX_MSGS[] = {
  {0x10B, 2, 16}, // ALT2 button intent; CAMERA_SCC + longitudinal only
  {0x12A, 0, 16}, // LFA
  {0x1A0, 0, 32}, // CRUISE_INFO
  {0x1CF, 0, 8},  // CRUISE_BUTTON
  {0x1CF, 2, 8},  // CRUISE_BUTTON
  {0x1E0, 0, 16}, // LFAHDA_CLUSTER
  {0x160, 0, 16}, // ADRV_0x160
  {0x7D0, 0, 8},  // tester present for radar ECU disable
  {0x1AA, 2, 16}, // CRUISE_ALT_BUTTONS , carrot
  {203, 0, 24}, // CB
  {373, 2, 24}, // TCS(0x175)

  {353, 0, 32}, // ADRV_353
  {354, 0, 32}, // CORNER_RADAR_HIGHWAY
  {512, 0, 8}, // ADRV_0x200
  {1187, 2, 8}, // 4A3
  {1204, 2, 8}, // 4B4
  {373, 2, 24}, // TCS(0x175)
  {234, 2, 24}, // MDPS
  {687, 2, 8}, // STEER_TOUCH_2AF

};


// *** Addresses checked in rx hook ***
// EV, ICE, HYBRID: ACCELERATOR (0x35), ACCELERATOR_BRAKE_ALT (0x100), ACCELERATOR_ALT (0x105)
#define HYUNDAI_CANFD_COMMON_RX_CHECKS(pt_bus)                                                                              \
  {.msg = {{0x35, (pt_bus), 32, .max_counter = 0xffU, .frequency = 100U},                   \
           {0x100, (pt_bus), 32, .max_counter = 0xffU, .frequency = 100U},                  \
           {0x105, (pt_bus), 32, .max_counter = 0xffU, .frequency = 100U}}},                \
  {.msg = {{0x175, (pt_bus), 24, .max_counter = 0xffU, .frequency = 50U}, { 0 }, { 0 }}},  \
  {.msg = {{0xa0, (pt_bus), 24, .max_counter = 0xffU, .frequency = 100U}, { 0 }, { 0 }}},   \
  {.msg = {{0xea, (pt_bus), 24, .max_counter = 0xffU, .frequency = 100U}, { 0 }, { 0 }}},   \

#define HYUNDAI_CANFD_BUTTONS_ADDR_CHECK(pt_bus)                                                                            \
  {.msg = {{0x1cf, (pt_bus), 8, .ignore_checksum = true, .max_counter = 0xfU, .frequency = 50U}, { 0 }, { 0 }}}, \

#define HYUNDAI_CANFD_ALT_BUTTONS_ADDR_CHECK(pt_bus)                                                                            \
  {.msg = {{0x1aa, (pt_bus), 16, .ignore_checksum = true, .max_counter = 0xffU, .frequency = 50U}, { 0 }, { 0 }}},   \

// SCC_CONTROL (from ADAS unit or camera)
#define HYUNDAI_CANFD_SCC_ADDR_CHECK(scc_bus)                                                                                 \
  {.msg = {{0x1a0, (scc_bus), 32, .max_counter = 0xffU, .frequency = 50U}, { 0 }, { 0 }}}, \

//static bool hyundai_canfd_alt_buttons = false;
//static bool hyundai_canfd_hda2_alt_steering = false;

// *** Non-HDA2 checks ***
// Camera sends SCC messages on HDA1.
// Both button messages exist on some platforms, so we ensure we track the correct one using flag
RxCheck hyundai_canfd_rx_checks[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
  HYUNDAI_CANFD_BUTTONS_ADDR_CHECK(0)
  HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
};
RxCheck hyundai_canfd_alt_buttons_rx_checks[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
  HYUNDAI_CANFD_ALT_BUTTONS_ADDR_CHECK(0)
  HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
};

// Longitudinal checks for HDA1
RxCheck hyundai_canfd_long_rx_checks[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
  HYUNDAI_CANFD_BUTTONS_ADDR_CHECK(0)
};
RxCheck hyundai_canfd_long_alt_buttons_rx_checks[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
  HYUNDAI_CANFD_ALT_BUTTONS_ADDR_CHECK(0)
};

// Radar sends SCC messages on these cars instead of camera
RxCheck hyundai_canfd_radar_scc_rx_checks[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
  HYUNDAI_CANFD_BUTTONS_ADDR_CHECK(0)
  HYUNDAI_CANFD_SCC_ADDR_CHECK(0)
};
RxCheck hyundai_canfd_radar_scc_alt_buttons_rx_checks[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
  HYUNDAI_CANFD_ALT_BUTTONS_ADDR_CHECK(0)
  HYUNDAI_CANFD_SCC_ADDR_CHECK(0)
};


// *** HDA2 checks ***
// E-CAN is on bus 1, ADAS unit sends SCC messages on HDA2.
// Does not use the alt buttons message
RxCheck hyundai_canfd_hda2_rx_checks[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(1)
  HYUNDAI_CANFD_BUTTONS_ADDR_CHECK(1)  // TODO: carrot: canival no 0x1cf
  HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
};
RxCheck hyundai_canfd_hda2_rx_checks_scc2[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
  HYUNDAI_CANFD_BUTTONS_ADDR_CHECK(0)  // TODO: carrot: canival no 0x1cf
  HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
};
RxCheck hyundai_canfd_hda2_alt_buttons_rx_checks[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(1)
  HYUNDAI_CANFD_ALT_BUTTONS_ADDR_CHECK(1)
  HYUNDAI_CANFD_SCC_ADDR_CHECK(1)
};
RxCheck hyundai_canfd_hda2_alt_buttons_rx_checks_scc2[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
  HYUNDAI_CANFD_ALT_BUTTONS_ADDR_CHECK(0)
  HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
};
RxCheck hyundai_canfd_hda2_long_rx_checks[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(1)
  HYUNDAI_CANFD_BUTTONS_ADDR_CHECK(1)  // TODO: carrot: canival no 0x1cf
};
RxCheck hyundai_canfd_hda2_long_rx_checks_scc2[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
  HYUNDAI_CANFD_BUTTONS_ADDR_CHECK(0)  
};
RxCheck hyundai_canfd_hda2_long_alt_buttons_rx_checks[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(1)
  HYUNDAI_CANFD_ALT_BUTTONS_ADDR_CHECK(1)
};
RxCheck hyundai_canfd_hda2_long_alt_buttons_rx_checks_scc2[] = {
  HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
  HYUNDAI_CANFD_ALT_BUTTONS_ADDR_CHECK(0)
};


const int HYUNDAI_PARAM_CANFD_ALT_BUTTONS = 32;
const int HYUNDAI_PARAM_CANFD_HDA2_ALT_STEERING = 128;
bool hyundai_canfd_alt_buttons = false;
bool hyundai_canfd_hda2_alt_steering = false;
bool hyundai_canfd_buffered_fwd = false;
const int HYUNDAI_PARAM_CANFD_CLUSTER_DIRECT_TX = 2048;
// HyundaiSafetyFlags.CANFD_ANGLE_STEERING (HyundaiFlags.ANGLE_CONTROL): steering on LFA_ALT, upstream PR 2421's bit
const int HYUNDAI_PARAM_CANFD_ANGLE_STEERING = 1024;
bool hyundai_canfd_angle_steering = false;
bool hyundai_canfd_cluster_rx_forwarding = false;
// CanfdBlinkerKick (HyundaiSafetyFlags.CANFD_BLINKER_KICK, camera-SCC harness only, see hyundai_canfd_init). Without it
// 0x7B1/0x165/0x16A are handled exactly as in carrot-wip: only through the CANFD_SPAS_BLINKERS lease.
const int HYUNDAI_PARAM_CANFD_BLINKER_KICK = 32768;
static bool hyundai_canfd_kick = false;

int hyundai_canfd_hda2_get_lkas_addr(void) {
  return hyundai_canfd_hda2_alt_steering ? 0x110 : 0x50;
}

static uint8_t hyundai_canfd_get_counter(const CANPacket_t* to_push) {
  uint8_t ret = 0;
  if (GET_LEN(to_push) == 8U) {
    ret = GET_BYTE(to_push, 1) >> 4;
  }
  else {
    ret = GET_BYTE(to_push, 2);
  }
  return ret;
}

static uint32_t hyundai_canfd_get_checksum(const CANPacket_t* to_push) {
  uint32_t chksum = GET_BYTE(to_push, 0) | (GET_BYTE(to_push, 1) << 8);
  return chksum;
}


typedef struct {
  int addr;
  int bus;              // forwarding block 대상 tx bus: 0 or 2
  int hz;
  uint32_t timeout_us;
  uint32_t last_tx_us;
  uint32_t last_tx_tick;
  bool tx_active;
} CanfdTxState;

// forwarding block용: bus 0,2만 사용
CanfdTxState canfd_tx_states[] = {
  {0x50,  0, 100, 0U, 0U, 0U, false}, // 80:  LKAS
  {0x51,  0, 100, 0U, 0U, 0U, false}, // 81:  ADRV_0x51
  {0x110, 0, 100, 0U, 0U, 0U, false}, // 272: LKAS_ALT
  {0x12A, 0, 100, 0U, 0U, 0U, false}, // 298: LFA
  {0x160, 0, 50,  0U, 0U, 0U, false}, // 352: ADRV_0x160
  {0x161, 0, 20,  0U, 0U, 0U, false}, // 353: ADRV_0x161
  {0x162, 0, 20,  0U, 0U, 0U, false}, // 354: CCNC_0x162
  {0x1A0, 0, 50,  0U, 0U, 0U, false}, // 416: SCC_CONTROL
  {0x1DA, 0, 1,   0U, 0U, 0U, false}, // 474: ADRV_0x1da
  {0x1E0, 0, 20,  0U, 0U, 0U, false}, // 480: LFAHDA_CLUSTER
  {0x1EA, 0, 20,  0U, 0U, 0U, false}, // 490: ADRV_0x1ea
  {0x200, 0, 20,  0U, 0U, 0U, false}, // 512: ADRV_0x200
  {0x2A4, 0, 20,  0U, 0U, 0U, false}, // 676: CAM_0x2a4
  {0x345, 0, 5,   0U, 0U, 0U, false}, // 837: ADRV_0x345
  {0x362, 0, 10,  0U, 0U, 0U, false}, // 866: CAM_0x362
  {0x0CB, 0, 100, 0U, 0U, 0U, false}, // 203: LFA_ALT

  {0x175, 2, 50,  0U, 0U, 0U, false}, // 373: TCS
  {0x1AA, 2, 50,  0U, 0U, 0U, false}, // 426: CRUISE_ALT_BUTTONS
  {0x1CF, 2, 50,  0U, 0U, 0U, false}, // 463: CRUISE_BUTTON
  {0x1FA, 2, 10,  0U, 0U, 0U, false}, // 506: CLUSTER_SPEED_LIMIT
  {0x0EA, 2, 100, 0U, 0U, 0U, false}, // 234: MDPS
  {0x2AF, 2, 10,  0U, 0U, 0U, false}, // 687: STEER_TOUCH_2AF
  {0x4A3, 2, 5,   0U, 0U, 0U, false}, // 1187: HDA_INFO_4A3
  {0x4B4, 2, 10,  0U, 0U, 0U, false}, // 1204: NEW_MSG_4B4
  {0x4BE, 2, 10,  0U, 0U, 0U, false}, // 1214: NEW_MSG_4BE
  {0x4B9, 2, 10,  0U, 0U, 0U, false}, // 1209: NEW_MSG_4B9

  {0, 0, 0, 0U, 0U, 0U, false},
};

static CanfdTxState* find_canfd_tx_state(int bus, int addr) {
  for (int i = 0; canfd_tx_states[i].addr > 0; i++) {
    if ((canfd_tx_states[i].addr == addr) && (canfd_tx_states[i].bus == bus)) {
      return &canfd_tx_states[i];
    }
  }
  return NULL;
}


static void hyundai_canfd_set_counter(CANPacket_t* to_push, uint8_t counter) {
  if (GET_LEN(to_push) == 8U) {
    to_push->data[1] = (to_push->data[1] & 0x0FU) | ((counter & 0x0FU) << 4);
  }
  else {
    to_push->data[2] = counter;
  }
}

static void hyundai_canfd_set_checksum(CANPacket_t* to_push, uint16_t checksum) {
  to_push->data[0] = (uint8_t)(checksum & 0xFFU);
  to_push->data[1] = (uint8_t)((checksum >> 8U) & 0xFFU);
}

static void hyundai_canfd_update_checksum(CANPacket_t* to_push) {
  to_push->data[0] = 0U;
  to_push->data[1] = 0U;
  uint32_t checksum = hyundai_common_canfd_compute_checksum(to_push);
  hyundai_canfd_set_checksum(to_push, (uint16_t)checksum);
}
#include "safety_hyundai_canfd_alt_buttons.h"
#include "safety_hyundai_canfd_cluster.h"

static void canfd_apply_counter_and_update_checksum(CANPacket_t* dst, uint8_t counter) {
  hyundai_canfd_set_counter(dst, counter);
  hyundai_canfd_update_checksum(dst);
}
static void canfd_record_tx_time(int bus, int addr, bool tx) {
  CanfdTxState* st = find_canfd_tx_state(bus, addr);
  if (st != NULL) {
    st->tx_active = tx;
    st->last_tx_us = tx ? microsecond_timer_get() : 0U;
    st->last_tx_tick = safety_mode_cnt;
  }
}

static bool canfd_should_block_fwd(int tx_bus, int addr, uint32_t now) {
  CanfdTxState* st = find_canfd_tx_state(tx_bus, addr);
  if (st == NULL) {
    return false;
  }
  // The microsecond timer wraps every ~71 minutes. A zero timestamp is not
  // evidence of TX, and an old nonzero timestamp must not become fresh again
  // after an entire wrap with no traffic on this ID. The independent 1 Hz
  // safety-mode clock bounds that case without shortening the longest (1.02 s)
  // timeout, which can cross two tick boundaries. Init resets both clocks' state.
  if (st->tx_active && (((safety_mode_cnt - st->last_tx_tick) > 2U) ||
                        ((now - st->last_tx_us) >= st->timeout_us))) {
    st->tx_active = false;
  }
  return st->tx_active;
}

#define CANFD_BFWD_MAX_QUEUE 6
#define CANFD_BFWD_START_COUNT 2
#define CANFD_BFWD_REUSE_MAX 2
// Drain a persistent LFA backlog caused by producer/stock clock drift, one command
// at a time. Require 100 consecutive deep, request-ON pops so fault-avoidance OFF
// pulses and their minimum ON run are not shortened by trimming. Only skip when
// the step from the last output is no larger than the ordinary next output's step,
// and at most 10. Keep the six-entry burst reserve, prefill and other IDs unchanged.
#define CANFD_BFWD_TARGET_COUNT 2U
#define CANFD_BFWD_TRIM_POPS 100U  // > 89 valid request frames; <= 255 (uint8_t deep_pops)
#define CANFD_BFWD_TRIM_MAX_STEP 10
#define CANFD_BFWD_DIAG_INTERVAL_US 5000000U

typedef struct {
  int addr;
  int dst_bus;
  bool enabled;
  bool trim;

  bool started;
  uint8_t head;
  uint8_t tail;
  uint8_t count;

  uint8_t reuse_left;
  bool has_last_pkt;
  CANPacket_t last_pkt;

  uint32_t last_push_us;
  uint32_t last_push_dt_us;
  uint32_t overflow_count;
  uint8_t deep_pops;
  uint32_t trim_count;
  uint32_t reuse_diag_last_us;
  uint32_t reuse_diag_count;
  uint32_t reuse_diag_exhausted;
  uint32_t reuse_diag_max_age_us;
  uint32_t reuse_diag_max_dt_us;

  CANPacket_t q[CANFD_BFWD_MAX_QUEUE];
} CanfdBufferedFwd;

CanfdBufferedFwd canfd_bfwd[] = {
  {.addr = 0x1A0, .dst_bus = 0, .enabled = true },  // SCC_CONTROL
  {.addr = 0x12A, .dst_bus = 0, .enabled = true, .trim = true },  // LFA
  {.addr = 0x0CB, .dst_bus = 0, .enabled = true },  // LFA_ALT
  {.addr = 0x0EA, .dst_bus = 2, .enabled = true },  // MDPS
  {.addr = 0x1AA, .dst_bus = 2, .enabled = true },  // CRUISE_ALT_BUTTONS
  // {.addr = 0x1CF, .dst_bus = 2, .enabled = true },  // CRUISE_BUTTON
  {.addr = 0x175, .dst_bus = 2, .enabled = true },  // TCS
  { 0 },
};

// CanfdBlinkerKick: on the Ioniq 5 PE the parking ECU never answered 0x7B1 (0 of ~180 requests, 2026-10-24..11-05
// drives) and kept its own SPAS1/SPAS2 at 50 Hz on bus 0. A host frame with the same id queued at a random moment can
// start together with the stock one: error frames in 78 of 111 kicks, bus-off in 33. So while the stock stream is on
// the bus the newest host frame is held here and sent right behind the next stock frame (rx_tx hook); the ECU has
// nothing pending for the next 20 ms. Without a stock stream (ECU silenced) frames go out directly. CANFD_BLINKER_KICK only.
typedef struct {
  CANPacket_t pkt;
  bool pending;
  uint32_t push_us;
  uint32_t stock_us;
} HyundaiSpasPiggyback;
static HyundaiSpasPiggyback hyundai_spas_pb[2];  // 0x165, 0x16A
#define HYUNDAI_SPAS_PB_STOCK_US 100000U  // stock stream counts as present this long after its last frame
#define HYUNDAI_SPAS_PB_HOLD_US 50000U    // a held frame older than this is dropped, not sent

static void canfd_copy_packet(CANPacket_t* dst, const CANPacket_t* src) {
  dst->fd = src->fd;
  dst->returned = 0U;
  dst->rejected = 0U;
  dst->extended = src->extended;
  dst->addr = src->addr;
  dst->bus = src->bus;
  dst->data_len_code = src->data_len_code;
  for (uint8_t i = 0U; i < GET_LEN(src); i++) {
    dst->data[i] = src->data[i];
  }
}
static CanfdBufferedFwd* canfd_bfwd_find(int addr, int dst_bus) {
  for (int i = 0; canfd_bfwd[i].addr > 0; i++) {
    if (canfd_bfwd[i].enabled &&
      (canfd_bfwd[i].addr == addr) &&
      (canfd_bfwd[i].dst_bus == dst_bus)) {
      return &canfd_bfwd[i];
    }
  }
  return NULL;
}

static void canfd_bfwd_reset(CanfdBufferedFwd* st) {
  st->started = false;
  st->head = 0U;
  st->tail = 0U;
  st->count = 0U;
  st->reuse_left = 0U;
  st->has_last_pkt = false;
  st->last_pkt = (CANPacket_t){0};
  st->last_push_us = 0U;
  st->last_push_dt_us = 0U;
  st->overflow_count = 0U;
  st->deep_pops = 0U;
  st->trim_count = 0U;
  st->reuse_diag_last_us = 0U;
  st->reuse_diag_count = 0U;
  st->reuse_diag_exhausted = 0U;
  st->reuse_diag_max_age_us = 0U;
  st->reuse_diag_max_dt_us = 0U;
}
static void canfd_bfwd_push(CanfdBufferedFwd* st, const CANPacket_t* pkt) {
  if ((st == NULL) || !st->enabled) return;
  if (GET_BUS(pkt) != st->dst_bus) return;

  uint32_t now = microsecond_timer_get();
  if (st->last_push_us != 0U) {
    st->last_push_dt_us = now - st->last_push_us;
  }
  st->last_push_us = now;

  // Keep the newest host commands when a burst fills the queue.
  if (st->count >= CANFD_BFWD_MAX_QUEUE) {
    st->head = (st->head + 1U) % CANFD_BFWD_MAX_QUEUE;
    st->count--;
    st->overflow_count++;
    st->deep_pops = 0U;
  }

  canfd_copy_packet(&st->q[st->tail], pkt);
  st->tail = (st->tail + 1U) % CANFD_BFWD_MAX_QUEUE;
  st->count++;

  // Start with one command in reserve. Waiting for both queue entries before
  // the first pop absorbs roughly one control cycle of host/IPC/SPI jitter.
  if (st->count >= CANFD_BFWD_START_COUNT) {
    st->started = true;
  }
}

// LFA layout as in hyundai_canfd_tx_hook: torque in bytes 5-6, steer request bit 52.
static int canfd_bfwd_lfa_torque(const CANPacket_t* pkt) {
  return (int)(((GET_BYTE(pkt, 6) & 0xFU) << 7U) | (GET_BYTE(pkt, 5) >> 1U)) - 1024;
}

static bool canfd_bfwd_trim_active(const CanfdBufferedFwd* st) {
  const CANPacket_t* drop = &st->q[st->head];
  const CANPacket_t* next = &st->q[(st->head + 1U) % CANFD_BFWD_MAX_QUEUE];
  return GET_BIT(drop, 52U) && GET_BIT(next, 52U) &&
         (!st->has_last_pkt || GET_BIT(&st->last_pkt, 52U));
}

static bool canfd_bfwd_trim_ok(const CanfdBufferedFwd* st) {
  const CANPacket_t* drop = &st->q[st->head];
  const CANPacket_t* next = &st->q[(st->head + 1U) % CANFD_BFWD_MAX_QUEUE];
  int last = canfd_bfwd_lfa_torque(&st->last_pkt);
  int step = canfd_bfwd_lfa_torque(next) - last;
  int normal_step = canfd_bfwd_lfa_torque(drop) - last;
  // Merely bounding the skipped step by 10 would turn 0 -> 5 -> 10 into 0 -> 10.
  return st->has_last_pkt && (ABS(step) <= CANFD_BFWD_TRIM_MAX_STEP) && (ABS(step) <= ABS(normal_step));
}

static bool canfd_bfwd_pop(CanfdBufferedFwd* st, CANPacket_t* pkt) {
  if ((st == NULL) || !st->enabled) {
    return false;
  }

  if (!st->started || (st->count == 0U)) {
    return false;
  }

  // Backlog trim, see CANFD_BFWD_TRIM_POPS.
  if (st->trim && (st->count > CANFD_BFWD_TARGET_COUNT) && canfd_bfwd_trim_active(st)) {
    if (st->deep_pops < CANFD_BFWD_TRIM_POPS) {
      st->deep_pops++;
    }
    if ((st->deep_pops >= CANFD_BFWD_TRIM_POPS) && canfd_bfwd_trim_ok(st)) {
      st->head = (st->head + 1U) % CANFD_BFWD_MAX_QUEUE;
      st->count--;
      st->trim_count++;
      st->deep_pops = 0U;
    }
  } else {
    st->deep_pops = 0U;
  }

  canfd_copy_packet(pkt, &st->q[st->head]);
  st->head = (st->head + 1U) % CANFD_BFWD_MAX_QUEUE;
  st->count--;

  // 마지막 정상 packet 저장
  canfd_copy_packet(&st->last_pkt, pkt);
  st->has_last_pkt = true;
  st->reuse_left = CANFD_BFWD_REUSE_MAX;

  if (st->count == 0U) {
    st->started = false;
  }

  return true;
}
// LFA_ALT: LKAS_ANGLE_ACTIVE (byte 3 upper nibble) 2 = steering
static bool canfd_bfwd_has_active_angle(const CanfdBufferedFwd* st) {
  bool active = false;
  for (uint8_t i = 0U; i < st->count; i++) {
    const CANPacket_t* q = &st->q[(st->head + i) % CANFD_BFWD_MAX_QUEUE];
    active = active || ((GET_BYTE(q, 3) >> 4) == 2U);
  }
  return active;
}

// Drop the active commands at the end of the queue and keep the inactive ones before them. An accepted inactive
// command clears every queued active one (hyundai_canfd_tx_hook), so the queue holds inactive commands first.
static void canfd_bfwd_drop_trailing_active_angle(CanfdBufferedFwd* st) {
  while ((st->count > 0U) &&
         ((GET_BYTE(&st->q[(st->head + st->count - 1U) % CANFD_BFWD_MAX_QUEUE], 3) >> 4) == 2U)) {
    st->count--;
  }
  st->tail = (st->head + st->count) % CANFD_BFWD_MAX_QUEUE;
  st->deep_pops = 0U;
}

// Drop every queued command; the next push is sent on the next stock frame (no prefill wait, no reuse of an older one).
static void canfd_bfwd_flush(CanfdBufferedFwd* st) {
  st->head = st->tail;
  st->count = 0U;
  st->deep_pops = 0U;
}

static bool canfd_bfwd_reuse_last(CanfdBufferedFwd* st, CANPacket_t* pkt) {
  if ((st == NULL) || !st->enabled) {
    return false;
  }

  if (!st->has_last_pkt || (st->reuse_left == 0U)) {
    return false;
  }

  canfd_copy_packet(pkt, &st->last_pkt);
  st->reuse_left--;

  return true;
}




// *** LFA_ALT (0xCB) angle steering ***
// The Ioniq 9 MDPS takes angle commands on LFA_ALT. Upstream openpilot/opendbc has no check for this message.
// The checks follow the LFA_ALT branch of sunnypilot/opendbc PR 119 (unmerged, 2026-12), which applies upstream's
// steer_angle_cmd_checks_vm (opendbc lateral.h: ISO 11270 lateral accel and jerk through a vehicle model).
// LKAS_ANGLE_ACTIVE: byte 3 upper nibble, 2 = steering; LKAS_ANGLE_CMD: 14-bit signed from bit 32, 0.1 deg,
// same sign as MDPS STEERING_ANGLE_2 below; LKAS_ANGLE_MAX_TORQUE: byte 6.
#define HYUNDAI_CANFD_LFA_ALT_MAX_ANGLE 1750  // 175.0 deg: the MDPS faults above ~175 deg, the car controller clips to 175
#define HYUNDAI_CANFD_ANGLE_DEG_TO_CAN 10.0f
#define HYUNDAI_CANFD_ANGLE_FREQUENCY 100U
#define HYUNDAI_CANFD_ANGLE_RT_INTERVAL 250000U
#define HYUNDAI_CANFD_ANGLE_MAX_GAIN 250U    // ADAS_ACIAnglTqRedcGainVal 251-255 reserved
// HYUNDAI_IONIQ_9: calc_slip_factor(VehicleModel(CP)), CP.steerRatio and CP.wheelbase of this tree's CarParams
// (mass 2641 incl. cargo, tire stiffness factor 1.0); the same values as sunnypilot's Ioniq 9 model.
static const float HYUNDAI_CANFD_SLIP_FACTOR = -0.0005358728631328634f;
static const float HYUNDAI_CANFD_STEER_RATIO = 16.02f;
static const float HYUNDAI_CANFD_WHEELBASE = 3.13f;

static uint32_t hyundai_canfd_angle_rt_msgs = 0U;
static uint32_t hyundai_canfd_ts_angle_check_last = 0U;
static bool hyundai_canfd_angle_baseline_reset = false;  // the last angle check moved the baseline to the measured angle
static int hyundai_canfd_rx_cruise_button = 0;
// last RX of WHEEL_SPEEDS (0xA0) and MDPS (0xEA), both 100 Hz, for steering without controls_allowed
#define HYUNDAI_CANFD_LAT_RX_TIMEOUT 100000U  // 100 ms, 10 missed frames
static bool hyundai_canfd_speed_seen = false;
static bool hyundai_canfd_mdps_seen = false;
static uint32_t hyundai_canfd_ts_speed_last = 0U;
static uint32_t hyundai_canfd_ts_mdps_last = 0U;
// last RX of the driver's cruise buttons (0x1CF or 0x1AA, 50 Hz) and the camera's own SCC state (LONG + CAMERA_SCC)
static bool hyundai_canfd_button_seen = false;
static uint32_t hyundai_canfd_ts_button_last = 0U;
static bool hyundai_canfd_stock_cruise_seen = false;  // first camera SCC_CONTROL since init handled
static bool hyundai_canfd_stock_adopt_blocked = false;  // driver CANCEL / MAIN / brake seen since init

static bool hyundai_canfd_rx_fresh(bool seen, uint32_t ts_last) {
  return seen && (get_ts_elapsed(microsecond_timer_get(), ts_last) <= HYUNDAI_CANFD_LAT_RX_TIMEOUT);
}

// VehicleModel.curvature_factor() and get_steer_from_curvature()
static float hyundai_canfd_angle_from_curvature(float curvature, float speed) {
  const float curvature_factor = 1.0f / (1.0f - (HYUNDAI_CANFD_SLIP_FACTOR * speed * speed)) / HYUNDAI_CANFD_WHEELBASE;
  return curvature * HYUNDAI_CANFD_STEER_RATIO / curvature_factor * 57.29577951308232f;
}

// upstream limit_to_can(limit, angle_deg_to_can, 1.0f)
static int hyundai_canfd_angle_to_can(float angle) {
  return (int)((angle * HYUNDAI_CANFD_ANGLE_DEG_TO_CAN) + 1.0f);
}

// Lateral authority. Upstream requires controls_allowed. This fork steers without engagement when AlwaysLateral
// is on (default 1, about 15% of steering time on the 2026-12-13 drives), the Carrot always-on-lateral design
// that safety.h also keeps (aol_allowed). Panda cannot see that setting, so engaged or not it requires the inputs
// of the limits below to be current: valid RX checks, and speed and measured angle received within 100 ms (the
// 1 Hz safety_tick alone starts valid and notices a stall only after 1-2 s). Driver torque always overrides on
// the MDPS.
static bool hyundai_canfd_lat_allowed(void) {
  return !safety_rx_checks_invalid &&
         hyundai_canfd_rx_fresh(hyundai_canfd_speed_seen, hyundai_canfd_ts_speed_last) &&
         hyundai_canfd_rx_fresh(hyundai_canfd_mdps_seen, hyundai_canfd_ts_mdps_last);
}

// upstream steer_angle_cmd_checks_vm and steer_angle_cmd_common_checks, lat_allowed in place of controls_allowed
static bool hyundai_canfd_angle_cmd_checks(int desired_angle, bool steer_control_enabled, bool lat_allowed) {
  // highway curves are rolled in the direction of the turn, add tolerance to compensate
  const float max_lateral_accel = 3.0f + (9.81f * 0.06f);  // ISO 11270 3.0 m/s^2 + average road roll, ~3.6 m/s^2
  const float max_lateral_jerk = 3.0f + (9.81f * 0.06f);   // lower than ISO 11270's 5.0 m/s^3, ~3.6 m/s^3
  const int max_angle = HYUNDAI_CANFD_LFA_ALT_MAX_ANGLE;
  bool violation = false;

  if (lat_allowed && steer_control_enabled) {
    const float fudged_speed = MAX((vehicle_speed.min / VEHICLE_SPEED_FACTOR) - 1.0f, 1.0f);
    const float speed_sq = fudged_speed * fudged_speed;

    // ISO lateral jerk: max angle change per frame, symmetric up and down
    const float max_angle_delta = hyundai_canfd_angle_from_curvature(max_lateral_jerk / speed_sq, fudged_speed) /
                                  (float)HYUNDAI_CANFD_ANGLE_FREQUENCY;
    const int max_angle_delta_can = hyundai_canfd_angle_to_can(max_angle_delta);
    violation |= (desired_angle > (desired_angle_last + max_angle_delta_can)) ||
                 (desired_angle < (desired_angle_last - max_angle_delta_can));

    // ISO lateral accel
    const int max_angle_can = hyundai_canfd_angle_to_can(hyundai_canfd_angle_from_curvature(max_lateral_accel / speed_sq, fudged_speed));
    violation |= (desired_angle > max_angle_can) || (desired_angle < -max_angle_can);

    // real time message rate (upstream rt_angle_rate_limit_check)
    const uint32_t ts = microsecond_timer_get();
    const int max_rt_msgs = (int)(((((float)HYUNDAI_CANFD_ANGLE_FREQUENCY * (float)HYUNDAI_CANFD_ANGLE_RT_INTERVAL) / 1e6f) * 1.2f) + 1.0f);
    violation |= (int)hyundai_canfd_angle_rt_msgs > max_rt_msgs;
    hyundai_canfd_angle_rt_msgs += 1U;
    if (get_ts_elapsed(ts, hyundai_canfd_ts_angle_check_last) >= HYUNDAI_CANFD_ANGLE_RT_INTERVAL) {
      hyundai_canfd_angle_rt_msgs = 0U;
      hyundai_canfd_ts_angle_check_last = ts;
    }
  }
  desired_angle_last = desired_angle;

  // angle should be close to the measured angle while not steering
  if (!steer_control_enabled) {
    const int max_inactive_angle = CLAMP(angle_meas.max, -max_angle, max_angle) + 1;
    const int min_inactive_angle = CLAMP(angle_meas.min, -max_angle, max_angle) - 1;
    violation |= (desired_angle > max_inactive_angle) || (desired_angle < min_inactive_angle);
  }

  // no angle control without lateral authority, and never beyond the MDPS limit
  violation |= !lat_allowed && steer_control_enabled;
  violation |= (desired_angle > max_angle) || (desired_angle < -max_angle);

  // reset to the measured angle on a violation or without authority
  hyundai_canfd_angle_baseline_reset = violation || !lat_allowed;
  if (hyundai_canfd_angle_baseline_reset) {
    desired_angle_last = CLAMP(angle_meas.values[0], -max_angle, max_angle);
  }
  return violation;
}

static bool hyundai_canfd_lfa_alt_violation(const CANPacket_t *to_send) {
  const bool steer_angle_req = (GET_BYTE(to_send, 3) >> 4) == 2U;
  const int desired_angle = to_signed(((GET_BYTE(to_send, 5) & 0x3FU) << 8) | GET_BYTE(to_send, 4), 14);
  const uint8_t gain = GET_BYTE(to_send, 6);

  // the MDPS also acts on the level 1 interface and the emergency steering boost, which openpilot never requests
  const bool unrequested = ((GET_BYTE(to_send, 3) & 0xFU) != 0U) || ((GET_BYTE(to_send, 7) & 0x3U) != 0U) ||
                           (GET_BYTE(to_send, 8) != 0U);
  const bool bad_gain = (gain > HYUNDAI_CANFD_ANGLE_MAX_GAIN) || (!steer_angle_req && (gain != 0U));
  // such a frame is never sent, so it must not move the angle baseline or the message count
  return unrequested || bad_gain ||
         hyundai_canfd_angle_cmd_checks(desired_angle, steer_angle_req, hyundai_canfd_lat_allowed());
}

// upstream longitudinal_accel_checks: in range while longitudinal is allowed, or inactive. Never grants controls.
static bool hyundai_canfd_accel_violation(int desired_accel) {
  const bool accel_valid = get_longitudinal_allowed() &&
                           (desired_accel <= HYUNDAI_LONG_LIMITS.max_accel) && (desired_accel >= HYUNDAI_LONG_LIMITS.min_accel);
  return !(accel_valid || (desired_accel == HYUNDAI_LONG_LIMITS.inactive_accel));
}

// Upstream allows cancel with cruise engaged and resume with controls allowed. On CAMERA_SCC the host sends a
// camera-bound copy of the driver's button stream that replaces the stock one, so a rejected copy lets the
// driver's own frame through. Cancel only disengages. While controls are allowed the host may send any value:
// it adds its own SET/RES and its copy can lag the driver's frame (the 2026-12 replay saw NONE over a fresh
// press). Otherwise the value must be what the driver is pressing now: the host can neither invent an engage
// press nor hide one.
static bool hyundai_canfd_button_allowed(int button) {
  // a stale driver frame counts as no press: an old SET authorizes nothing
  const bool driver_fresh = hyundai_canfd_rx_fresh(hyundai_canfd_button_seen, hyundai_canfd_ts_button_last);
  const bool driver_same = button == (driver_fresh ? hyundai_canfd_rx_cruise_button : HYUNDAI_BTN_NONE);
  return (button == HYUNDAI_BTN_CANCEL) || driver_same || controls_allowed;
}

static void hyundai_canfd_rx_hook(const CANPacket_t *to_push) {
  hyundai_spas_rx(to_push, microsecond_timer_get());
  int bus = GET_BUS(to_push);
  int addr = GET_ADDR(to_push);

  int pt_bus = hyundai_canfd_hda2 ? 1 : 0;
  const int scc_bus = hyundai_camera_scc ? 2 : pt_bus;

  if (hyundai_camera_scc) pt_bus = 0;

  if (bus == pt_bus) {
    // driver torque
    // RX checks treat other lengths as unmonitored, so only a 24-byte frame may update the samples and freshness
    if ((addr == 0xea) && (GET_LEN(to_push) == 24U)) {
      int torque_driver_new = ((GET_BYTE(to_push, 11) & 0x1fU) << 8U) | GET_BYTE(to_push, 10);
      torque_driver_new -= 4095;
      update_sample(&torque_driver, torque_driver_new);

      // MDPS STEERING_ANGLE_2 (bit 128, 0.1 deg), the angle carstate uses for angle control cars
      int angle_meas_new = to_signed((GET_BYTE(to_push, 17) << 8) | GET_BYTE(to_push, 16), 16);
      update_sample(&angle_meas, angle_meas_new);
      hyundai_canfd_mdps_seen = true;
      hyundai_canfd_ts_mdps_last = microsecond_timer_get();
    }

    // cruise buttons
    const int button_addr = hyundai_canfd_alt_buttons ? 0x1aa : 0x1cf;
    if (addr == button_addr) {
      bool main_button = false;
      int cruise_button = 0;
      if (addr == 0x1cf) {
        cruise_button = GET_BYTE(to_push, 2) & 0x7U;
        main_button = GET_BIT(to_push, 19U);
      } else {
        cruise_button = (GET_BYTE(to_push, 4) >> 4) & 0x7U;
        main_button = GET_BIT(to_push, 34U);
      }
      hyundai_common_cruise_buttons_check(cruise_button, main_button);
      // the RX checks skip other lengths (unmonitored), so only the real frame is the driver's current button
      if (GET_LEN(to_push) == ((addr == 0x1cf) ? 8U : 16U)) {
        if ((cruise_button == HYUNDAI_BTN_CANCEL) || main_button) {
          hyundai_canfd_stock_adopt_blocked = true;
        }
        hyundai_canfd_rx_cruise_button = cruise_button;
        hyundai_canfd_button_seen = true;
        hyundai_canfd_ts_button_last = microsecond_timer_get();
      }
    }

    // gas press, different for EV, hybrid, and ICE models
    if ((addr == 0x35) && hyundai_ev_gas_signal) {
      gas_pressed = GET_BYTE(to_push, 5) != 0U;
    } else if ((addr == 0x105) && hyundai_hybrid_gas_signal) {
      gas_pressed = GET_BIT(to_push, 103U) || (GET_BYTE(to_push, 13) != 0U) || GET_BIT(to_push, 112U);
    } else if ((addr == 0x100) && !hyundai_ev_gas_signal && !hyundai_hybrid_gas_signal) {
      gas_pressed = GET_BIT(to_push, 176U);
    } else {
    }

    // brake press
    if (addr == 0x175) {
      brake_pressed = GET_BIT(to_push, 81U);
      if (brake_pressed && (GET_LEN(to_push) == 24U)) {
        hyundai_canfd_stock_adopt_blocked = true;
      }
    }

    // vehicle moving
    if ((addr == 0xa0) && (GET_LEN(to_push) == 24U)) {
      uint32_t fl = (GET_BYTES(to_push, 8, 2)) & 0x3FFFU;
      uint32_t fr = (GET_BYTES(to_push, 10, 2)) & 0x3FFFU;
      uint32_t rl = (GET_BYTES(to_push, 12, 2)) & 0x3FFFU;
      uint32_t rr = (GET_BYTES(to_push, 14, 2)) & 0x3FFFU;
      vehicle_moving = (fl > HYUNDAI_STANDSTILL_THRSLD) || (fr > HYUNDAI_STANDSTILL_THRSLD) ||
                       (rl > HYUNDAI_STANDSTILL_THRSLD) || (rr > HYUNDAI_STANDSTILL_THRSLD);

      // average of all 4 wheel speeds. Conversion: raw * 0.03125 / 3.6 = m/s
      UPDATE_VEHICLE_SPEED((fr + rr + rl + fl) / 4.0 * 0.03125 / 3.6);
      hyundai_canfd_speed_seen = true;
      hyundai_canfd_ts_speed_last = microsecond_timer_get();
    }
  }

  if (bus == scc_bus) {
    // cruise state
    if ((addr == 0x1a0) && !hyundai_longitudinal) {
      // 1=enabled, 2=driver override
      int cruise_status = ((GET_BYTE(to_push, 8) >> 4) & 0x7U);
      bool cruise_engaged = (cruise_status == 1) || (cruise_status == 2);
      hyundai_common_cruise_state_check(cruise_engaged);
    }
    // LONG on the camera-SCC harness: an openpilot restart re-inits this mode while the camera's own SCC may be
    // cruising on the driver's earlier SET (carstate._update_stock_adopt hands it over without a new SET/RES). Only
    // the first camera SCC_CONTROL after init (RX here, never the host's) can grant, and only with MAIN on and
    // ACCMode 1 enabled or 2 gas override, the same test as the host's hand-over. Later camera state changes grant
    // nothing: with openpilot longitudinal the camera's ACCMode is not a driver action (the 2026-12-13 drive shows it
    // going to 1 while the driver had MAIN off). Brake, cancel and stale RX still clear controls_allowed.
    // These configs do not RX-check the camera's SCC_CONTROL, so the frame's length and checksum are checked here: a
    // corrupt frame neither grants nor uses up the decision. A driver CANCEL, MAIN press or brake seen since init means
    // the driver wants cruise off (the host's hand-over ends on the same inputs), so the first frame then grants nothing.
    if ((addr == 0x1a0) && hyundai_longitudinal && hyundai_camera_scc && !hyundai_canfd_stock_cruise_seen &&
        (GET_LEN(to_push) == 32U) && (hyundai_canfd_get_checksum(to_push) == hyundai_common_canfd_compute_checksum(to_push))) {
      const int stock_mode = (GET_BYTE(to_push, 8) >> 4) & 0x7U;
      const bool stock_main = ((GET_BYTE(to_push, 8) >> 2) & 0x1U) != 0U;
      if (stock_main && ((stock_mode == 1) || (stock_mode == 2)) && !hyundai_canfd_stock_adopt_blocked) {
        controls_allowed = true;
      }
      hyundai_canfd_stock_cruise_seen = true;
    }
  }

  const int steer_addr = hyundai_canfd_hda2 ? hyundai_canfd_hda2_get_lkas_addr() : 0x12a;
  bool stock_ecu_detected = (addr == steer_addr) && (bus == 0);
  if (hyundai_camera_scc) {
    stock_ecu_detected = stock_ecu_detected || ((bus == 0) && ((addr == 0x12a) || (hyundai_canfd_angle_steering && (addr == 0xcb))));
  }
  if (hyundai_longitudinal) {
    // on HDA2, ensure ADRV ECU is still knocked out
    // on others, ensure accel msg is blocked from camera
    const int stock_scc_bus = hyundai_canfd_hda2 ? 1 : 0;
    stock_ecu_detected = stock_ecu_detected || ((addr == 0x1a0) && (bus == stock_scc_bus));
  }
  generic_rx_checks(stock_ecu_detected);

}

static bool hyundai_canfd_tx_hook(const CANPacket_t *to_send_const) {
  CANPacket_t* to_send = (CANPacket_t*)to_send_const;

  bool tx = true;
  int addr = GET_ADDR(to_send);
  bool violation = false;

  if (addr == 0x3C1) { return hyundai_stalk_tx(to_send, microsecond_timer_get()); }
  // Without CANFD_BLINKER_KICK these ids take carrot-wip's path: the CANFD_SPAS_BLINKERS lease, which rejects them
  // unless that flag is set. With it (never together with the lease) the CanfdBlinkerKick checks below apply.
  if (!hyundai_canfd_kick && ((addr == 0x7B1) || (addr == 0x165) || (addr == 0x16A))) {
    return hyundai_spas_tx(to_send, microsecond_timer_get());
  }

  if (addr == 0x10B) {
    bool accepted = hyundai_alt2_set_request(to_send, microsecond_timer_get());
    if (accepted) {
      extern bool safety_tx_buffered_for_fwd;
      safety_tx_buffered_for_fwd = true;
    }
    return accepted;
  }

  if (hyundai_canfd_cluster_rx_forwarding && (GET_BUS(to_send) == 0)) {
    HyundaiCanfdCluster *cluster = hyundai_canfd_cluster_find(addr);
    if (cluster != NULL) {
      // Reject before caching: the outer hook's whitelist alone cannot undo
      // a cached packet later used by forwarding.
      bool accepted = !relay_malfunction &&
                      tx_msg_safety_check(to_send, current_safety_config.tx_msgs, current_safety_config.tx_msgs_len) &&
                      hyundai_canfd_cluster_store(cluster, to_send, microsecond_timer_get());
      if (accepted) {
        extern bool safety_tx_buffered_for_fwd;
        safety_tx_buffered_for_fwd = true;
      }
      return accepted;
    }
  }

  // Upstream calls the mode hook only for listed messages. A frame the outer hook rejects anyway must not
  // change the steering or longitudinal state below.
  if (relay_malfunction || !tx_msg_safety_check(to_send, current_safety_config.tx_msgs, current_safety_config.tx_msgs_len)) {
    canfd_record_tx_time(GET_BUS(to_send), addr, false);
    return false;
  }

  // steering
  const int steer_addr = (hyundai_canfd_hda2 && !hyundai_longitudinal) ? hyundai_canfd_hda2_get_lkas_addr() : 0x12a;
  if (addr == steer_addr) {
    int desired_torque = (((GET_BYTE(to_send, 6) & 0xFU) << 7U) | (GET_BYTE(to_send, 5) >> 1U)) - 1024U;
    bool steer_req = GET_BIT(to_send, 52U);

    if (hyundai_canfd_angle_steering) {
      // Angle cars steer on LFA_ALT. Their LFA carries TORQUE_REQUEST -1024 with STEER_REQ 0 and must request
      // neither torque nor angle (LKAS_ANGLE_ACTIVE bits 76-77, LKAS_ANGLE_MAX_TORQUE byte 12).
      if (steer_req || (((GET_BYTE(to_send, 9) >> 4) & 0x3U) == 2U) || (GET_BYTE(to_send, 12) != 0U)) {
        tx = false;
      }
    } else if (steer_torque_cmd_checks(desired_torque, steer_req, HYUNDAI_CANFD_STEERING_LIMITS)) {
      tx = false;
    }
  }

  // angle steering, only on angle cars. On the camera-SCC harness a full LFA_ALT queue (camera RX gap) refuses a new
  // active command instead of dropping the oldest, so the forwarded angles stay one checked step apart. An inactive
  // command needs no step from the last one: it replaces every queued active command (full queue or not), so a
  // handback is never sent after old steering.
  bool cb_flush = false;
  if (addr == 0xcb) {
    const CanfdBufferedFwd* cb_fifo = hyundai_canfd_buffered_fwd ? canfd_bfwd_find(addr, GET_BUS(to_send)) : NULL;
    const bool cb_active = (GET_BYTE(to_send, 3) >> 4) == 2U;
    const bool cb_fifo_full = (cb_fifo != NULL) && (cb_fifo->count >= CANFD_BFWD_MAX_QUEUE);
    hyundai_canfd_angle_baseline_reset = false;
    if (!hyundai_canfd_angle_steering || (cb_fifo_full && cb_active) || hyundai_canfd_lfa_alt_violation(to_send)) {
      tx = false;
      // A refused command that moved the baseline to the measured angle also drops the queued active commands: the next
      // accepted command is checked against the measured angle, so it must not be sent after older queued angles. A
      // queued inactive command (handback) stays and is still sent.
      if ((cb_fifo != NULL) && hyundai_canfd_angle_baseline_reset && canfd_bfwd_has_active_angle(cb_fifo)) {
        canfd_bfwd_drop_trailing_active_angle(canfd_bfwd_find(addr, GET_BUS(to_send)));
      }
    } else {
      cb_flush = (cb_fifo != NULL) && !cb_active && (cb_fifo_full || canfd_bfwd_has_active_angle(cb_fifo));
    }
  }

  // cruise buttons check
  if (addr == 0x1cf) {
    if (!hyundai_canfd_button_allowed(GET_BYTE(to_send, 2) & 0x7U)) {
      tx = false;
    }
  }
  if (addr == 0x1aa) {
    if (!hyundai_canfd_button_allowed((GET_BYTE(to_send, 4) >> 4) & 0x7U)) {
      tx = false;
    }
  }

  // UDS: only tester present ("\x02\x3E\x80\x00\x00\x00\x00\x00") allowed on diagnostics address
  if ((addr == 0x730) && hyundai_canfd_hda2) {
    if ((GET_BYTES(to_send, 0, 4) != 0x00803E02U) || (GET_BYTES(to_send, 4, 4) != 0x0U)) {
      tx = false;
    }
  }

  // CanfdBlinkerKick UDS on the parking ECU: extended session, disable rx/tx, default session, tester present only.
  // The buses (ECAN 0 and ACAN 1 on the camera-SCC harness) are limited by the allowlist added in hyundai_canfd_init.
  if (hyundai_canfd_kick && (addr == 0x7B1)) {
    uint32_t uds = GET_BYTES(to_send, 0, 4);
    bool uds_ok = (uds == 0x00031002U) || (uds == 0x01832803U) || (uds == 0x00011002U) || (uds == 0x00803E02U);
    if (!uds_ok || (GET_BYTES(to_send, 4, 4) != 0x0U)) {
      tx = false;
    }
  }

  // CanfdBlinkerKick SPAS1/SPAS2: zero apart from checksum/counter and BLINKER_CONTROL (byte 16 bits 5..7: 0 off,
  // 3 left, 4 right), the zero-filled frame that lit the lamp on the Ioniq 5 PE. Nothing else may be non-zero.
  if (hyundai_canfd_kick && ((addr == 0x165) || (addr == 0x16A))) {
    for (uint8_t i = 3U; i < GET_LEN(to_send); i++) {
      uint8_t b = GET_BYTE(to_send, i);
      uint8_t blink = b >> 5;
      bool blinker = (addr == 0x16A) && (i == 16U) && ((b & 0x1FU) == 0U) && ((blink == 0U) || (blink == 3U) || (blink == 4U));
      if ((b != 0U) && !blinker) {
        tx = false;
      }
    }
  }

  // ACCEL: safety check
  if (addr == 0x1a0) {
    int desired_accel_raw = (((GET_BYTE(to_send, 17) & 0x7U) << 8) | GET_BYTE(to_send, 16)) - 1023U;
    int desired_accel_val = ((GET_BYTE(to_send, 18) << 4) | (GET_BYTE(to_send, 17) >> 4)) - 1023U;


    if (hyundai_longitudinal) {
      // controls_allowed comes only from RX (SET/RES release, cancel, brake, gas); a sent SCC status never grants it
      violation |= hyundai_canfd_accel_violation(desired_accel_raw);
      violation |= hyundai_canfd_accel_violation(desired_accel_val);
    }
    else {
      // only used to cancel on here
      const int acc_mode = (GET_BYTE(to_send, 8) >> 4) & 0x7U;
      if ((acc_mode != 4) || (desired_accel_raw != 0) || (desired_accel_val != 0)) {
        violation = true;
      }
    }
  }

  if (violation) {
    tx = false;
  }
  // The outer hook still calls us for a rejected DLC/relay state. Such a packet
  // must not enter a FIFO and be emitted later through stock forwarding.
  const bool accepted = tx && !relay_malfunction &&
                        tx_msg_safety_check(to_send, current_safety_config.tx_msgs, current_safety_config.tx_msgs_len);
  if (accepted && hyundai_canfd_buffered_fwd) {
    CanfdBufferedFwd* bfwd = canfd_bfwd_find(addr, GET_BUS(to_send));
    if (bfwd != NULL) {
      if (cb_flush) {
        canfd_bfwd_flush(bfwd);
      }
      canfd_bfwd_push(bfwd, to_send);
      if (cb_flush) {
        bfwd->started = true;
      }
      extern bool safety_tx_buffered_for_fwd;
      safety_tx_buffered_for_fwd = true;
      //tx = false;
      return true;
    }
  }

  // Only an accepted replacement may suppress stock forwarding. The outer
  // hook's allowlist/relay rejection happens after this hook returns.
  canfd_record_tx_time(GET_BUS(to_send), addr, accepted);

  // Held only once accepted: the rx_tx hook sends a held frame without passing the tx hook or the allowlist again.
  if (accepted && hyundai_canfd_kick && ((addr == 0x165) || (addr == 0x16A)) && (GET_BUS(to_send) == 0)) {
    HyundaiSpasPiggyback *pb = &hyundai_spas_pb[(addr == 0x165) ? 0 : 1];
    uint32_t now = microsecond_timer_get();
    if (get_ts_elapsed(now, pb->stock_us) < HYUNDAI_SPAS_PB_STOCK_US) {
      canfd_copy_packet(&pb->pkt, to_send);
      pb->pending = true;
      pb->push_us = now;
      extern bool safety_tx_buffered_for_fwd;
      safety_tx_buffered_for_fwd = true;
    }
  }

  return tx;
}

static bool hyundai_canfd_rx_tx_hook(const CANPacket_t *to_push, CANPacket_t *to_send) {
  int addr = GET_ADDR(to_push);
  bool send = false;
  if (hyundai_canfd_kick && (GET_BUS(to_push) == 0) && ((addr == 0x165) || (addr == 0x16A))) {
    if ((GET_LEN(to_push) != ((addr == 0x165) ? 24 : 32)) ||
        (hyundai_canfd_get_checksum(to_push) != hyundai_common_canfd_compute_checksum(to_push))) {
      return false;
    }
    HyundaiSpasPiggyback *pb = &hyundai_spas_pb[(addr == 0x165) ? 0 : 1];
    uint32_t now = microsecond_timer_get();
    pb->stock_us = now;
    if (pb->pending) {
      pb->pending = false;
      if (get_ts_elapsed(now, pb->push_us) < HYUNDAI_SPAS_PB_HOLD_US) {
        canfd_copy_packet(to_send, &pb->pkt);
        // SPAS2 carries BLINKER_CONTROL: continue the stock counter (stock + 1, CRC redone) so the receiver takes our
        // frame as the next one and the following stock frame as a repeat. With the host's own counter the two
        // sequences lined up only every 5.12 s (2026-11-12 test: one 0.4 s flash every ~5.1 s). SPAS1 is left as is.
        if (addr == 0x16A) {
          canfd_apply_counter_and_update_checksum(to_send, (uint8_t)(GET_BYTE(to_push, 2) + 1U));
        }
        send = true;
      }
    }
  }
  return send;
}

static int hyundai_canfd_fwd_hook(CANPacket_t* to_send) {
  const int bus_num = GET_BUS(to_send);
  const int addr = GET_ADDR(to_send);

  int bus_fwd = -1;
  uint32_t now = microsecond_timer_get();
  if (addr == 0x10B) {
    hyundai_alt2_overlay(to_send, now);
  }
  if (bus_num == 0) {
    bus_fwd = 2;
  }
  else if (bus_num == 2) {
    bus_fwd = 0;
  }
  else {
    return -1;
  }

  if (hyundai_canfd_cluster_rx_forwarding && (bus_num == 2)) {
    HyundaiCanfdCluster *cluster = hyundai_canfd_cluster_find(addr);
    if (cluster != NULL) {
      hyundai_canfd_cluster_forward(cluster, to_send, now);
      // One output per stock RX, including startup/stale fallback. Skip the
      // old direct-TX blocking timer, which could otherwise drop stock frames.
      return 0;
    }
  }

  if (hyundai_canfd_buffered_fwd) {
    CanfdBufferedFwd* bfwd = canfd_bfwd_find(addr, bus_fwd);
    if (bfwd != NULL) {
      CANPacket_t buffered_pkt;
      bool use_buffered = canfd_bfwd_pop(bfwd, &buffered_pkt);

      // queue가 비었으면 마지막 정상값을 1~2회 재사용
      if (!use_buffered) {
        use_buffered = canfd_bfwd_reuse_last(bfwd, &buffered_pkt);
        if (use_buffered) {
          uint32_t now_us = microsecond_timer_get();
          uint32_t push_age_us = now_us - bfwd->last_push_us;
          bfwd->reuse_diag_count++;
          bfwd->reuse_diag_exhausted += bfwd->reuse_left == 0U;
          if (push_age_us > bfwd->reuse_diag_max_age_us) {
            bfwd->reuse_diag_max_age_us = push_age_us;
          }
          if (bfwd->last_push_dt_us > bfwd->reuse_diag_max_dt_us) {
            bfwd->reuse_diag_max_dt_us = bfwd->last_push_dt_us;
          }

          // Panda serial output shares the SPI transport with CAN. Aggregate
          // reuse diagnostics so observing a queue underrun cannot amplify it.
          if ((bfwd->reuse_diag_last_us == 0U) ||
              ((now_us - bfwd->reuse_diag_last_us) >= CANFD_BFWD_DIAG_INTERVAL_US)) {
            print("reuse_diag:"); putui((uint32_t)addr);
            print(", count:"); putui(bfwd->reuse_diag_count);
            print(", exhausted:"); putui(bfwd->reuse_diag_exhausted);
            print(", q:"); putui((uint32_t)bfwd->count);
            print(", max_age_us:"); putui(bfwd->reuse_diag_max_age_us);
            print(", max_dt_us:"); putui(bfwd->reuse_diag_max_dt_us);
            print(", overflow:"); putui(bfwd->overflow_count);
            print(", trim:"); putui(bfwd->trim_count);
            print("\n");
            bfwd->reuse_diag_last_us = now_us;
            bfwd->reuse_diag_count = 0U;
            bfwd->reuse_diag_exhausted = 0U;
            bfwd->reuse_diag_max_age_us = 0U;
            bfwd->reuse_diag_max_dt_us = 0U;
          }
        }
      }

      if (use_buffered) {
        uint8_t counter = hyundai_canfd_get_counter(to_send);

        canfd_copy_packet(to_send, &buffered_pkt);
        canfd_apply_counter_and_update_checksum(to_send, counter);

        return bus_fwd;
      }
    }
  }

  if (bus_num == 0) {
    if (canfd_should_block_fwd(2, addr, now)) {
      return -1;
    }
    if (addr == 0x4B9) {
      return -1;
    }
    return 2;
  }
  if (canfd_should_block_fwd(0, addr, now)) {
    return -1;
  }
  return 0;
}

static safety_config hyundai_canfd_init(uint16_t param) {
  hyundai_alt2_reset();
  hyundai_canfd_cluster_reset();
  hyundai_canfd_angle_rt_msgs = 0U;
  hyundai_canfd_ts_angle_check_last = 0U;
  hyundai_canfd_angle_baseline_reset = false;
  hyundai_canfd_rx_cruise_button = 0;
  hyundai_canfd_speed_seen = false;
  hyundai_canfd_mdps_seen = false;
  hyundai_canfd_ts_speed_last = 0U;
  hyundai_canfd_ts_mdps_last = 0U;
  hyundai_canfd_button_seen = false;
  hyundai_canfd_ts_button_last = 0U;
  hyundai_canfd_stock_cruise_seen = false;
  hyundai_canfd_stock_adopt_blocked = false;

  for (int i = 0; canfd_tx_states[i].addr > 0; i++) {
    canfd_tx_states[i].timeout_us = (uint32_t)(1000000.0 / canfd_tx_states[i].hz) + 20000U;
    canfd_tx_states[i].last_tx_us = 0U;
    canfd_tx_states[i].last_tx_tick = 0U;
    canfd_tx_states[i].tx_active = false;
  }

  for (int i = 0; canfd_bfwd[i].addr > 0; i++) {
    canfd_bfwd_reset(&canfd_bfwd[i]);
  }
  for (int i = 0; i < 2; i++) {
    hyundai_spas_pb[i] = (HyundaiSpasPiggyback){0};
  }

  hyundai_common_init(param);
  hyundai_spas_init(GET_FLAG(param, 4096), (hyundai_canfd_hda2 && !hyundai_camera_scc) ? 1 : 0);
  // Kick buses are the camera-SCC harness's; the CANFD_SPAS_BLINKERS lease owns the same ids when it is on
  hyundai_canfd_kick = GET_FLAG(param, HYUNDAI_PARAM_CANFD_BLINKER_KICK) && hyundai_camera_scc && !hyundai_spas_enabled;

  gen_crc_lookup_table_16(0x1021, hyundai_canfd_crc_lut);
  hyundai_canfd_alt_buttons = GET_FLAG(param, HYUNDAI_PARAM_CANFD_ALT_BUTTONS);
  hyundai_canfd_hda2_alt_steering = GET_FLAG(param, HYUNDAI_PARAM_CANFD_HDA2_ALT_STEERING);
  hyundai_canfd_angle_steering = GET_FLAG(param, HYUNDAI_PARAM_CANFD_ANGLE_STEERING);
  hyundai_canfd_buffered_fwd = hyundai_camera_scc;
  // Optional legacy host-TX path for cluster displays only; control FIFOs stay RX-paced.
  hyundai_canfd_cluster_rx_forwarding = hyundai_camera_scc && !GET_FLAG(param, HYUNDAI_PARAM_CANFD_CLUSTER_DIRECT_TX);

  // no long for radar-SCC HDA1 yet
  //if (!hyundai_canfd_hda2 && !hyundai_camera_scc) {
  //    hyundai_longitudinal = false;
  //}
  safety_config ret;
  if (hyundai_longitudinal) {
    if (hyundai_canfd_hda2) {
        print("hyundai safety canfd_hda2 long-");
        if(hyundai_camera_scc) print("camera_scc \n");
        else print("no camera_scc \n");
        if (hyundai_canfd_alt_buttons) {          // carrot : for CANIVAL 4TH HDA2
            print("hyundai safety canfd_hda2 long_alt_buttons\n");
            if (hyundai_camera_scc) ret = BUILD_SAFETY_CFG(hyundai_canfd_hda2_long_alt_buttons_rx_checks_scc2, HYUNDAI_CANFD_HDA2_LONG_TX_MSGS);                
            else ret = BUILD_SAFETY_CFG(hyundai_canfd_hda2_long_alt_buttons_rx_checks, HYUNDAI_CANFD_HDA2_LONG_TX_MSGS);
        }
        else {
            if (hyundai_camera_scc) ret = BUILD_SAFETY_CFG(hyundai_canfd_hda2_long_rx_checks_scc2, HYUNDAI_CANFD_HDA2_LONG_TX_MSGS);
            else ret = BUILD_SAFETY_CFG(hyundai_canfd_hda2_long_rx_checks, HYUNDAI_CANFD_HDA2_LONG_TX_MSGS);
        }
    } else {
      if(hyundai_canfd_alt_buttons) print("hyundai safety canfd_hda1 long alt_buttons\n");
      else print("hyundai safety canfd_hda1 long general_buttons\n");

      ret = hyundai_canfd_alt_buttons ? BUILD_SAFETY_CFG(hyundai_canfd_long_alt_buttons_rx_checks, HYUNDAI_CANFD_HDA1_TX_MSGS) : \
                                        BUILD_SAFETY_CFG(hyundai_canfd_long_rx_checks, HYUNDAI_CANFD_HDA1_TX_MSGS);
    }
  } else {
    print("hyundai safety canfd_hda2 stock");
    if (hyundai_camera_scc) print("camera_scc \n");
    else print("no camera_scc \n");
    if (hyundai_canfd_hda2 && hyundai_camera_scc) {
      if (hyundai_canfd_alt_buttons) { // carrot : for CANIVAL 4TH HDA2
        ret = hyundai_canfd_hda2_alt_steering ? BUILD_SAFETY_CFG(hyundai_canfd_hda2_alt_buttons_rx_checks_scc2, HYUNDAI_CANFD_HDA2_LONG_TX_MSGS) : \
          BUILD_SAFETY_CFG(hyundai_canfd_hda2_alt_buttons_rx_checks_scc2, HYUNDAI_CANFD_HDA2_LONG_TX_MSGS);
      }
      else {
        ret = hyundai_canfd_hda2_alt_steering ? BUILD_SAFETY_CFG(hyundai_canfd_hda2_rx_checks_scc2, HYUNDAI_CANFD_HDA2_LONG_TX_MSGS) : \
          BUILD_SAFETY_CFG(hyundai_canfd_hda2_rx_checks_scc2, HYUNDAI_CANFD_HDA2_LONG_TX_MSGS);
      }
    }else if (hyundai_canfd_hda2) {
        if (hyundai_canfd_alt_buttons) { // carrot : for CANIVAL 4TH HDA2
            ret = hyundai_canfd_hda2_alt_steering ? BUILD_SAFETY_CFG(hyundai_canfd_hda2_alt_buttons_rx_checks, HYUNDAI_CANFD_HDA2_LONG_TX_MSGS) : \
                BUILD_SAFETY_CFG(hyundai_canfd_hda2_alt_buttons_rx_checks, HYUNDAI_CANFD_HDA2_LONG_TX_MSGS);
        }
        else {
            ret = hyundai_canfd_hda2_alt_steering ? BUILD_SAFETY_CFG(hyundai_canfd_hda2_rx_checks, HYUNDAI_CANFD_HDA2_LONG_TX_MSGS) : \
                BUILD_SAFETY_CFG(hyundai_canfd_hda2_rx_checks, HYUNDAI_CANFD_HDA2_LONG_TX_MSGS);
        }
    } else if (!hyundai_camera_scc) {
      static RxCheck hyundai_canfd_radar_scc_alt_buttons_rx_checks[] = {
        HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
        HYUNDAI_CANFD_ALT_BUTTONS_ADDR_CHECK(0)
        HYUNDAI_CANFD_SCC_ADDR_CHECK(0)
      };

      // Radar sends SCC messages on these cars instead of camera
      static RxCheck hyundai_canfd_radar_scc_rx_checks[] = {
        HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
        HYUNDAI_CANFD_BUTTONS_ADDR_CHECK(0)
        HYUNDAI_CANFD_SCC_ADDR_CHECK(0)
      };

      ret = hyundai_canfd_alt_buttons ? BUILD_SAFETY_CFG(hyundai_canfd_radar_scc_alt_buttons_rx_checks, HYUNDAI_CANFD_HDA1_TX_MSGS) : \
                                        BUILD_SAFETY_CFG(hyundai_canfd_radar_scc_rx_checks, HYUNDAI_CANFD_HDA1_TX_MSGS);
    } else {
      // *** Non-HDA2 checks ***
      static RxCheck hyundai_canfd_alt_buttons_rx_checks[] = {
        HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
        HYUNDAI_CANFD_ALT_BUTTONS_ADDR_CHECK(0)
        HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
      };

      // Camera sends SCC messages on HDA1.
      // Both button messages exist on some platforms, so we ensure we track the correct one using flag
      static RxCheck hyundai_canfd_rx_checks[] = {
        HYUNDAI_CANFD_COMMON_RX_CHECKS(0)
        HYUNDAI_CANFD_BUTTONS_ADDR_CHECK(0)
        HYUNDAI_CANFD_SCC_ADDR_CHECK(2)
      };

      ret = hyundai_canfd_alt_buttons ? BUILD_SAFETY_CFG(hyundai_canfd_alt_buttons_rx_checks, HYUNDAI_CANFD_HDA1_TX_MSGS) : \
                                        BUILD_SAFETY_CFG(hyundai_canfd_rx_checks, HYUNDAI_CANFD_HDA1_TX_MSGS);
    }
  }

  if (hyundai_spas_enabled && (ret.tx_msgs_len + 4 <= 128)) {
    int count = ret.tx_msgs_len;
    for (int i = 0; i < count; i++) {
      hyundai_spas_tx_list[i] = ret.tx_msgs[i];
    }
    hyundai_spas_tx_list[count++] = (CanMsg){0x3C1, hyundai_spas_bus, 8};
    hyundai_spas_tx_list[count++] = (CanMsg){0x7B1, hyundai_spas_bus, 8};
    hyundai_spas_tx_list[count++] = (CanMsg){0x165, hyundai_spas_bus, 24};
    hyundai_spas_tx_list[count++] = (CanMsg){0x16A, hyundai_spas_bus, 32};
    ret.tx_msgs = hyundai_spas_tx_list;
    ret.tx_msgs_len = count;
  }
  // CanfdBlinkerKick (exclusive with the lease above): APRK UDS on ECAN bus 0 and ACAN bus 1, SPAS1/SPAS2 on ECAN bus 0
  if (hyundai_canfd_kick && (ret.tx_msgs_len + 4 <= 128)) {
    int count = ret.tx_msgs_len;
    for (int i = 0; i < count; i++) {
      hyundai_spas_tx_list[i] = ret.tx_msgs[i];
    }
    hyundai_spas_tx_list[count++] = (CanMsg){0x7B1, 0, 8};
    hyundai_spas_tx_list[count++] = (CanMsg){0x7B1, 1, 8};
    hyundai_spas_tx_list[count++] = (CanMsg){0x165, 0, 24};
    hyundai_spas_tx_list[count++] = (CanMsg){0x16A, 0, 32};
    ret.tx_msgs = hyundai_spas_tx_list;
    ret.tx_msgs_len = count;
  }
  return ret;
}

const safety_hooks hyundai_canfd_hooks = {
  .init = hyundai_canfd_init,
  .rx = hyundai_canfd_rx_hook,
  .tx = hyundai_canfd_tx_hook,
  .fwd = hyundai_canfd_fwd_hook,
  .rx_tx = hyundai_canfd_rx_tx_hook,
  .get_counter = hyundai_canfd_get_counter,
  .get_checksum = hyundai_canfd_get_checksum,
  .compute_checksum = hyundai_common_canfd_compute_checksum,
};
