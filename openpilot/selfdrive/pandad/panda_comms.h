#pragma once

#include <atomic>
#include <cmath>
#include <cstdint>
#include <mutex>
#include <string>
#include <vector>


#define TIMEOUT 0
#define SPI_BUF_SIZE 4096


// spi_transfer's errors (SpiError::NACK etc.; a struct so the names stay out of the global namespace)
struct SpiError {
  enum : int {
    NACK = -2,
    ACK_TIMEOUT = -3,
    SILENT = -4,
    EXPIRED = -5,  // past its nack_deadline: not sent, or sent but its response lost before a resend
  };
};

class PandaSpiHandle {
public:
  std::string hw_serial;

  PandaSpiHandle(std::string serial);
  virtual ~PandaSpiHandle();

  int control_write(uint8_t request, uint16_t param1, uint16_t param2, unsigned int timeout=TIMEOUT);
  int control_read(uint8_t request, uint16_t param1, uint16_t param2, unsigned char *data, uint16_t length, unsigned int timeout=TIMEOUT);
  // nack_deadline: millis_since_boot() after which a write the panda keeps refusing (NACK) is given up
  // nack_budget: milliseconds from its first refusal after which it is given up earlier than that
  int bulk_write(unsigned char endpoint, unsigned char* data, int length, unsigned int timeout=TIMEOUT, double nack_deadline=INFINITY,
                 double nack_budget=INFINITY);
  int bulk_read(unsigned char endpoint, unsigned char* data, int length, unsigned int timeout=TIMEOUT);
  void cleanup();

  static std::vector<std::string> list();

  // CAN TX writes (endpoint 3) the panda refused, writes given up at their nack_deadline, and the longest the panda
  // refused one write, since the last take_can_tx_nack_stats()
  struct CanTxNackStats {
    uint32_t nacks;
    uint32_t expired;
    uint32_t longest_ms;
  };
  CanTxNackStats take_can_tx_nack_stats();

protected:
  // no device: a test transport overrides spi_exchange (tests/test_pandad_can_tx.cc)
  PandaSpiHandle() = default;
  // one request and its response on the bus, called with the SPI lock held; returns the response length or a SpiError.
  // virtual for that test transport only
  virtual int spi_exchange(uint8_t endpoint, uint32_t id, uint8_t *tx_data, uint16_t tx_len, uint8_t *rx_data, uint16_t max_rx_len,
                           double deadline, double send_by);
  // one ioctl transfer on the bus. virtual for a test transport only, which answers below the real spi_exchange
  virtual int lltransfer(struct spi_ioc_transfer &t);

private:
  int spi_fd = -1;
  uint8_t tx_buf[SPI_BUF_SIZE];
  uint8_t rx_buf[SPI_BUF_SIZE];
  inline static std::recursive_mutex hw_lock;

  struct __attribute__((packed)) spi_header {
    uint8_t endpoint;
    uint32_t id;
    uint16_t tx_len;
    uint16_t rx_len;
  };
  struct __attribute__((packed)) spi_resp_header {
    uint8_t status;
    uint32_t id;
    uint16_t len;
  };

  int spi_transfer_retry(uint8_t endpoint, uint8_t *tx_data, uint16_t tx_len, uint8_t *rx_data, uint16_t max_rx_len, unsigned int timeout,
                         double nack_deadline=INFINITY, double nack_budget=INFINITY);
  int spi_transfer(uint8_t endpoint, uint32_t id, uint8_t *tx_data, uint16_t tx_len, uint8_t *rx_data, uint16_t max_rx_len,
                   double deadline, double send_by);

  spi_header header;
  uint32_t xfer_count = 0;

  std::atomic<uint32_t> can_tx_nacks{0};
  std::atomic<uint32_t> can_tx_expired{0};
  std::atomic<uint32_t> can_tx_longest_nack_ms{0};
};
