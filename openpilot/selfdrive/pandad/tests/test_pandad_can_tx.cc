#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstring>
#include <memory>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include <linux/spi/spidev.h>

#include "common/tests/native_test.h"
#include "common/timing.h"
#include "openpilot/cereal/messaging/messaging.h"
#include "panda/board/comms_definitions.h"
#include "selfdrive/pandad/can_tx.h"
#include "selfdrive/pandad/panda.h"
#include "selfdrive/pandad/sendcan_age.h"

// pandad's CAN TX path end to end, from the bytes the sendcan subscriber receives (can_tx::on_sendcan) through
// Panda::can_send, the real SPI retry loop (spi.cc spi_transfer_retry) and the real SPI lock (spi_transfer), down to a
// test transport standing in for spi_exchange: it records every transfer that reaches the bus and answers like the
// panda (NACK for a write with a frame for a refused bus, the 0xc7 reply for the stats request). The "can tx:" line comes from can_tx::stats_line, which
// pandad's log_can_tx_stats logs as is.

struct Transfer {
  uint8_t endpoint;
  std::set<uint8_t> buses;  // endpoint 3: the buses of the frames in it
  uint8_t request;          // endpoint 0: the control request
  double at_ms;
};

class TestTransport : public PandaSpiHandle {
public:
  std::set<uint8_t> refused;         // the panda NACKs a CAN write with a frame for one of these buses
  std::vector<uint8_t> stats_reply;  // what 0xc7 answers
  std::vector<Transfer> transfers;
  size_t max_transfers = 20000;      // a loop that never gives up is cut here, so the checks report it
  bool hold_control = false;         // a control request holds the bus (and the SPI lock) until release_control
  std::atomic<bool> control_entered{false};
  std::atomic<bool> release_control{false};

protected:
  int spi_exchange(uint8_t endpoint, uint32_t, uint8_t *tx_data, uint16_t tx_len, uint8_t *rx_data, uint16_t max_rx_len, double,
                   double) override {
    Transfer t = {endpoint, {}, 0, millis_since_boot()};
    if (endpoint == 3) {
      for (uint16_t pos = 0; pos < tx_len;) {
        can_header header;
        memcpy(&header, &tx_data[pos], sizeof(header));
        t.buses.insert(header.bus);
        pos += sizeof(header) + dlc_to_len[header.data_len_code];
      }
    } else if ((endpoint == 0) && (tx_len >= sizeof(ControlPacket_t))) {
      t.request = reinterpret_cast<ControlPacket_t *>(tx_data)->request;
    }
    transfers.push_back(t);
    if ((endpoint == 0) && hold_control) {
      control_entered = true;
      const double give_up = millis_since_boot() + 2000;  // bounded: a broken test fails instead of hanging
      while (!release_control && (millis_since_boot() < give_up)) {
        std::this_thread::sleep_for(std::chrono::microseconds(100));
      }
    }
    if (transfers.size() > max_transfers) {
      return 0;
    }
    if (endpoint == 3) {
      for (uint8_t bus : t.buses) {
        if (refused.count(bus)) {
          return SpiError::NACK;
        }
      }
      return tx_len;
    }
    if ((endpoint == 0) && (t.request == 0xc7)) {
      const size_t n = std::min<size_t>(stats_reply.size(), max_rx_len);
      memcpy(rx_data, stats_reply.data(), n);
      return n;
    }
    return 0;
  }
};

struct TestPanda : public Panda {
  TestTransport *spi;
  TestPanda() : Panda() {
    auto t = std::make_unique<TestTransport>();
    spi = t.get();
    handle = std::move(t);
  }
  std::vector<Transfer> can_writes() const {
    std::vector<Transfer> out;
    std::copy_if(spi->transfers.begin(), spi->transfers.end(), std::back_inserter(out), [](const Transfer &t) { return t.endpoint == 3; });
    return out;
  }
};

