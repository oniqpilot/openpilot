// Decode only envelope identity, validity, timestamps and allowlisted CAN metadata.
#include <cerrno>
#include <cstdint>

#include <capnp/serialize.h>
#include "cereal/gen/cpp/log.capnp.h"

extern "C" int link_check_can(const void *data, size_t size, const uint64_t *signatures,
                              uint64_t *stamp, uint8_t *valid, uint32_t *frames, size_t limit) {
  if (size % sizeof(capnp::word)) return -EBADMSG;
  try {
    capnp::ReaderOptions options;
    options.traversalLimitInWords = 16384;
    options.nestingLimit = 16;
    capnp::FlatArrayMessageReader reader(
      kj::arrayPtr(static_cast<const capnp::word *>(data), size / sizeof(capnp::word)), options);
    const auto event = reader.getRoot<cereal::Event>();
    if (!event.isCan()) return -EBADMSG;
    *stamp = event.getLogMonoTime();
    *valid = event.getValid();
    if (!*valid) return 0;
    const auto can = event.getCan();
    if (can.size() > limit) return -EMSGSIZE;
    int count = 0;
    for (const auto frame : can) {
      const uint32_t address = frame.getAddress();
      if (address >= 2048 || !signatures[address]) continue;
      const uint32_t source = frame.getSrc();
      if (source >= 16 || source % 4 == 3) continue;
      const size_t length = frame.getDat().size();
      if (length >= 64 || !(signatures[address] & (uint64_t{1} << length))) continue;
      frames[count++] = (source << 17) | (address << 6) | length;
    }
    return count;
  } catch (const kj::Exception &) {
    return -EBADMSG;
  }
}
