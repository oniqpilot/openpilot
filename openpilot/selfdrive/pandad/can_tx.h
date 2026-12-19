#pragma once

#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>

#include "selfdrive/pandad/panda.h"

// pandad's CAN TX path (P0 2026-12-18): what the send thread does with each sendcan message, and the "can tx:" log
namespace can_tx {

// One sendcan message as the subscriber received it (a serialized Event). Older than sendcan_age::MAX_AGE_NS: not
// sent, counted as stale. Else sent one write per bus (Panda::can_send); a write the panda still refuses at the
// message's deadline is given up and counted as expired. Runs on the send thread.
void on_sendcan(Panda *panda, const char *data, size_t size, uint64_t now_ns);

// The "can tx:" log line for the interval since the last call: the panda's TX queues (control request 0xc7) and the
// host's refusals and drops. warning: anything was refused or dropped, a queue got deep, or the panda's stats were
// unreadable. nullopt for a quiet interval, except every 10th. The host part is always reported, the panda's part
// only when its reply is whole ("panda n/a" otherwise; its drops then show in the next interval).
struct Line {
  bool warning;
  std::string text;
};
std::optional<Line> stats_line(Panda *panda);

}  // namespace can_tx