// a sendcan message as the subscriber receives it: the Ioniq 9 control set, 0x1A0 / 0xCB / 0x12A on bus 0 and the
// MDPS copy 0xEA on bus 2
static kj::Array<capnp::byte> sendcan_bytes(uint64_t log_mono_ns) {
  MessageBuilder msg;
  auto event = msg.initEvent();
  event.setLogMonoTime(log_mono_ns);
  const uint32_t addrs[] = {0x1A0, 0xEA, 0xCB, 0x12A};
  const uint8_t buses[] = {0, 2, 0, 0};
  static const uint8_t dat[32] = {};
  auto list = event.initSendcan(4);
  for (int i = 0; i < 4; i++) {
    list[i].setAddress(addrs[i]);
    list[i].setSrc(buses[i]);
    list[i].setDat(kj::ArrayPtr<const uint8_t>(dat, sizeof(dat)));
  }
  return kj::heapArray<capnp::byte>(msg.toBytes());
}

static void send(TestPanda &p, uint64_t log_mono_ns, uint64_t now_ns) {
  auto bytes = sendcan_bytes(log_mono_ns);
  can_tx::on_sendcan(&p, reinterpret_cast<const char *>(bytes.begin()), bytes.size(), now_ns);
}

static std::vector<uint8_t> reply(const can_tx_stats_t &s) {
  const uint8_t *b = reinterpret_cast<const uint8_t *>(&s);
  return std::vector<uint8_t>(b, b + sizeof(s));
}

static bool has(const std::string &line, const std::string &part) {
  return line.find(part) != std::string::npos;
}

// review r1: the deadline is checked before every transfer, so a retry that starts after a NACK backoff (or after
// waiting for the SPI lock) never goes out past it, and a write already past it is never started
static void deadline_before_every_transfer() {
  TestPanda p;
  p.spi->refused = {0};
  uint8_t frame[6 + 8] = {};  // one 8-byte frame for bus 0
  frame[0] = (8 << 4) | (0 << 1);
  (void)p.spi->take_can_tx_nack_stats();

  const double deadline = millis_since_boot() + 3.0;
  const int ret = p.spi->bulk_write(3, frame, sizeof(frame), 0, deadline);
  CHECK(ret == SpiError::EXPIRED);
  CHECK(p.spi->transfers.size() > 4);  // retried, with backoff
  for (const auto &t : p.spi->transfers) {
    CHECK(t.at_ms <= deadline);
  }
  const auto s = p.spi->take_can_tx_nack_stats();
  CHECK(s.nacks == p.spi->transfers.size());
  CHECK(s.expired == 1);
  CHECK(s.longest_ms <= 4);

  p.spi->transfers.clear();
  CHECK(p.spi->bulk_write(3, frame, sizeof(frame), 0, millis_since_boot() - 1.0) == SpiError::EXPIRED);
  CHECK(p.spi->transfers.empty());
  const auto s2 = p.spi->take_can_tx_nack_stats();
  CHECK((s2.expired == 1) && (s2.nacks == 0) && (s2.longest_ms == 0));
}

// review op-r2 B1: the deadline is checked once the write holds the SPI lock. Another thread's control request holds
// the lock until 20 ms after a CAN write with a 5 ms deadline started: the write gets the lock past its deadline (or,
// if its thread ran late, starts past it) and is never sent. Every wait is bounded (review op-r3 B1)
static void deadline_checked_after_the_spi_lock() {
  TestPanda p;
  p.spi->hold_control = true;
  (void)p.spi->take_can_tx_nack_stats();
  std::thread control([&] {
    uint8_t buf[64];
    (void)p.spi->control_read(0xc7, 0, 0, buf, sizeof(buf));
  });
  const double give_up = millis_since_boot() + 2000;
  while (!p.spi->control_entered && (millis_since_boot() < give_up)) {
    std::this_thread::sleep_for(std::chrono::microseconds(100));
  }
  const bool entered = p.spi->control_entered;  // decided once: the flag may still be set late
  if (!entered) {
    p.spi->release_control = true;  // let it through and join it, so the failure below is reported, not terminate()d
    control.join();
  }
  REQUIRE(entered);
  uint8_t frame[6 + 8] = {};  // one 8-byte frame for bus 0
  frame[0] = (8 << 4) | (0 << 1);
  const double deadline = millis_since_boot() + 5.0;
  int ret = 0;
  std::thread writer([&] { ret = p.spi->bulk_write(3, frame, sizeof(frame), 0, deadline); });
  std::this_thread::sleep_for(std::chrono::milliseconds(20));
  p.spi->release_control = true;
  writer.join();
  if (control.joinable()) {
    control.join();
  }
  CHECK(ret == SpiError::EXPIRED);
  CHECK(p.can_writes().empty());
  CHECK(p.spi->take_can_tx_nack_stats().expired == 1);
}

