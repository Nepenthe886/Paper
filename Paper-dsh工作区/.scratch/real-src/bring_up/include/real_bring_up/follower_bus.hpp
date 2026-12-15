// Copyright 2026 SO-ARM101 real-follower bring-up.
//
// Serial bus driver for the six STS3215 servos of the physical SO-101
// *follower* arm (factory 3.10 firmware, 1,000,000 baud, CH343 adapter).
//
// This driver CAN command motion, unlike a read-only diagnostic bus.  To keep
// the physical arm safe, every write is restricted to the RAM motion/control
// registers and must pass a hard-coded whitelist:
//
//   * torqueEnable (0x28, 1 byte)          via write_u8()
//   * acceleration(0x29), targetPosition(0x2A), goalPWM(0x2C),
//     goalVelocity(0x2E)                  via sync_write(), a 7-byte block
//                                            starting at 0x29
//
// Writes to EEPROM/settings (positionCorrection, limits, PID, baud, ID, lock,
// ...) are rejected before any byte is sent.  No EEPROM register is writable
// through this API.  Reads may access any register via sync_read().
//
// The CH343 adapter used on this machine only delivers servo replies after
// the next host write.  After every request frame this driver waits
// `flush_delay_ms` and writes one 0x00 dummy byte (not an STS frame) to
// release the pending response; this also works with adapters that answer
// immediately.
//
// Error handling: I/O and protocol errors are reported through the bool return
// value and `error` (all-or-nothing for output containers); no exception is
// thrown for them.  Allocation failure (std::bad_alloc) is not caught.
//
// Thread-safety: one FollowerBus instance is meant to be used from one thread.

#ifndef REAL_BRING_UP__FOLLOWER_BUS_HPP_
#define REAL_BRING_UP__FOLLOWER_BUS_HPP_

#include <cstddef>
#include <cstdint>
#include <map>
#include <string>
#include <vector>

namespace real_bring_up
{

struct FollowerBusOptions
{
  std::string port;
  /// Supported: 9600, 19200, 38400, 57600, 115200, 230400, 460800, 500000,
  /// 921600, 1000000.
  int baud_rate = 1000000;
  std::vector<int> expected_ids{1, 2, 3, 4, 5, 6};
  int flush_delay_ms = 3;
  int response_timeout_ms = 80;
  int discovery_timeout_ms = 250;
};

class FollowerBus
{
public:
  // STS protocol constants.
  static constexpr std::uint8_t kBroadcastId = 0xFE;
  static constexpr std::uint8_t kPingInstruction = 0x01;
  static constexpr std::uint8_t kReadInstruction = 0x02;
  static constexpr std::uint8_t kWriteInstruction = 0x03;
  static constexpr std::uint8_t kSyncReadInstruction = 0x82;
  static constexpr std::uint8_t kSyncWriteInstruction = 0x83;

  // Allowed write addresses (RAM control/motion registers only).
  static constexpr std::uint8_t kTorqueEnableAddress = 0x28;
  static constexpr std::uint8_t kMotionBlockAddress = 0x29;  // acceleration
  static constexpr std::uint8_t kMotionBlockLength = 7;      // 0x29..0x2F
  static constexpr std::uint8_t kMaxWritableAddress = 0x2F;
  static constexpr std::uint8_t kTargetPositionOffset = 1;   // inside 0x29 block
  static constexpr std::uint8_t kGoalPwmOffset = 3;
  static constexpr std::uint8_t kGoalVelocityOffset = 5;

  explicit FollowerBus(FollowerBusOptions options);
  ~FollowerBus();

  FollowerBus(const FollowerBus &) = delete;
  FollowerBus & operator=(const FollowerBus &) = delete;
  FollowerBus(FollowerBus &&) = delete;
  FollowerBus & operator=(FollowerBus &&) = delete;

  /// Open + configure the serial port (raw 8N1, no flow control, O_NONBLOCK,
  /// baud from options).  Performs no STS bus I/O; only the kernel input queue
  /// is flushed.  If already open, it is closed and reopened.
  bool open(std::string & error);

  /// Close the port if open; idempotent.
  void close();

  bool is_open() const;

  /// Broadcast PING (0xFE).  Every expected ID must answer with a zero status
  /// error within discovery_timeout_ms.  On success `ids` = expected IDs in
  /// ascending order.
  bool discover(std::vector<int> & ids, std::string & error);

  /// SYNC_READ `length` bytes starting at `address` from every servo in
  /// `ids`.  Returns one payload vector per ID (in ids order), excluding the
  /// status error byte.  All IDs must answer within response_timeout_ms with
  /// error byte 0.  Any register address is readable.
  bool sync_read(
    const std::vector<int> & ids,
    std::uint8_t address,
    std::uint8_t length,
    std::vector<std::vector<std::uint8_t>> & payloads,
    std::string & error);

  /// Individual WRITE of one byte.  Only torqueEnable (0x28) is allowed.
  /// Waits for the status reply and requires error byte 0.
  bool write_u8(int id, std::uint8_t address, std::uint8_t value, std::string & error);

  /// Broadcast SYNC_WRITE.  Only address ranges fully inside [0x28, 0x2F] are
  /// allowed (EEPROM/settings writes are rejected).  Each servo gets the same
  /// number of bytes as the first payload.  No reply is expected.
  bool sync_write(
    const std::vector<int> & ids,
    std::uint8_t address,
    const std::vector<std::vector<std::uint8_t>> & payloads,
    std::string & error);

private:
  bool write_frame_and_flush(const std::vector<std::uint8_t> & frame, std::string & error);
  bool write_all(const std::uint8_t * data, std::size_t size, std::string & error);
  bool drain_output(std::string & error);
  struct ExpectedReply
  {
    int id;
    std::size_t payload_size;  // status error byte + data bytes
  };

  /// Collect one zero-error status reply per expected ID.  `replies` is aligned
  /// with `wanted` and holds data bytes only (status error byte stripped).
  bool collect_replies(
    const std::vector<ExpectedReply> & wanted,
    int timeout_ms,
    std::vector<std::vector<std::uint8_t>> & replies,
    std::string & error);
  bool send_frame(const std::vector<std::uint8_t> & frame, std::string & error);
  void clear_stale_input();

  FollowerBusOptions options_;
  int fd_ = -1;
};

}  // namespace real_bring_up

#endif  // REAL_BRING_UP__FOLLOWER_BUS_HPP_
