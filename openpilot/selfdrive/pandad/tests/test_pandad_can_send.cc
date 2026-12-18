#include <cmath>
#include <cstring>
#include <set>
#include <vector>

#include "common/tests/native_test.h"
#include "common/timing.h"
#include "openpilot/cereal/messaging/messaging.h"
#include "selfdrive/pandad/panda.h"
#include "selfdrive/pandad/sendcan_age.h"

// Panda::can_send against a fake SPI handle: each bus's frames go as their own endpoint-3 write, and a bus the panda
// refuses is given up within sendcan_age::BUS_NACK_BUDGET_MS while the other buses still go. This file defines
// PandaSpiHandle in place of spi.cc, so the real can_send in panda.cc talks to it.

namespace fake {
std::set<uint8_t> refused_buses;  // the panda NACKs every write for these
struct Write {
  int endpoint;
  std::set<uint8_t> buses;  // the buses of the frames in it
  double started_ms;
  double nack_deadline_ms;
};
std::vector<Write> writes;
}  // namespace fake

PandaSpiHandle::PandaSpiHandle(std::string serial) : hw_serial(serial) {}
PandaSpiHandle::~PandaSpiHandle() {}
void PandaSpiHandle::cleanup() {}
std::vector<std::string> PandaSpiHandle::list() { return {}; }
int PandaSpiHandle::control_write(uint8_t, uint16_t, uint16_t, unsigned int) { return 0; }
int PandaSpiHandle::control_read(uint8_t, uint16_t, uint16_t, unsigned char *, uint16_t, unsigned int) { return -1; }
int PandaSpiHandle::bulk_read(unsigned char, unsigned char *, int, unsigned int) { return 0; }
PandaSpiHandle::CanTxNackStats PandaSpiHandle::take_can_tx_nack_stats() { return {}; }

int PandaSpiHandle::bulk_write(unsigned char endpoint, unsigned char *data, int length, unsigned int, double nack_deadline) {
  fake::Write w = {endpoint, {}, millis_since_boot(), nack_deadline};
  for (int pos = 0; pos < length;) {
    can_header header;
    memcpy(&header, &data[pos], sizeof(header));
    w.buses.insert(header.bus);
    pos += sizeof(header) + dlc_to_len[header.data_len_code];
  }
  fake::writes.push_back(w);
  for (uint8_t bus : w.buses) {
    if (fake::refused_buses.count(bus)) {
      return -1;  // NACKed until nack_deadline, then given up (spi_transfer_retry)
    }
  }
  return length;
}

struct PandaCanSendTest : public Panda {
  PandaCanSendTest() : Panda() { handle = std::make_unique<PandaSpiHandle>("fake"); }
};

// the Ioniq 9 control set: 0x1A0 / 0xCB / 0x12A on bus 0, the MDPS copy 0xEA on bus 2
static capnp::List<cereal::CanData>::Reader control_frames(MessageBuilder &msg) {
  const uint32_t addrs[] = {0x1A0, 0xEA, 0xCB, 0x12A};
  const uint8_t buses[] = {0, 2, 0, 0};
  auto list = msg.initEvent().initSendcan(4);
  static const uint8_t dat[32] = {};
  for (int i = 0; i < 4; i++) {
    list[i].setAddress(addrs[i]);
    list[i].setSrc(buses[i]);
    list[i].setDat(kj::ArrayPtr<const uint8_t>(dat, sizeof(dat)));
  }
  return list.asReader();
}

static void send_case(std::set<uint8_t> refused, bool expect_sent, double msg_deadline) {
  PandaCanSendTest panda;
  MessageBuilder msg;
  auto list = control_frames(msg);
  fake::refused_buses = refused;
  fake::writes.clear();

  CHECK(panda.can_send(list, msg_deadline) == expect_sent);

  // one write per bus, bus 0 first, each holding only its own bus's frames: a refused bus doesn't stop the other
  REQUIRE(fake::writes.size() == 2);
  CHECK(fake::writes[0].endpoint == 3);
  CHECK(fake::writes[0].buses == std::set<uint8_t>({0}));
  CHECK(fake::writes[1].buses == std::set<uint8_t>({2}));
  for (const auto &w : fake::writes) {
    // given up no later than 5 ms after the write started, nor past the message's deadline
    CHECK(w.nack_deadline_ms <= w.started_ms + sendcan_age::BUS_NACK_BUDGET_MS);
    CHECK(w.nack_deadline_ms <= msg_deadline);
  }
}

int main() {
  return run_native_test([] {
    const double far = millis_since_boot() + 1000.0;
    send_case({}, true, far);    // all goes
    send_case({2}, false, far);  // the camera bus is stuck: bus 0 still went, the call reports a give-up
    send_case({0}, false, far);  // bus 0 is stuck: the bus-2 copy still goes
    // a message close to its 40 ms deadline: each bus write is given up at that deadline, not 5 ms later
    const double soon = millis_since_boot() + 1.0;
    send_case({2}, false, soon);
    CHECK(fake::writes[1].nack_deadline_ms == soon);
  });
}