// review op-r3 B4: the real spi_exchange, below it a transport whose panda isn't ready for the request. The first
// request goes before send_by and its answer comes back past it: the request is not sent again. send_by is 50 ms out
// and the transport holds its first answer until 1 ms past it, so the test doesn't depend on scheduling; a write that
// still starts past send_by (the thread held up 50 ms) is EXPIRED before any transfer, which is right too
// (review op-r4 B1)
class NotReadyTransport : public PandaSpiHandle {
public:
  std::vector<double> sent_at;
  double answer_after = 0;
protected:
  int lltransfer(spi_ioc_transfer &t) override {
    sent_at.push_back(millis_since_boot());
    while ((sent_at.size() == 1) && (millis_since_boot() <= answer_after)) {
      std::this_thread::sleep_for(std::chrono::microseconds(100));
    }
    reinterpret_cast<uint8_t *>(t.rx_buf)[0] = 0x00;  // not SPI_SLAVE_READY: the panda didn't take the request
    return static_cast<int>(t.len);
  }
};

static void exchange_never_resends_past_the_deadline() {
  NotReadyTransport spi;
  uint8_t frame[6 + 8] = {};
  frame[0] = (8 << 4) | (0 << 1);
  const double send_by = millis_since_boot() + 50.0;
  spi.answer_after = send_by + 1.0;
  const int ret = spi.bulk_write(3, frame, sizeof(frame), 500, send_by);
  CHECK(ret == SpiError::EXPIRED);
  CHECK(spi.sent_at.size() <= 1);
  for (double at : spi.sent_at) {
    CHECK(at <= send_by);
  }
}

// one write per bus, bus 0 first: a refused bus is given up within 5 ms and doesn't hold up the other
static void a_refused_bus_holds_up_only_itself() {
  for (uint8_t stuck : {2, 0}) {
    TestPanda p;
    p.spi->refused = {stuck};
    const uint64_t now = nanos_since_boot();
    const double t0 = millis_since_boot();
    send(p, now, now);
    const auto writes = p.can_writes();
    REQUIRE(writes.size() > 2);
    CHECK(writes[0].buses == std::set<uint8_t>({0}));
    const auto first_bus2 = std::find_if(writes.begin(), writes.end(), [](const Transfer &t) { return t.buses.count(2) > 0; });
    REQUIRE(first_bus2 != writes.end());
    for (const auto &w : writes) {
      CHECK(w.buses.size() == 1);
      CHECK(w.at_ms <= t0 + 2 * sendcan_age::BUS_NACK_BUDGET_MS);
    }
    if (stuck == 2) {
      CHECK(std::count_if(writes.begin(), writes.end(), [](const Transfer &t) { return t.buses.count(0) > 0; }) == 1);
      for (auto w = first_bus2; w != writes.end(); ++w) {
        CHECK(w->at_ms <= first_bus2->at_ms + sendcan_age::BUS_NACK_BUDGET_MS);
      }
    } else {
      CHECK(std::count_if(writes.begin(), writes.end(), [](const Transfer &t) { return t.buses.count(2) > 0; }) == 1);
    }
  }
}

// review r1: a stale message reaching the subscriber is never written; a fresh one is
static void stale_message_never_written() {
  TestPanda p;
  const uint64_t now = nanos_since_boot();
  send(p, now - sendcan_age::MAX_AGE_NS - 1, now);
  CHECK(p.can_writes().empty());
  send(p, now - sendcan_age::MAX_AGE_NS + 5 * 1000000ULL, now);  // 5 ms left before its deadline: goes, a write per bus
  CHECK(p.can_writes().size() == 2);
}

