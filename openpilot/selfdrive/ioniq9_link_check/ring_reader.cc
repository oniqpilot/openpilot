#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <memory>

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include "msgq/msgq.h"

namespace {
static_assert(__atomic_always_lock_free(sizeof(uint64_t), nullptr));
static_assert(offsetof(msgq_header_t, write_uid) == 16);

struct Reader {
  const msgq_header_t *header;
  uint32_t capacity;
  uint64_t publisher;
  uint64_t cursor;

  uint64_t write_cursor() const { return __atomic_load_n(&header->write_pointer, __ATOMIC_ACQUIRE); }
  uint64_t write_uid() const { return __atomic_load_n(&header->write_uid, __ATOMIC_ACQUIRE); }

  // msgq reserves room for three copies of every message. Stay at least one
  // maximum writer allocation away from the unread bytes, including a write
  // that has begun without publishing its new cursor.
  bool readable(uint64_t end) const {
    uint32_t read_cycle = cursor >> 32;
    uint32_t write_cycle = end >> 32;
    uint32_t read_pos = cursor;
    uint32_t write_pos = end;
    if (read_pos >= capacity || write_pos >= capacity) return false;
    uint32_t cycles = write_cycle - read_cycle;
    if (cycles > 1) return false;
    int64_t distance = int64_t(cycles) * capacity + int64_t(write_pos) - read_pos;
    return distance >= 0 && distance <= 2 * capacity / 3;
  }

  int receive(char *buffer, size_t limit) {
    const uint64_t end = write_cursor();
    if (publisher != write_uid()) return -ESTALE;
    if (cursor == end) return 0;
    if (!readable(end)) return -EOVERFLOW;

    const char *data = reinterpret_cast<const char *>(header + 1);
    uint32_t position = cursor;
    uint64_t cycle = cursor >> 32;
    auto length_at = [&](uint32_t pos) {
      return __atomic_load_n(reinterpret_cast<const int64_t *>(data + pos), __ATOMIC_ACQUIRE);
    };
    if ((position & 7) || position > capacity - sizeof(int64_t)) return -EIO;
    int64_t length = length_at(position);
    if (length == -1) {
      position = 0;
      ++cycle;
      if ((end >> 32) != uint32_t(cycle)) return -EOVERFLOW;
      if (uint32_t(end) == 0) return 0; // Publisher has only committed the wrap.
      length = length_at(position);
    }
    if (length <= 0 || uint64_t(length) > limit ||
        uint64_t(length) > capacity - position - sizeof(int64_t)) return -EMSGSIZE;
    const uint32_t next = ALIGN(position + sizeof(int64_t) + length);
    if ((end >> 32) == uint32_t(cycle) && next > uint32_t(end)) return -EIO;
    std::memcpy(buffer, data + position + sizeof(int64_t), length);
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    if (publisher != write_uid()) return -ESTALE;
    if (!readable(write_cursor())) return -EOVERFLOW;
    cursor = (cycle << 32) | next;
    return length;
  }

  ~Reader() { munmap(const_cast<msgq_header_t *>(header), sizeof(*header) + capacity); }
};
}  // namespace

extern "C" void *link_check_open(const char *path, uint32_t capacity) {
  if (capacity < 1024 || capacity > 10 * 1024 * 1024 || (capacity & 7)) return nullptr;
  int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
  if (fd < 0) return nullptr;
  struct stat info{};
  const size_t length = sizeof(msgq_header_t) + capacity;
  const bool valid = fstat(fd, &info) == 0 && S_ISREG(info.st_mode) &&
                     info.st_size == static_cast<off_t>(length);
  void *memory = valid ? mmap(nullptr, length, PROT_READ, MAP_SHARED, fd, 0) : MAP_FAILED;
  close(fd);
  if (memory == MAP_FAILED) return nullptr;
  auto reader = std::make_unique<Reader>();
  reader->header = static_cast<const msgq_header_t *>(memory);
  reader->capacity = capacity;
  reader->publisher = reader->write_uid();
  reader->cursor = reader->write_cursor();
  if (!reader->publisher || reader->publisher != reader->write_uid()) return nullptr;
  return reader.release();
}

extern "C" int link_check_receive(void *reader, char *buffer, size_t limit) {
  return static_cast<Reader *>(reader)->receive(buffer, limit);
}

extern "C" void link_check_close(void *reader) {
  delete static_cast<Reader *>(reader);
}
