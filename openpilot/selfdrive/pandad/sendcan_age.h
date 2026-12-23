#pragma once

#include <cstdint>

// How old a sendcan message may be and still go to the panda (P0 2026-12-18, route 0000000f--a5e20c612b seg 30).
// There the panda refused CAN TX for ~1 s and pandad then sent the backlog: 0x1A0 frames 0.5 s old (ACCMode 1,
// aReq -0.85) reached the ESC. A message older than this is dropped, and a write the panda keeps refusing is given up
// once its message is this old (spi.cc), so nothing older reaches the car.
// 40 ms: card sends sendcan at 100 Hz, so a newer message carrying every control frame (0xCB/0x12A every message,
// 0x1A0 every second one) exists 10 ms later; 40 ms is two 0x1A0 periods. It is also the panda's MDPS copy window (the
// last 4 real 0xEA frames at 100 Hz): an older copy is refused by the safety hook anyway. In the clean segments of that
// drive (27, 29, 31: ~22k frames each) sendcan to TX echo took at most 18.3 ms (p99.9 14 ms), and that includes up to
// 10 ms of pandad's RX batching; so nothing is dropped in normal operation.
namespace sendcan_age {

constexpr uint64_t MAX_AGE_NS = 40ULL * 1000ULL * 1000ULL;

inline uint64_t age_ns(uint64_t now_ns, uint64_t log_mono_ns) {
  return (now_ns > log_mono_ns) ? (now_ns - log_mono_ns) : 0ULL;
}

inline bool stale(uint64_t now_ns, uint64_t log_mono_ns) {
  return age_ns(now_ns, log_mono_ns) > MAX_AGE_NS;
}

// millis_since_boot() past which a write of this message is not sent any more, refused or not (same clock as nanos_since_boot())
inline double nack_deadline_ms(uint64_t log_mono_ns) {
  return static_cast<double>(log_mono_ns + MAX_AGE_NS) * 1e-6;
}

// Each bus's frames go to the panda as their own write (Panda::can_send), and the panda takes a write only if all of
// its frames fit, so a bus with a full TX queue refuses only its own frames. A refused bus write is given up after
// this long, so a bus that doesn't drain (camera not ACKing: the queue fills with the host's own copies) holds up the
// next buses and the next message by at most this. Forwarded frames never fill a queue (the panda keeps 186 slots for
// the host), so a refusal means the host's own frames are stuck there. A bus that drains at all frees a slot in
// well under 1 ms (one CAN-FD frame), and a write needs only one control cycle's frames, so 5 ms only gives up on
// a stuck bus. With one stuck bus a 10 ms control cycle still leaves half the cycle free.
// It counts from the panda's first refusal (NACK) of the write, never from its start: waiting for the SPI lock or for a
// panda that isn't ready yet says nothing about the bus. Counted from the start it threw away 72-610 control writes a
// drive with not one refusal (2026-12-19..22), and one lost 0xCB in a turn locked the steering out for up to 4 s. Those
// waits are bounded by the message's age alone (nack_deadline_ms), except on the camera's bus (camera_deadline_ms).
constexpr double BUS_NACK_BUDGET_MS = 5.0;

// The camera's bus gets a copy of the MDPS frame carrying the camera's own last request, which must not get older while the
// car's frames or the messages before it wait, and the next message brings a newer one. So nothing goes there past this age:
// the two bus budgets a message without a queue could take when the budget counted from the start of a write.
constexpr uint64_t CAMERA_MAX_AGE_NS = 10ULL * 1000ULL * 1000ULL;

inline double camera_deadline_ms(uint64_t log_mono_ns) {
  return static_cast<double>(log_mono_ns + CAMERA_MAX_AGE_NS) * 1e-6;
}

}  // namespace sendcan_age
