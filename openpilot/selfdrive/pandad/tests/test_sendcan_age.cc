#include <cmath>
#include <cstdint>

#include "common/tests/native_test.h"
#include "selfdrive/pandad/sendcan_age.h"

// sendcan older than sendcan_age::MAX_AGE_NS is not sent, and a refused write is given up at the same age
int main() {
  return run_native_test([] {
    const uint64_t ms = 1000000ULL;
    const uint64_t t0 = 5000ULL * 1000ULL * ms;  // 5000 s since boot

    CHECK(sendcan_age::MAX_AGE_NS == 40 * ms);

    // fresh, and right at the bound: sent
    CHECK(!sendcan_age::stale(t0, t0));
    CHECK(!sendcan_age::stale(t0 + 18 * ms, t0));  // the slowest echo in the clean segments of the 12-18 drive
    CHECK(!sendcan_age::stale(t0 + 40 * ms, t0));
    // past it: dropped
    CHECK(sendcan_age::stale(t0 + 40 * ms + 1, t0));
    CHECK(sendcan_age::stale(t0 + 500 * ms, t0));   // the 0.5 s old ACC frames seg 30 flushed onto the car
    CHECK(sendcan_age::stale(t0 + 999 * ms, t0));   // the old bound let these through

    // a message stamped after now (clocks read on different cores) is not old
    CHECK(sendcan_age::age_ns(t0, t0 + 3 * ms) == 0);
    CHECK(!sendcan_age::stale(t0, t0 + 3 * ms));
    CHECK(sendcan_age::age_ns(t0 + 7 * ms, t0) == 7 * ms);

    // the NACK deadline is the same instant, on millis_since_boot()'s scale
    CHECK(sendcan_age::nack_deadline_ms(t0) == 5000.0 * 1000.0 + 40.0);
    CHECK(sendcan_age::nack_deadline_ms(0) == 40.0);

    // the camera's copy goes no older than two budgets
    CHECK(sendcan_age::camera_deadline_ms(t0) == 5000.0 * 1000.0 + 2 * sendcan_age::BUS_NACK_BUDGET_MS);

    // a write the panda refuses is given up this long after its first refusal (tests/test_pandad_can_tx.cc)
    CHECK(sendcan_age::BUS_NACK_BUDGET_MS == 5.0);
  });
}