// review r1: the logged interval carries the host's stale drops and the panda's drop counts; a short 0xc7 reply
// still logs the host's side, and the panda's drops show in the next interval
static void stats_line_reports_host_and_panda() {
  TestPanda p;
  can_tx_stats_t s = {};
  p.spi->stats_reply = reply(s);
  (void)can_tx::stats_line(&p);  // the baseline
  const uint64_t now = nanos_since_boot();

  // the panda's reply is cut short: the host's drops are still there
  send(p, now - 50 * 1000000ULL, now);
  p.spi->stats_reply = std::vector<uint8_t>(10, 0);
  auto line = can_tx::stats_line(&p);
  REQUIRE(line.has_value());
  CHECK(line->warning);
  CHECK(has(line->text, "can tx: panda n/a |"));
  CHECK(has(line->text, "stale 1 msgs 4 frames oldest 50 ms"));

  // a whole reply with drops since the baseline, and another stale message, in one interval
  s.depth[2] = 229;
  s.max_depth[2] = 229;
  s.fwd_drop[2] = 5;
  s.host_drop[1] = 1;
  s.wait_nack[0] = 2;
  s.spi_nack = 3;
  p.spi->stats_reply = reply(s);
  send(p, now - 41 * 1000000ULL, now);
  line = can_tx::stats_line(&p);
  REQUIRE(line.has_value());
  CHECK(line->warning);
  CHECK(has(line->text, "depth [0,0,229] maxDepth [0,0,229] fwdDrop [0,0,5] hostDrop [0,1,0] waitNack [2,0,0] ageDrop [0,0,0] pandaNack 3 |"));
  CHECK(has(line->text, "stale 1 msgs 4 frames oldest 41 ms"));

  // a write given up: expired, with the NACKs behind it
  p.spi->refused = {2};
  send(p, nanos_since_boot(), nanos_since_boot());
  s.max_depth[2] = 0;
  s.depth[2] = 0;
  p.spi->stats_reply = reply(s);
  line = can_tx::stats_line(&p);
  REQUIRE(line.has_value());
  CHECK(line->warning);
  CHECK(has(line->text, "fwdDrop [0,0,0] hostDrop [0,0,0] waitNack [0,0,0] ageDrop [0,0,0] pandaNack 0 |"));
  CHECK(has(line->text, "expired 1 stale 0 msgs"));
  CHECK(!has(line->text, "| nack 0 "));

  // only the panda refused writes behind a held queue head (round 3): still a warning
  p.spi->refused = {};
  (void)can_tx::stats_line(&p);  // clears the host's expiry above
  s.wait_nack[2] = 4;
  p.spi->stats_reply = reply(s);
  line = can_tx::stats_line(&p);
  REQUIRE(line.has_value());
  CHECK(line->warning);
  CHECK(has(line->text, "waitNack [0,0,4] ageDrop [0,0,0] pandaNack 0 |"));

  // only the panda dropped host frames taken late (round 6): still a warning
  s.age_drop[0] = 3;
  p.spi->stats_reply = reply(s);
  line = can_tx::stats_line(&p);
  REQUIRE(line.has_value());
  CHECK(line->warning);
  CHECK(has(line->text, "waitNack [0,0,0] ageDrop [3,0,0] pandaNack 0 |"));

  // nothing happened: quiet, logged only every 10th interval
  int logged = 0;
  for (int i = 0; i < 10; i++) {
    line = can_tx::stats_line(&p);
    logged += line.has_value() ? 1 : 0;
    CHECK(!line.has_value() || !line->warning);
  }
  CHECK(logged == 1);
}

int main() {
  return run_native_test([] {
    deadline_before_every_transfer();
    deadline_checked_after_the_spi_lock();
    exchange_never_resends_past_the_deadline();
    a_refused_bus_holds_up_only_itself();
    stale_message_never_written();
    stats_line_reports_host_and_panda();
  });
}
