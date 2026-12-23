#include "selfdrive/pandad/can_tx.h"

#include <algorithm>
#include <atomic>
#include <cstdio>

#include "openpilot/cereal/messaging/messaging.h"
#include "selfdrive/pandad/sendcan_age.h"

namespace can_tx {

// since the last stats_line()
static std::atomic<uint32_t> stale_msgs{0};
static std::atomic<uint32_t> stale_frames{0};
static std::atomic<uint32_t> oldest_ms{0};
static std::atomic<uint32_t> expired_msgs{0};

void on_sendcan(Panda *panda, const char *data, size_t size, uint64_t now_ns) {
  static thread_local AlignedBuffer aligned_buf;
  capnp::FlatArrayMessageReader cmsg(aligned_buf.align(data, size));
  cereal::Event::Reader event = cmsg.getRoot<cereal::Event>();

  // a backlog (the panda refused CAN TX for a while) is never flushed late onto the car
  const uint64_t log_mono = event.getLogMonoTime();
  if (sendcan_age::stale(now_ns, log_mono)) {
    const uint32_t age_ms = static_cast<uint32_t>(sendcan_age::age_ns(now_ns, log_mono) / 1000000ULL);
    stale_msgs += 1;
    stale_frames += event.getSendcan().size();
    if (age_ms > oldest_ms.load()) {
      oldest_ms = age_ms;
    }
  } else if (!panda->can_send(event.getSendcan(), sendcan_age::nack_deadline_ms(log_mono), sendcan_age::camera_deadline_ms(log_mono))) {
    expired_msgs += 1;
  }
}

std::optional<Line> stats_line(Panda *panda) {
  static can_tx_stats_t last = {};
  static bool have_last = false;
  static uint32_t quiet_s = 0;
  static uint64_t nacks_total = 0, expired_total = 0, stale_total = 0;

  // the host's side is taken first and always reported, so a bad reply from the panda never loses it
  const auto nack = panda->take_can_tx_nack_stats();
  const uint32_t stale = stale_msgs.exchange(0);
  const uint32_t frames = stale_frames.exchange(0);
  const uint32_t oldest = oldest_ms.exchange(0);
  const uint32_t expired = expired_msgs.exchange(0);
  nacks_total += nack.nacks;
  expired_total += expired;
  stale_total += stale;
  bool anomaly = (nack.nacks > 0) || (expired > 0) || (stale > 0);

  char panda_part[256];
  const auto stats = panda->get_can_tx_stats();
  if (stats) {
    const can_tx_stats_t &s = *stats;
    if (!have_last) {
      last = s;
      have_last = true;
    }
    uint32_t fwd[PANDA_CAN_CNT], host[PANDA_CAN_CNT], held[PANDA_CAN_CNT], late[PANDA_CAN_CNT];
    uint16_t max_depth = 0;
    for (uint32_t i = 0; i < PANDA_CAN_CNT; i++) {
      fwd[i] = s.fwd_drop[i] - last.fwd_drop[i];
      host[i] = s.host_drop[i] - last.host_drop[i];
      held[i] = s.wait_nack[i] - last.wait_nack[i];
      late[i] = s.age_drop[i] - last.age_drop[i];
      max_depth = std::max(max_depth, s.max_depth[i]);
      anomaly = anomaly || (fwd[i] > 0) || (host[i] > 0) || (held[i] > 0) || (late[i] > 0);
    }
    const uint32_t panda_nacks = s.spi_nack - last.spi_nack;
    anomaly = anomaly || (panda_nacks > 0) || (max_depth >= 64);
    last = s;
    snprintf(panda_part, sizeof(panda_part),
             "depth [%u,%u,%u] maxDepth [%u,%u,%u] fwdDrop [%u,%u,%u] hostDrop [%u,%u,%u] waitNack [%u,%u,%u] ageDrop [%u,%u,%u] "
             "pandaNack %u",
             s.depth[0], s.depth[1], s.depth[2], s.max_depth[0], s.max_depth[1], s.max_depth[2],
             fwd[0], fwd[1], fwd[2], host[0], host[1], host[2], held[0], held[1], held[2], late[0], late[1], late[2], panda_nacks);
  } else {
    anomaly = true;
    snprintf(panda_part, sizeof(panda_part), "panda n/a");
  }

  quiet_s = anomaly ? 0 : quiet_s + 1;
  if (!anomaly && (quiet_s % 10 != 0)) {
    return std::nullopt;
  }
  char line[640];
  snprintf(line, sizeof(line),
           "can tx: %s | nack %u longestNack %u ms expired %u stale %u msgs %u frames oldest %u ms | "
           "totals nack %llu expired %llu stale %llu",
           panda_part, nack.nacks, nack.longest_ms, expired, stale, frames, oldest,
           (unsigned long long)nacks_total, (unsigned long long)expired_total, (unsigned long long)stale_total);
  return Line{anomaly, line};
}

}  // namespace can_tx
