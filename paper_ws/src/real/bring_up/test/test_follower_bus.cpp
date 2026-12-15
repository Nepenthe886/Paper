// GTest coverage for the follower STS3215 serial bus driver (FollowerBus).
//
// Hardware-free: every test creates a PTY pair with openpty(), runs an STS3215
// multi-servo emulator on the master side, and points FollowerBus at the slave
// path. The emulator models the STS3215 register map (including EEPROM and the
// RAM motion block), parses request frames, and can emulate the CH343 quirk
// (replies are held until the driver sends the 0x00 dummy flush byte).
// It records every frame/byte and flags any write outside the RAM whitelist
// [0x28, 0x2F], any EEPROM write attempt, and any unexpected instruction.
//
// Covered: PING discovery; SYNC_READ of firmware (0x00), responseStatusLevel
// (0x08), settings block (0x09 len 25), control block (0x28 len 27), motion
// settings (0x52 len 4), positionCorrection/min/max, garbage/partial frames;
// SYNC_WRITE of the 7-byte motion block at 0x29 and 8-byte block at 0x28;
// individual WRITE of torqueEnable 0x28 with status checking; CH343 0x00
// dummy flush after every frame; whitelist rejection of EEPROM/settings writes
// with zero bytes emitted; missing/silent servo and timeout errors; checksum
// errors; immediate-reply adapters; stale input; open/termios/reopen/lifetime.
//
// Standalone build:
//   g++ -std=c++17 -Wall -Wextra -Wpedantic -Iinclude test/test_follower_bus.cpp
//       src/follower_bus.cpp -o test_follower_bus -lgtest -lgtest_main -lpthread -lutil

#include "real_bring_up/follower_bus.hpp"

#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <dirent.h>
#include <map>
#include <mutex>
#include <set>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pty.h>
#include <termios.h>
#include <unistd.h>

namespace
{

using Clock = std::chrono::steady_clock;
using std::chrono::milliseconds;

// ---------------------------------------------------------------------------
// Independent frame helpers.
// ---------------------------------------------------------------------------

void append_checksum(std::vector<std::uint8_t> & frame)
{
  unsigned int sum = 0;
  for (std::size_t i = 2; i < frame.size(); ++i) {
    sum += frame[i];
  }
  frame.push_back(static_cast<std::uint8_t>((~sum) & 0xFFu));
}

std::vector<std::uint8_t> make_ping_request()
{
  return {0xFF, 0xFF, 0xFE, 0x02, 0x01, 0xFE};
}

std::vector<std::uint8_t> make_sync_read_request(
  const std::vector<int> & ids, std::uint8_t address, std::uint8_t length)
{
  std::vector<std::uint8_t> f{
    0xFF, 0xFF, 0xFE, static_cast<std::uint8_t>(4 + ids.size()), 0x82, address, length};
  for (const int id : ids) {
    f.push_back(static_cast<std::uint8_t>(id));
  }
  append_checksum(f);
  return f;
}

std::vector<std::uint8_t> make_write_request(int id, std::uint8_t address, std::uint8_t value)
{
  // WRITE: params = address + value (2) -> LEN = 4.
  std::vector<std::uint8_t> f{
    0xFF, 0xFF, static_cast<std::uint8_t>(id), 0x04, 0x03, address, value};
  append_checksum(f);
  return f;
}

std::vector<std::uint8_t> make_sync_write_request(
  const std::vector<int> & ids, std::uint8_t address,
  const std::vector<std::vector<std::uint8_t>> & payloads)
{
  const std::size_t data_length = payloads.front().size();
  std::vector<std::uint8_t> f{
    0xFF, 0xFF, 0xFE,
    static_cast<std::uint8_t>(4 + ids.size() * (1 + data_length)), 0x83, address,
    static_cast<std::uint8_t>(data_length)};
  for (std::size_t i = 0; i < ids.size(); ++i) {
    f.push_back(static_cast<std::uint8_t>(ids[i]));
    f.insert(f.end(), payloads[i].begin(), payloads[i].end());
  }
  append_checksum(f);
  return f;
}

std::vector<std::uint8_t> make_status_frame(
  int id, std::uint8_t error, const std::vector<std::uint8_t> & data)
{
  std::vector<std::uint8_t> f{
    0xFF, 0xFF, static_cast<std::uint8_t>(id), static_cast<std::uint8_t>(data.size() + 2), error};
  f.insert(f.end(), data.begin(), data.end());
  append_checksum(f);
  return f;
}

std::string hex_byte(std::uint8_t value)
{
  char buffer[8];
  std::snprintf(buffer, sizeof(buffer), "0x%02X", static_cast<unsigned int>(value));
  return buffer;
}

std::string hex_dump(const std::vector<std::uint8_t> & bytes)
{
  std::string text;
  for (const std::uint8_t byte : bytes) {
    if (!text.empty()) {
      text += ' ';
    }
    text += hex_byte(byte);
  }
  return text;
}

std::vector<std::uint8_t> u16le(std::uint16_t value)
{
  return {static_cast<std::uint8_t>(value & 0xFFu), static_cast<std::uint8_t>(value >> 8)};
}

std::vector<std::uint8_t> i16le(std::int16_t value)
{
  return u16le(static_cast<std::uint16_t>(value));
}

std::vector<std::uint8_t> concat(
  const std::vector<std::uint8_t> & a, const std::vector<std::uint8_t> & b)
{
  std::vector<std::uint8_t> out = a;
  out.insert(out.end(), b.begin(), b.end());
  return out;
}

// ---------------------------------------------------------------------------
// Emulated servo register model (test data; distinct per ID).
// ---------------------------------------------------------------------------

struct ServoInit
{
  std::uint8_t firmware_major = 3;
  std::uint8_t firmware_minor = 10;
  std::uint8_t response_status_level = 1;
  std::uint16_t min_angle_limit = 0;
  std::uint16_t max_angle_limit = 4095;
  std::uint8_t configuration_flags = 0;
  std::uint8_t position_scaling_divisor = 1;
  std::int16_t position_correction = 0;
  std::uint8_t operation_mode = 0;
  std::uint8_t torque_enable = 0;
  std::uint8_t acceleration = 0;
  std::uint16_t target_position = 2048;
  std::int16_t goal_pwm = 0;
  std::int16_t goal_velocity = 0;
  std::uint8_t lock = 0;
  std::uint16_t present_position = 2048;
  std::uint8_t async_write_pending = 0;
  std::uint8_t servo_status = 0;
  std::uint8_t moving = 0;
  std::uint8_t motion_rate_scale = 0;
  std::uint8_t minimum_velocity = 0;
  std::uint8_t maximum_velocity = 0;
  std::uint8_t maximum_acceleration = 0;
};

ServoInit test_servo_init(int id)
{
  ServoInit s;
  s.firmware_major = 3;
  s.firmware_minor = 10;
  s.response_status_level = 1;
  s.min_angle_limit = static_cast<std::uint16_t>(200 + 10 * id);
  s.max_angle_limit = static_cast<std::uint16_t>(3000 + 50 * id);
  s.configuration_flags = 0;
  s.position_scaling_divisor = 1;
  s.position_correction = static_cast<std::int16_t>(id * 37 - 100);  // mixed signs
  s.operation_mode = 0;
  s.torque_enable = 0;
  s.acceleration = 0;
  s.target_position = static_cast<std::uint16_t>(2048 + 10 * id);
  s.goal_pwm = 0;
  s.goal_velocity = 0;
  s.lock = 0;
  s.present_position = static_cast<std::uint16_t>(2000 + id);
  s.async_write_pending = 0;
  s.servo_status = 0;
  s.moving = 0;
  s.motion_rate_scale = 0;
  s.minimum_velocity = static_cast<std::uint8_t>(10 + id);
  s.maximum_velocity = static_cast<std::uint8_t>(100 + id);
  s.maximum_acceleration = static_cast<std::uint8_t>(20 + id);
  return s;
}

void put16(std::vector<std::uint8_t> & memory, std::size_t address, std::uint16_t value)
{
  memory[address] = static_cast<std::uint8_t>(value & 0xFFu);
  memory[address + 1] = static_cast<std::uint8_t>(value >> 8);
}

std::vector<std::uint8_t> build_memory(const ServoInit & s)
{
  std::vector<std::uint8_t> m(256, 0);
  m[0x00] = s.firmware_major;
  m[0x01] = s.firmware_minor;
  m[0x08] = s.response_status_level;
  put16(m, 0x09, s.min_angle_limit);
  put16(m, 0x0B, s.max_angle_limit);
  m[0x12] = s.configuration_flags;
  m[0x1E] = s.position_scaling_divisor;
  put16(m, 0x1F, static_cast<std::uint16_t>(s.position_correction));
  m[0x21] = s.operation_mode;
  m[0x28] = s.torque_enable;
  m[0x29] = s.acceleration;
  put16(m, 0x2A, s.target_position);
  put16(m, 0x2C, static_cast<std::uint16_t>(s.goal_pwm));
  put16(m, 0x2E, static_cast<std::uint16_t>(s.goal_velocity));
  m[0x37] = s.lock;
  put16(m, 0x38, s.present_position);
  m[0x40] = s.async_write_pending;
  m[0x41] = s.servo_status;
  m[0x42] = s.moving;
  m[0x52] = s.motion_rate_scale;
  m[0x53] = s.minimum_velocity;
  m[0x54] = s.maximum_velocity;
  m[0x55] = s.maximum_acceleration;
  return m;
}

std::vector<std::uint8_t> expected_minmax(int id)
{
  const ServoInit s = test_servo_init(id);
  return concat(u16le(s.min_angle_limit), u16le(s.max_angle_limit));
}

std::vector<std::uint8_t> expected_correction(int id)
{
  return i16le(test_servo_init(id).position_correction);
}

std::vector<std::uint8_t> expected_motion_block(int id)
{
  const ServoInit s = test_servo_init(id);
  std::vector<std::uint8_t> out;
  out.push_back(s.acceleration);
  out = concat(out, u16le(s.target_position));
  out = concat(out, i16le(s.goal_pwm));
  out = concat(out, i16le(s.goal_velocity));
  return out;
}

std::vector<std::vector<std::uint8_t>> make_motion_payloads(const std::vector<int> & ids)
{
  std::vector<std::vector<std::uint8_t>> out;
  for (const int id : ids) {
    std::vector<std::uint8_t> p;
    p.push_back(static_cast<std::uint8_t>(10 + id));  // acceleration
    p = concat(p, u16le(static_cast<std::uint16_t>(2048 + 100 * id)));
    p = concat(p, i16le(static_cast<std::int16_t>(-50 * id)));
    p = concat(p, i16le(static_cast<std::int16_t>(500 * id)));
    out.push_back(p);
  }
  return out;
}

std::vector<std::vector<std::uint8_t>> make_full_control_payloads(const std::vector<int> & ids)
{
  std::vector<std::vector<std::uint8_t>> out;
  for (const int id : ids) {
    std::vector<std::uint8_t> p;
    p.push_back(1);  // torqueEnable = 1
    p.push_back(static_cast<std::uint8_t>(20 + id));
    p = concat(p, u16le(static_cast<std::uint16_t>(1500 + 50 * id)));
    p = concat(p, i16le(static_cast<std::int16_t>(10 * id)));
    p = concat(p, i16le(static_cast<std::int16_t>(200 * id)));
    out.push_back(p);
  }
  return out;
}

// ---------------------------------------------------------------------------
// Independent PTY STS3215 follower emulator.
// ---------------------------------------------------------------------------

struct EmulatorConfig
{
  std::vector<int> servo_ids{1, 2, 3, 4, 5, 6};
  std::map<int, ServoInit> overrides;
  std::set<int> silent_ids;
  std::set<int> error_ids;
  std::uint8_t error_code = 0x04;
  std::set<int> corrupt_checksum_ids;
  std::vector<std::uint8_t> garbage_prefix;
  bool ch343_mode = true;
  int reply_chunk_size = 0;
  int reply_chunk_delay_ms = 0;
};

struct ObservedFrame
{
  std::uint8_t id = 0;
  std::uint8_t instruction = 0;
  std::vector<std::uint8_t> params;
  std::vector<std::uint8_t> raw;
};

struct WriteRecord
{
  bool sync = false;
  int id = 0;
  std::uint8_t address = 0;
  std::vector<std::uint8_t> data;
};

class PtyEmulator
{
public:
  explicit PtyEmulator(EmulatorConfig config)
  : config_(std::move(config))
  {
    for (const int id : config_.servo_ids) {
      const auto it = config_.overrides.find(id);
      memory_[id] = build_memory(it != config_.overrides.end() ? it->second : test_servo_init(id));
    }
    if (::openpty(&master_fd_, &slave_fd_, nullptr, nullptr, nullptr) != 0) {
      throw std::runtime_error(std::string("openpty failed: ") + std::strerror(errno));
    }
    char name[256];
    if (::ttyname_r(slave_fd_, name, sizeof(name)) != 0) {
      ::close(master_fd_);
      ::close(slave_fd_);
      master_fd_ = -1;
      slave_fd_ = -1;
      throw std::runtime_error("ttyname_r failed on PTY slave");
    }
    slave_path_ = name;
    const int flags = ::fcntl(master_fd_, F_GETFL, 0);
    if (flags >= 0) {
      ::fcntl(master_fd_, F_SETFL, flags | O_NONBLOCK);
    }
    thread_ = std::thread([this]() {run();});
  }

  ~PtyEmulator()
  {
    stop();
    if (master_fd_ >= 0) {
      ::close(master_fd_);
      master_fd_ = -1;
    }
    if (slave_fd_ >= 0) {
      ::close(slave_fd_);
      slave_fd_ = -1;
    }
  }

  PtyEmulator(const PtyEmulator &) = delete;
  PtyEmulator & operator=(const PtyEmulator &) = delete;

  void stop()
  {
    stop_.store(true);
    if (thread_.joinable()) {
      thread_.join();
    }
  }

  const std::string & slave_path() const {return slave_path_;}
  int slave_fd() const {return slave_fd_;}

  std::vector<ObservedFrame> frames() const
  {
    std::lock_guard<std::mutex> lock(mutex_);
    return frames_;
  }
  std::vector<std::string> events() const
  {
    std::lock_guard<std::mutex> lock(mutex_);
    return events_;
  }
  std::size_t flush_count() const
  {
    std::lock_guard<std::mutex> lock(mutex_);
    return flush_events_;
  }
  std::vector<WriteRecord> writes() const
  {
    std::lock_guard<std::mutex> lock(mutex_);
    return writes_;
  }
  std::vector<std::string> violations() const
  {
    std::lock_guard<std::mutex> lock(mutex_);
    return violations_;
  }
  std::vector<std::uint8_t> unexpected_bytes() const
  {
    std::lock_guard<std::mutex> lock(mutex_);
    return unexpected_bytes_;
  }
  std::size_t bad_request_checksums() const
  {
    std::lock_guard<std::mutex> lock(mutex_);
    return bad_request_checksums_;
  }

  std::vector<std::uint8_t> regs(int id, std::uint8_t address, std::size_t length) const
  {
    std::lock_guard<std::mutex> lock(mutex_);
    const auto it = memory_.find(id);
    if (it == memory_.end() || static_cast<std::size_t>(address) + length > 256u) {
      return {};
    }
    return std::vector<std::uint8_t>(
      it->second.begin() + address, it->second.begin() + address + static_cast<std::ptrdiff_t>(length));
  }

  std::uint8_t reg(int id, std::uint8_t address) const
  {
    const auto v = regs(id, address, 1);
    return v.empty() ? 0xFF : v[0];
  }

  bool wait_for_flushes(std::size_t expected, milliseconds timeout = milliseconds(2000)) const
  {
    const auto deadline = Clock::now() + timeout;
    while (Clock::now() < deadline) {
      {
        std::lock_guard<std::mutex> lock(mutex_);
        if (flush_events_ >= expected) {
          return true;
        }
      }
      std::this_thread::sleep_for(milliseconds(1));
    }
    std::lock_guard<std::mutex> lock(mutex_);
    return flush_events_ >= expected;
  }

  void inject_raw(const std::vector<std::uint8_t> & bytes)
  {
    write_all_raw(bytes);
  }

private:
  void run()
  {
    std::vector<std::uint8_t> rx;
    std::vector<std::uint8_t> pending;
    while (!stop_.load()) {
      struct pollfd pfd;
      pfd.fd = master_fd_;
      pfd.events = POLLIN;
      pfd.revents = 0;
      const int rc = ::poll(&pfd, 1, 2);
      if (rc > 0 && (pfd.revents & POLLIN) != 0) {
        std::uint8_t chunk[512];
        for (;;) {
          const ssize_t n = ::read(master_fd_, chunk, sizeof(chunk));
          if (n > 0) {
            rx.insert(rx.end(), chunk, chunk + n);
            continue;
          }
          if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) {
            break;
          }
          if (n < 0 && errno == EIO) {
            std::this_thread::sleep_for(milliseconds(1));
            break;
          }
          break;
        }
        process(rx, pending);
      } else if (rc > 0 && (pfd.revents & (POLLHUP | POLLERR)) != 0) {
        std::this_thread::sleep_for(milliseconds(1));
      } else if (rc < 0 && errno != EINTR) {
        std::this_thread::sleep_for(milliseconds(1));
      }
    }
  }

  void process(std::vector<std::uint8_t> & rx, std::vector<std::uint8_t> & pending)
  {
    std::size_t pos = 0;
    while (pos < rx.size()) {
      if (rx[pos] != 0xFF) {
        if (rx[pos] == 0x00) {
          {
            std::lock_guard<std::mutex> lock(mutex_);
            ++flush_events_;
            events_.push_back("flush");
          }
          if (config_.ch343_mode) {
            std::vector<std::uint8_t> out;
            out.swap(pending);
            write_wire(out);
          }
          ++pos;
          continue;
        }
        record_unexpected(rx[pos]);
        ++pos;
        continue;
      }
      if (pos + 1 >= rx.size()) {
        break;
      }
      if (rx[pos + 1] != 0xFF) {
        record_unexpected(rx[pos]);
        ++pos;
        continue;
      }
      if (pos + 4 > rx.size()) {
        break;
      }
      const std::uint8_t id = rx[pos + 2];
      const std::uint8_t length = rx[pos + 3];
      if (length < 2) {
        record_unexpected(rx[pos]);
        ++pos;
        continue;
      }
      const std::size_t total = 4u + static_cast<std::size_t>(length);
      if (pos + total > rx.size()) {
        break;
      }
      std::uint8_t sum = 0;
      for (std::size_t i = pos + 2; i < pos + 3 + length; ++i) {
        sum = static_cast<std::uint8_t>(sum + rx[i]);
      }
      if (static_cast<std::uint8_t>(~sum) != rx[pos + 3 + length]) {
        {
          std::lock_guard<std::mutex> lock(mutex_);
          ++bad_request_checksums_;
        }
        ++pos;
        continue;
      }
      ObservedFrame frame;
      frame.id = id;
      frame.instruction = rx[pos + 4];
      frame.params.assign(
        rx.begin() + static_cast<std::ptrdiff_t>(pos + 5),
        rx.begin() + static_cast<std::ptrdiff_t>(pos + 3 + length));
      frame.raw.assign(rx.begin() + pos, rx.begin() + pos + total);
      pos += total;
      handle_frame(frame, pending);
    }
    rx.erase(rx.begin(), rx.begin() + static_cast<std::ptrdiff_t>(pos));
  }

  void handle_frame(const ObservedFrame & frame, std::vector<std::uint8_t> & pending)
  {
    {
      std::lock_guard<std::mutex> lock(mutex_);
      frames_.push_back(frame);
      events_.push_back("request");
    }
    std::vector<std::uint8_t> replies;
    const bool broadcast = frame.id == 0xFE;
    if (frame.instruction == 0x01) {
      if (broadcast && frame.params.empty()) {
        replies = build_ping_replies();
      } else {
        record_violation("malformed PING frame raw=[" + hex_dump(frame.raw) + "]");
      }
    } else if (frame.instruction == 0x82) {
      if (broadcast && frame.params.size() >= 3) {
        replies = build_sync_read_replies(frame.params);
      } else {
        record_violation("malformed SYNC_READ frame raw=[" + hex_dump(frame.raw) + "]");
      }
    } else if (frame.instruction == 0x03) {
      if (!broadcast && frame.params.size() == 2) {
        const std::uint8_t address = frame.params[0];
        const std::uint8_t value = frame.params[1];
        apply_write(frame.id, address, {value}, false);
        replies = build_individual_write_reply(frame.id);
      } else {
        record_violation("malformed WRITE frame raw=[" + hex_dump(frame.raw) + "]");
      }
    } else if (frame.instruction == 0x83) {
      if (broadcast) {
        apply_sync_write(frame.params);
      } else {
        record_violation("SYNC_WRITE to non-broadcast ID raw=[" + hex_dump(frame.raw) + "]");
      }
    } else {
      record_violation(
        "unexpected instruction " + hex_byte(frame.instruction) + " raw=[" + hex_dump(frame.raw) + "]");
    }
    if (replies.empty()) {
      return;
    }
    std::vector<std::uint8_t> out;
    if (!config_.garbage_prefix.empty()) {
      out.insert(out.end(), config_.garbage_prefix.begin(), config_.garbage_prefix.end());
    }
    out.insert(out.end(), replies.begin(), replies.end());
    if (config_.ch343_mode) {
      pending.insert(pending.end(), out.begin(), out.end());
    } else {
      write_wire(out);
    }
  }

  std::vector<std::uint8_t> build_ping_replies() const
  {
    std::vector<std::uint8_t> out;
    for (const int id : config_.servo_ids) {
      if (config_.silent_ids.count(id) != 0) {
        continue;
      }
      const std::uint8_t error = config_.error_ids.count(id) != 0 ? config_.error_code : 0;
      std::vector<std::uint8_t> frame = make_status_frame(id, error, {});
      if (config_.corrupt_checksum_ids.count(id) != 0) {
        frame.back() = static_cast<std::uint8_t>(frame.back() ^ 0x5A);
      }
      out.insert(out.end(), frame.begin(), frame.end());
    }
    return out;
  }

  std::vector<std::uint8_t> build_sync_read_replies(const std::vector<std::uint8_t> & params)
  {
    const int address = params[0];
    const int length = params[1];
    std::vector<std::uint8_t> out;
    if (length <= 0 || address + length > 256) {
      record_violation("SYNC_READ range exceeds register space");
      return out;
    }
    for (std::size_t i = 2; i < params.size(); ++i) {
      const int id = params[i];
      if (config_.silent_ids.count(id) != 0) {
        continue;
      }
      std::vector<std::uint8_t> data;
      {
        std::lock_guard<std::mutex> lock(mutex_);
        const auto it = memory_.find(id);
        if (it == memory_.end()) {
          continue;
        }
        data.assign(
          it->second.begin() + address,
          it->second.begin() + address + length);
      }
      const std::uint8_t error = config_.error_ids.count(id) != 0 ? config_.error_code : 0;
      std::vector<std::uint8_t> frame = make_status_frame(id, error, data);
      if (config_.corrupt_checksum_ids.count(id) != 0) {
        frame.back() = static_cast<std::uint8_t>(frame.back() ^ 0x5A);
      }
      out.insert(out.end(), frame.begin(), frame.end());
    }
    return out;
  }

  std::vector<std::uint8_t> build_individual_write_reply(int id) const
  {
    if (config_.silent_ids.count(id) != 0 || config_.servo_ids.end() ==
      std::find(config_.servo_ids.begin(), config_.servo_ids.end(), id))
    {
      return {};
    }
    const std::uint8_t error = config_.error_ids.count(id) != 0 ? config_.error_code : 0;
    std::vector<std::uint8_t> frame = make_status_frame(id, error, {});
    if (config_.corrupt_checksum_ids.count(id) != 0) {
      frame.back() = static_cast<std::uint8_t>(frame.back() ^ 0x5A);
    }
    return frame;
  }

  void apply_write(int id, std::uint8_t address, const std::vector<std::uint8_t> & data, bool sync)
  {
    const bool out_of_whitelist =
      address < 0x28 || data.empty() ||
      static_cast<unsigned int>(address) + static_cast<unsigned int>(data.size()) - 1u > 0x2Fu;
    {
      std::lock_guard<std::mutex> lock(mutex_);
      WriteRecord record;
      record.sync = sync;
      record.id = id;
      record.address = address;
      record.data = data;
      writes_.push_back(record);
      if (out_of_whitelist) {
        violations_.push_back(
          std::string("WRITE to non-whitelisted/EEPROM range: addr=") + hex_byte(address) +
          " len=" + std::to_string(data.size()));
      }
      const auto it = memory_.find(id);
      if (it != memory_.end() && static_cast<unsigned int>(address) + data.size() <= 256u) {
        for (std::size_t i = 0; i < data.size(); ++i) {
          it->second[address + i] = data[i];
        }
      }
    }
  }

  void apply_sync_write(const std::vector<std::uint8_t> & params)
  {
    if (params.size() < 5) {
      record_violation("SYNC_WRITE frame too short raw=[" + hex_dump(params) + "]");
      return;
    }
    const std::uint8_t address = params[0];
    const int length = params[1];
    if (length <= 0) {
      record_violation("SYNC_WRITE length 0");
      return;
    }
    const std::size_t per_servo = 1u + static_cast<std::size_t>(length);
    if ((params.size() - 2u) % per_servo != 0) {
      record_violation("SYNC_WRITE payload count does not match length");
      return;
    }
    for (std::size_t offset = 2; offset + per_servo <= params.size(); offset += per_servo) {
      const int id = params[offset];
      const std::vector<std::uint8_t> data(
        params.begin() + static_cast<std::ptrdiff_t>(offset + 1),
        params.begin() + static_cast<std::ptrdiff_t>(offset + per_servo));
      apply_write(id, address, data, true);
    }
  }

  void write_all_raw(const std::vector<std::uint8_t> & bytes)
  {
    std::size_t offset = 0;
    while (offset < bytes.size()) {
      const ssize_t n = ::write(master_fd_, bytes.data() + offset, bytes.size() - offset);
      if (n > 0) {
        offset += static_cast<std::size_t>(n);
        continue;
      }
      if (n < 0 && errno == EINTR) {
        continue;
      }
      if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
        struct pollfd pfd;
        pfd.fd = master_fd_;
        pfd.events = POLLOUT;
        pfd.revents = 0;
        if (::poll(&pfd, 1, 50) == 0) {
          return;
        }
        continue;
      }
      return;
    }
  }

  void write_wire(const std::vector<std::uint8_t> & bytes)
  {
    if (bytes.empty()) {
      return;
    }
    const std::size_t chunk = config_.reply_chunk_size > 0 ?
      static_cast<std::size_t>(config_.reply_chunk_size) : bytes.size();
    for (std::size_t offset = 0; offset < bytes.size(); offset += chunk) {
      const std::size_t length = std::min(chunk, bytes.size() - offset);
      write_all_raw(
        std::vector<std::uint8_t>(
          bytes.begin() + static_cast<std::ptrdiff_t>(offset),
          bytes.begin() + static_cast<std::ptrdiff_t>(offset + length)));
      if (config_.reply_chunk_delay_ms > 0 && offset + chunk < bytes.size() && !stop_.load()) {
        std::this_thread::sleep_for(milliseconds(config_.reply_chunk_delay_ms));
      }
    }
  }

  void record_unexpected(std::uint8_t byte)
  {
    std::lock_guard<std::mutex> lock(mutex_);
    unexpected_bytes_.push_back(byte);
  }

  void record_violation(const std::string & text)
  {
    std::lock_guard<std::mutex> lock(mutex_);
    violations_.push_back(text);
  }

  EmulatorConfig config_;
  int master_fd_ = -1;
  int slave_fd_ = -1;
  std::string slave_path_;
  std::atomic<bool> stop_{false};
  std::thread thread_;
  mutable std::mutex mutex_;
  std::map<int, std::vector<std::uint8_t>> memory_;
  std::vector<ObservedFrame> frames_;
  std::vector<std::string> events_;
  std::vector<WriteRecord> writes_;
  std::vector<std::string> violations_;
  std::vector<std::uint8_t> unexpected_bytes_;
  std::size_t flush_events_ = 0;
  std::size_t bad_request_checksums_ = 0;
};

// ---------------------------------------------------------------------------
// Helpers.
// ---------------------------------------------------------------------------

real_bring_up::FollowerBusOptions make_options(const PtyEmulator & emulator)
{
  real_bring_up::FollowerBusOptions options;
  options.port = emulator.slave_path();
  options.baud_rate = 1000000;
  options.expected_ids = {1, 2, 3, 4, 5, 6};
  options.flush_delay_ms = 2;
  options.response_timeout_ms = 80;
  options.discovery_timeout_ms = 150;
  return options;
}

// Wait until `expected_requests` request + flush pairs were observed and assert
// the wire only carried well-formed frames followed by 0x00 flush bytes.
void check_wire(const PtyEmulator & emulator, std::size_t expected_requests)
{
  ASSERT_TRUE(emulator.wait_for_flushes(expected_requests, milliseconds(3000)))
    << "expected " << expected_requests << " flush bytes, got " << emulator.flush_count();
  const auto frames = emulator.frames();
  EXPECT_EQ(frames.size(), expected_requests);
  EXPECT_EQ(emulator.flush_count(), expected_requests);
  const auto violations = emulator.violations();
  EXPECT_TRUE(violations.empty()) << (violations.empty() ? "" : violations.front());
  const auto unexpected = emulator.unexpected_bytes();
  EXPECT_TRUE(unexpected.empty()) << "non-frame bytes on wire: " << hex_dump(unexpected);
  EXPECT_EQ(emulator.bad_request_checksums(), 0u);
  const auto events = emulator.events();
  ASSERT_EQ(events.size(), expected_requests * 2u);
  for (std::size_t i = 0; i < events.size(); ++i) {
    EXPECT_EQ(events[i], (i % 2u == 0u) ? "request" : "flush") << "event index " << i;
  }
}

void expect_all_writes_in_whitelist(const PtyEmulator & emulator)
{
  for (const auto & w : emulator.writes()) {
    EXPECT_GE(static_cast<int>(w.address), 0x28);
    EXPECT_LE(
      static_cast<int>(w.address) + static_cast<int>(w.data.size()) - 1, 0x2F)
      << "write to " << hex_byte(w.address) << " len " << w.data.size();
  }
  EXPECT_TRUE(emulator.violations().empty())
    << (emulator.violations().empty() ? "" : emulator.violations().front());
}

int count_open_fds_to(const std::string & path)
{
  int count = 0;
  DIR * dir = ::opendir("/proc/self/fd");
  if (dir == nullptr) {
    return -1;
  }
  while (struct dirent * entry = ::readdir(dir)) {
    if (entry->d_name[0] == '.') {
      continue;
    }
    const std::string fd_path = std::string("/proc/self/fd/") + entry->d_name;
    char link[512];
    const ssize_t n = ::readlink(fd_path.c_str(), link, sizeof(link) - 1);
    if (n <= 0) {
      continue;
    }
    link[n] = '\0';
    if (path == link) {
      ++count;
    }
  }
  ::closedir(dir);
  return count;
}

const std::vector<int> kIds{1, 2, 3, 4, 5, 6};

}  // namespace

// ---------------------------------------------------------------------------
// 1. Full protocol sequence with CH343 flush gating, including sync_write
//    immediately followed by sync_read (the bridge's real usage pattern).
// ---------------------------------------------------------------------------
TEST(FollowerBusTest, FullProtocolSequenceCh343)
{
  EmulatorConfig config;
  config.ch343_mode = true;
  PtyEmulator emulator(config);

  real_bring_up::FollowerBus bus(make_options(emulator));
  std::string error;
  ASSERT_TRUE(bus.open(error)) << error;

  std::vector<int> ids;
  ASSERT_TRUE(bus.discover(ids, error)) << error;
  EXPECT_EQ(ids, kIds);

  std::vector<std::vector<std::uint8_t>> fw;
  ASSERT_TRUE(bus.sync_read(kIds, 0x00, 1, fw, error)) << error;
  ASSERT_EQ(fw.size(), 6u);
  for (const auto & p : fw) {
    EXPECT_EQ(p, (std::vector<std::uint8_t>{3}));
  }

  std::vector<std::vector<std::uint8_t>> limits;
  ASSERT_TRUE(bus.sync_read(kIds, 0x09, 4, limits, error)) << error;
  ASSERT_EQ(limits.size(), 6u);
  for (std::size_t i = 0; i < kIds.size(); ++i) {
    EXPECT_EQ(limits[i], expected_minmax(kIds[i])) << "min/max id " << kIds[i];
  }

  std::vector<std::vector<std::uint8_t>> corr;
  ASSERT_TRUE(bus.sync_read(kIds, 0x1F, 2, corr, error)) << error;
  ASSERT_EQ(corr.size(), 6u);
  for (std::size_t i = 0; i < kIds.size(); ++i) {
    EXPECT_EQ(corr[i], expected_correction(kIds[i])) << "correction id " << kIds[i];
  }

  ASSERT_TRUE(bus.write_u8(3, 0x28, 1, error)) << error;

  // Node pattern: sync_write the 7-byte motion block, then immediately read it back.
  const auto motion = make_motion_payloads(kIds);
  ASSERT_TRUE(bus.sync_write(kIds, 0x29, motion, error)) << error;

  std::vector<std::vector<std::uint8_t>> readback;
  ASSERT_TRUE(bus.sync_read(kIds, 0x29, 7, readback, error)) << error;
  EXPECT_EQ(readback, motion);

  std::vector<std::vector<std::uint8_t>> torque;
  ASSERT_TRUE(bus.sync_read(kIds, 0x28, 1, torque, error)) << error;
  ASSERT_EQ(torque.size(), 6u);
  EXPECT_EQ(torque[0], (std::vector<std::uint8_t>{0}));
  EXPECT_EQ(torque[1], (std::vector<std::uint8_t>{0}));
  EXPECT_EQ(torque[2], (std::vector<std::uint8_t>{1}));
  EXPECT_EQ(torque[3], (std::vector<std::uint8_t>{0}));
  EXPECT_EQ(torque[4], (std::vector<std::uint8_t>{0}));
  EXPECT_EQ(torque[5], (std::vector<std::uint8_t>{0}));

  check_wire(emulator, 8);
  const auto frames = emulator.frames();
  ASSERT_EQ(frames.size(), 8u);
  EXPECT_EQ(frames[0].raw, make_ping_request());
  EXPECT_EQ(frames[1].raw, make_sync_read_request(kIds, 0x00, 1));
  EXPECT_EQ(frames[2].raw, make_sync_read_request(kIds, 0x09, 4));
  EXPECT_EQ(frames[3].raw, make_sync_read_request(kIds, 0x1F, 2));
  EXPECT_EQ(frames[4].raw, make_write_request(3, 0x28, 1));
  EXPECT_EQ(frames[5].raw, make_sync_write_request(kIds, 0x29, motion));
  EXPECT_EQ(frames[6].raw, make_sync_read_request(kIds, 0x29, 7));
  EXPECT_EQ(frames[7].raw, make_sync_read_request(kIds, 0x28, 1));

  // Emulated servo state reflects exactly the commanded bytes.
  for (std::size_t i = 0; i < kIds.size(); ++i) {
    EXPECT_EQ(emulator.regs(kIds[i], 0x29, 7), motion[i]) << "motion block id " << kIds[i];
  }
  EXPECT_EQ(emulator.reg(1, 0x28), 0);
  EXPECT_EQ(emulator.reg(3, 0x28), 1);
  EXPECT_EQ(emulator.reg(6, 0x28), 0);

  // EEPROM/settings registers outside the whitelisted motion block were not
  // modified by any command.
  for (const int id : kIds) {
    const std::vector<std::uint8_t> expected = build_memory(test_servo_init(id));
    EXPECT_EQ(
      emulator.regs(id, 0x00, 0x28),
      std::vector<std::uint8_t>(expected.begin(), expected.begin() + 0x28))
      << "EEPROM/settings 0x00..0x27 changed for id " << id;
    EXPECT_EQ(
      emulator.regs(id, 0x30, 0x30),
      std::vector<std::uint8_t>(expected.begin() + 0x30, expected.begin() + 0x60))
      << "settings 0x30..0x5F changed for id " << id;
  }

  // Write log: exactly one single-byte torque write (0x28) and six sync writes (0x29).
  const auto writes = emulator.writes();
  ASSERT_EQ(writes.size(), 7u);
  EXPECT_FALSE(writes[0].sync);
  EXPECT_EQ(writes[0].id, 3);
  EXPECT_EQ(writes[0].address, 0x28);
  EXPECT_EQ(writes[0].data, (std::vector<std::uint8_t>{1}));
  for (std::size_t i = 0; i < kIds.size(); ++i) {
    EXPECT_TRUE(writes[1 + i].sync);
    EXPECT_EQ(writes[1 + i].id, kIds[i]);
    EXPECT_EQ(writes[1 + i].address, 0x29);
    EXPECT_EQ(writes[1 + i].data, motion[i]);
  }
  expect_all_writes_in_whitelist(emulator);
}

// ---------------------------------------------------------------------------
// 1b. Preflight register reads used by follower_bridge: firmware (0x00 len 2),
//     responseStatusLevel (0x08 len 1), settings block (0x09 len 25), control
//     block (0x28 len 27), motion settings (0x52 len 4), plus subset/order.
// ---------------------------------------------------------------------------
TEST(FollowerBusTest, PreflightRegisterReads)
{
  EmulatorConfig config;
  config.ch343_mode = true;
  PtyEmulator emulator(config);

  real_bring_up::FollowerBus bus(make_options(emulator));
  std::string error;
  ASSERT_TRUE(bus.open(error)) << error;

  // firmwareMajor + firmwareMinor (0x00, len 2).
  std::vector<std::vector<std::uint8_t>> firmware;
  ASSERT_TRUE(bus.sync_read(kIds, 0x00, 2, firmware, error)) << error;
  ASSERT_EQ(firmware.size(), 6u);
  for (std::size_t i = 0; i < kIds.size(); ++i) {
    EXPECT_EQ(firmware[i], (std::vector<std::uint8_t>{3, 10})) << "firmware id " << kIds[i];
  }

  // responseStatusLevel (0x08, len 1).
  std::vector<std::vector<std::uint8_t>> status_level;
  ASSERT_TRUE(bus.sync_read(kIds, 0x08, 1, status_level, error)) << error;
  ASSERT_EQ(status_level.size(), 6u);
  for (const auto & payload : status_level) {
    EXPECT_EQ(payload, (std::vector<std::uint8_t>{1}));
  }

  // Settings block 0x09..0x21 (len 25).
  std::vector<std::vector<std::uint8_t>> settings;
  ASSERT_TRUE(bus.sync_read(kIds, 0x09, 25, settings, error)) << error;
  ASSERT_EQ(settings.size(), 6u);
  for (std::size_t i = 0; i < kIds.size(); ++i) {
    const int id = kIds[i];
    ASSERT_EQ(settings[i].size(), 25u) << "id " << id;
    EXPECT_EQ(settings[i], emulator.regs(id, 0x09, 25)) << "settings block id " << id;
    // min/max angle limits live at offset 0..3 of the block; positionCorrection
    // (0x1F, two's complement) at offset 22..23; operationMode (0x21) at 24.
    EXPECT_EQ(
      std::vector<std::uint8_t>(settings[i].begin(), settings[i].begin() + 4),
      expected_minmax(id)) << "min/max id " << id;
    EXPECT_EQ(
      std::vector<std::uint8_t>(settings[i].begin() + 22, settings[i].begin() + 24),
      expected_correction(id)) << "positionCorrection id " << id;
    EXPECT_EQ(static_cast<int>(settings[i][24]), 0) << "operationMode id " << id;
  }

  // Control block 0x28..0x42 (len 27): torqueEnable, acceleration,
  // targetPosition, goalPWM, goalVelocity, lock, presentPosition,
  // asyncWritePending, servoStatus, moving.
  std::vector<std::vector<std::uint8_t>> control;
  ASSERT_TRUE(bus.sync_read(kIds, 0x28, 27, control, error)) << error;
  ASSERT_EQ(control.size(), 6u);
  for (std::size_t i = 0; i < kIds.size(); ++i) {
    const int id = kIds[i];
    const ServoInit init = test_servo_init(id);
    ASSERT_EQ(control[i].size(), 27u) << "id " << id;
    EXPECT_EQ(control[i], emulator.regs(id, 0x28, 27)) << "control block id " << id;
    EXPECT_EQ(static_cast<int>(control[i][0]), 0) << "torqueEnable id " << id;
    EXPECT_EQ(
      std::vector<std::uint8_t>(control[i].begin() + 16, control[i].begin() + 18),
      u16le(init.present_position)) << "presentPosition id " << id;
    EXPECT_EQ(static_cast<int>(control[i][24]), 0) << "asyncWritePending id " << id;
    EXPECT_EQ(static_cast<int>(control[i][25]), 0) << "servoStatus id " << id;
    EXPECT_EQ(static_cast<int>(control[i][26]), 0) << "moving id " << id;
  }

  // Motion settings 0x52..0x55 (len 4): motionRateScale, minimumVelocity,
  // maximumVelocity, maximumAcceleration.
  std::vector<std::vector<std::uint8_t>> motion_settings;
  ASSERT_TRUE(bus.sync_read(kIds, 0x52, 4, motion_settings, error)) << error;
  ASSERT_EQ(motion_settings.size(), 6u);
  for (std::size_t i = 0; i < kIds.size(); ++i) {
    const int id = kIds[i];
    const ServoInit init = test_servo_init(id);
    ASSERT_EQ(motion_settings[i].size(), 4u) << "id " << id;
    EXPECT_EQ(
      motion_settings[i],
      (std::vector<std::uint8_t>{
        init.motion_rate_scale, init.minimum_velocity, init.maximum_velocity,
        init.maximum_acceleration})) << "motion settings id " << id;
    EXPECT_EQ(motion_settings[i], emulator.regs(id, 0x52, 4));
  }

  // Subset read preserves the requested ID order in the returned payloads.
  std::vector<std::vector<std::uint8_t>> subset;
  ASSERT_TRUE(bus.sync_read({5, 2}, 0x00, 2, subset, error)) << error;
  ASSERT_EQ(subset.size(), 2u);
  EXPECT_EQ(subset[0], (std::vector<std::uint8_t>{3, 10}));
  EXPECT_EQ(subset[1], (std::vector<std::uint8_t>{3, 10}));

  // Exact request frames on the wire; reads only, no writes, one flush each.
  check_wire(emulator, 6);
  const auto frames = emulator.frames();
  ASSERT_EQ(frames.size(), 6u);
  EXPECT_EQ(frames[0].raw, make_sync_read_request(kIds, 0x00, 2));
  EXPECT_EQ(frames[1].raw, make_sync_read_request(kIds, 0x08, 1));
  EXPECT_EQ(frames[2].raw, make_sync_read_request(kIds, 0x09, 25));
  EXPECT_EQ(frames[3].raw, make_sync_read_request(kIds, 0x28, 27));
  EXPECT_EQ(frames[4].raw, make_sync_read_request(kIds, 0x52, 4));
  EXPECT_EQ(frames[5].raw, make_sync_read_request({5, 2}, 0x00, 2));
  for (const auto & frame : frames) {
    EXPECT_EQ(static_cast<int>(frame.instruction), 0x82);
    EXPECT_EQ(static_cast<int>(frame.id), 0xFE);
  }
  EXPECT_TRUE(emulator.writes().empty());
}

// ---------------------------------------------------------------------------
// 2. Write whitelist: EEPROM/settings and out-of-range writes are refused
//    locally, emit no frame/flush byte, and no forbidden instruction appears.
// ---------------------------------------------------------------------------
TEST(FollowerBusTest, WhitelistRejectsNonWhitelistedWritesWithoutTraffic)
{
  EmulatorConfig config;
  config.ch343_mode = true;
  PtyEmulator emulator(config);

  real_bring_up::FollowerBus bus(make_options(emulator));
  std::string error;
  ASSERT_TRUE(bus.open(error)) << error;

  std::vector<std::vector<std::uint8_t>> untouched{{0xAA, 0xBB}};

  // --- write_u8: only torqueEnable 0x28 is allowed. -------------------------
  const std::vector<std::uint8_t> bad_write_u8 = {
    0x00, 0x09, 0x0B, 0x12, 0x1E, 0x1F, 0x21, 0x27, 0x29, 0x2A, 0x2F, 0x30, 0x37, 0x38, 0x52, 0xFF};
  for (const std::uint8_t address : bad_write_u8) {
    error.clear();
    EXPECT_FALSE(bus.write_u8(1, address, 0xAB, error)) << "addr " << hex_byte(address);
    EXPECT_FALSE(error.empty());
    EXPECT_NE(error.find("whitelist"), std::string::npos) << error;
    EXPECT_NE(error.find(hex_byte(address)), std::string::npos) << error;
  }

  // Invalid servo IDs for write_u8.
  for (const int bad_id : {0, -1, 254, 255}) {
    error.clear();
    EXPECT_FALSE(bus.write_u8(bad_id, 0x28, 1, error));
    EXPECT_NE(error.find("invalid servo ID"), std::string::npos) << error;
  }

  // --- sync_write: range must lie fully inside [0x28, 0x2F]. ----------------
  auto payload_of_len = [](std::size_t len) {
      std::vector<std::vector<std::uint8_t>> p(6, std::vector<std::uint8_t>(len, 0x5A));
      return p;
    };
  const std::vector<std::uint8_t> bad_starts = {
    0x00, 0x09, 0x0B, 0x12, 0x1E, 0x1F, 0x21, 0x27, 0x30, 0x37, 0x38, 0x52, 0xFF};
  for (const std::uint8_t address : bad_starts) {
    for (const std::size_t len : {1u, 2u, 7u}) {
      error.clear();
      EXPECT_FALSE(bus.sync_write(kIds, address, payload_of_len(len), error))
        << "addr " << hex_byte(address) << " len " << len;
      EXPECT_FALSE(error.empty());
      EXPECT_NE(error.find("whitelist"), std::string::npos) << error;
    }
  }
  // Ranges that start inside the whitelist but cross its upper/lower boundary.
  struct BadRange
  {
    std::uint8_t address;
    std::size_t len;
  };
  for (const BadRange range : {
      BadRange{0x2A, 7}, BadRange{0x28, 9}, BadRange{0x2E, 3}, BadRange{0x2F, 2},
      BadRange{0x27, 2}, BadRange{0x26, 4}})
  {
    error.clear();
    EXPECT_FALSE(bus.sync_write(kIds, range.address, payload_of_len(range.len), error))
      << "addr " << hex_byte(range.address) << " len " << range.len;
    EXPECT_NE(error.find("whitelist"), std::string::npos) << error;
  }

  // Malformed sync_write arguments.
  error.clear();
  EXPECT_FALSE(bus.sync_write({}, 0x29, {}, error));
  EXPECT_NE(error.find("empty"), std::string::npos) << error;
  {
    auto five = payload_of_len(7);
    five.resize(5);
    error.clear();
    EXPECT_FALSE(bus.sync_write(kIds, 0x29, five, error));
    EXPECT_NE(error.find("count"), std::string::npos) << error;
  }
  {
    auto uneven = payload_of_len(7);
    uneven[3].resize(6);
    error.clear();
    EXPECT_FALSE(bus.sync_write(kIds, 0x29, uneven, error));
    EXPECT_NE(error.find("same length"), std::string::npos) << error;
  }
  {
    std::vector<std::vector<std::uint8_t>> empty_payloads(6);
    error.clear();
    EXPECT_FALSE(bus.sync_write(kIds, 0x29, empty_payloads, error));
    EXPECT_NE(error.find("payload length"), std::string::npos) << error;
  }
  {
    std::vector<int> dup_ids{1, 2, 2, 3, 4, 5};
    error.clear();
    EXPECT_FALSE(bus.sync_write(dup_ids, 0x29, payload_of_len(7), error));
    EXPECT_NE(error.find("duplicate"), std::string::npos) << error;
  }
  {
    std::vector<int> bad_ids{0, 2, 3, 4, 5, 6};
    error.clear();
    EXPECT_FALSE(bus.sync_write(bad_ids, 0x29, payload_of_len(7), error));
    EXPECT_NE(error.find("invalid servo ID"), std::string::npos) << error;
  }
  {
    // 60 IDs * (1 + 7) + 4 = 484 > 255 -> frame too large, must be refused.
    std::vector<int> many_ids;
    for (int id = 1; id <= 60; ++id) {
      many_ids.push_back(id);
    }
    std::vector<std::vector<std::uint8_t>> many_payloads(60, std::vector<std::uint8_t>(7, 0x11));
    error.clear();
    EXPECT_FALSE(bus.sync_write(many_ids, 0x29, many_payloads, error));
    EXPECT_NE(error.find("too large"), std::string::npos) << error;
  }

  // --- sync_read argument validation (reads may target any register). ------
  error.clear();
  EXPECT_FALSE(bus.sync_read({}, 0x1F, 2, untouched, error));
  EXPECT_NE(error.find("empty"), std::string::npos) << error;
  EXPECT_EQ(untouched, (std::vector<std::vector<std::uint8_t>>{{0xAA, 0xBB}}));
  error.clear();
  EXPECT_FALSE(bus.sync_read(kIds, 0x1F, 0, untouched, error));
  EXPECT_NE(error.find("length"), std::string::npos) << error;
  error.clear();
  EXPECT_FALSE(bus.sync_read(kIds, 0x1F, 251, untouched, error));
  EXPECT_NE(error.find("length"), std::string::npos) << error;
  error.clear();
  EXPECT_FALSE(bus.sync_read(kIds, 0xFF, 2, untouched, error));
  EXPECT_NE(error.find("register space"), std::string::npos) << error;
  error.clear();
  EXPECT_FALSE(bus.sync_read(kIds, 0x80, 200, untouched, error));
  EXPECT_NE(error.find("register space"), std::string::npos) << error;
  {
    std::vector<int> dup_ids{1, 2, 2, 3, 4, 5};
    error.clear();
    EXPECT_FALSE(bus.sync_read(dup_ids, 0x1F, 2, untouched, error));
    EXPECT_NE(error.find("duplicate"), std::string::npos) << error;
  }
  {
    std::vector<int> too_many;
    for (int id = 1; id <= 252; ++id) {
      too_many.push_back(id);
    }
    error.clear();
    EXPECT_FALSE(bus.sync_read(too_many, 0x1F, 2, untouched, error));
    EXPECT_NE(error.find("too many"), std::string::npos) << error;
  }
  {
    std::vector<int> bad_ids{0, 1};
    error.clear();
    EXPECT_FALSE(bus.sync_read(bad_ids, 0x1F, 2, untouched, error));
    EXPECT_NE(error.find("invalid servo ID"), std::string::npos) << error;
    bad_ids = {1, 254};
    error.clear();
    EXPECT_FALSE(bus.sync_read(bad_ids, 0x1F, 2, untouched, error));
    EXPECT_NE(error.find("invalid servo ID"), std::string::npos) << error;
  }
  EXPECT_EQ(untouched, (std::vector<std::vector<std::uint8_t>>{{0xAA, 0xBB}}));

  // Nothing above may have reached the wire.
  std::this_thread::sleep_for(milliseconds(40));
  EXPECT_TRUE(emulator.frames().empty());
  EXPECT_EQ(emulator.flush_count(), 0u);
  EXPECT_TRUE(emulator.writes().empty());
  EXPECT_TRUE(emulator.unexpected_bytes().empty());
  EXPECT_TRUE(emulator.violations().empty());
  for (const int id : kIds) {
    EXPECT_EQ(emulator.regs(id, 0x09, 4), expected_minmax(id));
    EXPECT_EQ(emulator.regs(id, 0x1F, 2), expected_correction(id));
  }

  // Valid boundary writes still work, including the full 0x28..0x2F block and
  // the single top byte 0x2F.
  const auto full_block = make_full_control_payloads(kIds);  // 8 bytes at 0x28
  ASSERT_TRUE(bus.sync_write(kIds, 0x28, full_block, error)) << error;
  std::vector<std::vector<std::uint8_t>> top_byte(6, std::vector<std::uint8_t>{0x7E});
  ASSERT_TRUE(bus.sync_write(kIds, 0x2F, top_byte, error)) << error;
  ASSERT_TRUE(bus.write_u8(1, 0x28, 0, error)) << error;

  check_wire(emulator, 3);
  const auto frames = emulator.frames();
  ASSERT_EQ(frames.size(), 3u);
  EXPECT_EQ(frames[0].raw, make_sync_write_request(kIds, 0x28, full_block));
  EXPECT_EQ(frames[1].raw, make_sync_write_request(kIds, 0x2F, top_byte));
  EXPECT_EQ(frames[2].raw, make_write_request(1, 0x28, 0));

  for (std::size_t i = 0; i < kIds.size(); ++i) {
    // torqueEnable: ID 1 was explicitly turned off afterwards; the others keep
    // the value 1 written by the 8-byte sync_write.
    EXPECT_EQ(emulator.reg(kIds[i], 0x28), kIds[i] == 1 ? 0 : 1) << "id " << kIds[i];
    // The follow-up 1-byte sync_write to 0x2F overwrites the top byte of the
    // 8-byte block, so compare 0x29..0x2E, then the 0x2F byte separately.
    EXPECT_EQ(
      emulator.regs(kIds[i], 0x29, 6),
      std::vector<std::uint8_t>(full_block[i].begin() + 1, full_block[i].begin() + 7))
      << "id " << kIds[i];
    EXPECT_EQ(emulator.reg(kIds[i], 0x2F), 0x7E);
  }
  EXPECT_EQ(emulator.reg(1, 0x28), 0);       // torque-off override for ID 1
  EXPECT_EQ(emulator.reg(2, 0x28), 1);
  expect_all_writes_in_whitelist(emulator);
}

// ---------------------------------------------------------------------------
// 3. Missing servo, silent servo, error byte and checksum errors.
// ---------------------------------------------------------------------------
TEST(FollowerBusTest, MissingSilentErrorAndBadChecksumReplies)
{
  {
    // Missing ID 6 and silent ID 3; no error-byte servos in this scenario.
    EmulatorConfig config;
    config.servo_ids = {1, 2, 3, 4, 5};  // ID 6 absent
    config.silent_ids = {3};
    config.ch343_mode = true;
    PtyEmulator emulator(config);

    real_bring_up::FollowerBusOptions options = make_options(emulator);
    options.discovery_timeout_ms = 70;
    options.response_timeout_ms = 40;
    real_bring_up::FollowerBus bus(options);
    std::string error;
    ASSERT_TRUE(bus.open(error)) << error;

    // Discovery: IDs 3 and 6 do not answer; IDs 1, 2, 4, 5 do.
    std::vector<int> ids{42};
    error.clear();
    const auto t0 = Clock::now();
    EXPECT_FALSE(bus.discover(ids, error));
    const auto elapsed = std::chrono::duration_cast<milliseconds>(Clock::now() - t0).count();
    EXPECT_EQ(ids, (std::vector<int>{42}));
    EXPECT_NE(error.find("PING"), std::string::npos) << error;
    EXPECT_NE(error.find("timed out"), std::string::npos) << error;
    EXPECT_NE(error.find("[3, 6]"), std::string::npos) << error;
    EXPECT_GE(elapsed, 45);
    EXPECT_LT(elapsed, 2000);

    // SYNC_READ with silent ID 3 and absent ID 6; both missing IDs are named.
    std::vector<std::vector<std::uint8_t>> out{{0xAA, 0xBB}};
    error.clear();
    EXPECT_FALSE(bus.sync_read({1, 3, 4, 5, 6}, 0x29, 7, out, error));
    EXPECT_EQ(out, (std::vector<std::vector<std::uint8_t>>{{0xAA, 0xBB}}));
    EXPECT_NE(error.find("SYNC_READ"), std::string::npos) << error;
    EXPECT_NE(error.find("timed out"), std::string::npos) << error;
    EXPECT_NE(error.find("[3, 6]"), std::string::npos) << error;

    // write_u8 to silent ID 3: timeout, message identifies the servo.
    error.clear();
    const auto t2 = Clock::now();
    EXPECT_FALSE(bus.write_u8(3, 0x28, 1, error));
    const auto elapsed3 = std::chrono::duration_cast<milliseconds>(Clock::now() - t2).count();
    EXPECT_NE(error.find("WRITE"), std::string::npos) << error;
    EXPECT_NE(error.find("timed out"), std::string::npos) << error;
    EXPECT_NE(error.find("[3]"), std::string::npos) << error;
    EXPECT_GE(elapsed3, 25);
    EXPECT_LT(elapsed3, 2000);

    // write_u8 to healthy ID 4 succeeds.
    error.clear();
    EXPECT_TRUE(bus.write_u8(4, 0x28, 1, error)) << error;

    // Requests: PING, SYNC_READ(1,3,4,5,6), WRITE(3), WRITE(4).
    check_wire(emulator, 4);
    const auto frames = emulator.frames();
    ASSERT_EQ(frames.size(), 4u);
    EXPECT_EQ(frames[0].raw, make_ping_request());
    EXPECT_EQ(frames[1].raw, make_sync_read_request({1, 3, 4, 5, 6}, 0x29, 7));
    EXPECT_EQ(frames[2].raw, make_write_request(3, 0x28, 1));
    EXPECT_EQ(frames[3].raw, make_write_request(4, 0x28, 1));
    expect_all_writes_in_whitelist(emulator);
  }

  {
    // Status error byte from servo 2: discovery / sync_read / write_u8 must
    // all fail fast and identify the servo and error code.
    EmulatorConfig config;
    config.error_ids = {2};
    config.error_code = 0x04;
    config.ch343_mode = true;
    PtyEmulator emulator(config);

    real_bring_up::FollowerBusOptions options = make_options(emulator);
    options.discovery_timeout_ms = 500;
    options.response_timeout_ms = 500;
    real_bring_up::FollowerBus bus(options);
    std::string error;
    ASSERT_TRUE(bus.open(error)) << error;

    std::vector<int> ids{42};
    error.clear();
    const auto t0 = Clock::now();
    EXPECT_FALSE(bus.discover(ids, error));
    const auto elapsed0 = std::chrono::duration_cast<milliseconds>(Clock::now() - t0).count();
    EXPECT_EQ(ids, (std::vector<int>{42}));
    EXPECT_NE(error.find("servo ID 2"), std::string::npos) << error;
    EXPECT_NE(error.find("0x04"), std::string::npos) << error;
    EXPECT_LT(elapsed0, 300);  // error reply fails fast, does not wait out 500 ms

    std::vector<std::vector<std::uint8_t>> out{{0xAA}};
    error.clear();
    const auto t1 = Clock::now();
    EXPECT_FALSE(bus.sync_read(kIds, 0x29, 7, out, error));
    const auto elapsed1 = std::chrono::duration_cast<milliseconds>(Clock::now() - t1).count();
    EXPECT_EQ(out, (std::vector<std::vector<std::uint8_t>>{{0xAA}}));
    EXPECT_NE(error.find("SYNC_READ"), std::string::npos) << error;
    EXPECT_NE(error.find("servo ID 2"), std::string::npos) << error;
    EXPECT_NE(error.find("0x04"), std::string::npos) << error;
    EXPECT_LT(elapsed1, 300);

    error.clear();
    const auto t2 = Clock::now();
    EXPECT_FALSE(bus.write_u8(2, 0x28, 1, error));
    const auto elapsed2 = std::chrono::duration_cast<milliseconds>(Clock::now() - t2).count();
    EXPECT_NE(error.find("WRITE"), std::string::npos) << error;
    EXPECT_NE(error.find("servo ID 2"), std::string::npos) << error;
    EXPECT_NE(error.find("0x04"), std::string::npos) << error;
    EXPECT_LT(elapsed2, 300);

    // Healthy servo still writable.
    error.clear();
    EXPECT_TRUE(bus.write_u8(1, 0x28, 1, error)) << error;

    // Requests: PING, SYNC_READ(1..6), WRITE(2), WRITE(1).
    check_wire(emulator, 4);
    const auto frames = emulator.frames();
    ASSERT_EQ(frames.size(), 4u);
    EXPECT_EQ(frames[0].raw, make_ping_request());
    EXPECT_EQ(frames[1].raw, make_sync_read_request(kIds, 0x29, 7));
    EXPECT_EQ(frames[2].raw, make_write_request(2, 0x28, 1));
    EXPECT_EQ(frames[3].raw, make_write_request(1, 0x28, 1));
    expect_all_writes_in_whitelist(emulator);
  }

  {
    // Bad checksum on replies: corrupted frames must be rejected, not accepted.
    EmulatorConfig config;
    config.corrupt_checksum_ids = {5};
    config.ch343_mode = true;
    PtyEmulator emulator(config);

    real_bring_up::FollowerBusOptions options = make_options(emulator);
    options.response_timeout_ms = 40;
    real_bring_up::FollowerBus bus(options);
    std::string error;
    ASSERT_TRUE(bus.open(error)) << error;

    std::vector<std::vector<std::uint8_t>> out{{0xAA}};
    error.clear();
    EXPECT_FALSE(bus.sync_read(kIds, 0x29, 7, out, error));
    EXPECT_EQ(out, (std::vector<std::vector<std::uint8_t>>{{0xAA}}));
    EXPECT_NE(error.find("timed out"), std::string::npos) << error;
    EXPECT_NE(error.find("[5]"), std::string::npos) << error;

    error.clear();
    EXPECT_FALSE(bus.write_u8(5, 0x28, 1, error));
    EXPECT_NE(error.find("timed out"), std::string::npos) << error;
    EXPECT_NE(error.find("[5]"), std::string::npos) << error;

    error.clear();
    EXPECT_TRUE(bus.write_u8(1, 0x28, 1, error)) << error;

    check_wire(emulator, 3);
    expect_all_writes_in_whitelist(emulator);
  }
}

// ---------------------------------------------------------------------------
// 4. Garbage prefix + partial/chunked status frames are tolerated.
// ---------------------------------------------------------------------------
TEST(FollowerBusTest, ToleratesGarbageAndPartialFrames)
{
  EmulatorConfig config;
  config.ch343_mode = true;
  // Stray 0x00, bogus FF FF header with bad checksum, broadcast-ID candidate
  // (FF FF FE 02 00 00), trailing bytes.  All must be discarded safely.
  config.garbage_prefix = {
    0x00, 0x55, 0xAA, 0xFF, 0xFF, 0x07, 0x04, 0x00, 0x11, 0x22, 0x33,
    0x00, 0xFF, 0xFF, 0xFE, 0x02, 0x00, 0x00, 0x13, 0x37, 0xFF, 0xAA};
  config.reply_chunk_size = 4;
  config.reply_chunk_delay_ms = 2;
  PtyEmulator emulator(config);

  real_bring_up::FollowerBusOptions options = make_options(emulator);
  options.response_timeout_ms = 250;
  real_bring_up::FollowerBus bus(options);
  std::string error;
  ASSERT_TRUE(bus.open(error)) << error;

  std::vector<std::vector<std::uint8_t>> out;
  ASSERT_TRUE(bus.sync_read(kIds, 0x29, 7, out, error)) << error;
  ASSERT_EQ(out.size(), 6u);
  for (std::size_t i = 0; i < kIds.size(); ++i) {
    EXPECT_EQ(out[i], expected_motion_block(kIds[i])) << "id " << kIds[i];
  }
  check_wire(emulator, 1);
  EXPECT_EQ(emulator.frames()[0].raw, make_sync_read_request(kIds, 0x29, 7));
}

// ---------------------------------------------------------------------------
// 5. Adapter that replies immediately (not CH343): driver still works and
//    still sends one 0x00 flush byte after every frame.
// ---------------------------------------------------------------------------
TEST(FollowerBusTest, ImmediateReplyAdapterMode)
{
  EmulatorConfig config;
  config.ch343_mode = false;
  PtyEmulator emulator(config);

  real_bring_up::FollowerBus bus(make_options(emulator));
  std::string error;
  ASSERT_TRUE(bus.open(error)) << error;

  std::vector<int> ids;
  ASSERT_TRUE(bus.discover(ids, error)) << error;
  EXPECT_EQ(ids, kIds);

  ASSERT_TRUE(bus.write_u8(2, 0x28, 1, error)) << error;

  std::vector<std::vector<std::uint8_t>> torque;
  ASSERT_TRUE(bus.sync_read(kIds, 0x28, 1, torque, error)) << error;
  ASSERT_EQ(torque.size(), 6u);
  EXPECT_EQ(torque[1], (std::vector<std::uint8_t>{1}));
  EXPECT_EQ(torque[0], (std::vector<std::uint8_t>{0}));

  const auto motion = make_motion_payloads(kIds);
  ASSERT_TRUE(bus.sync_write(kIds, 0x29, motion, error)) << error;

  std::vector<std::vector<std::uint8_t>> readback;
  ASSERT_TRUE(bus.sync_read(kIds, 0x29, 7, readback, error)) << error;
  EXPECT_EQ(readback, motion);

  check_wire(emulator, 5);
  const auto frames = emulator.frames();
  ASSERT_EQ(frames.size(), 5u);
  EXPECT_EQ(frames[0].raw, make_ping_request());
  EXPECT_EQ(frames[1].raw, make_write_request(2, 0x28, 1));
  EXPECT_EQ(frames[2].raw, make_sync_read_request(kIds, 0x28, 1));
  EXPECT_EQ(frames[3].raw, make_sync_write_request(kIds, 0x29, motion));
  EXPECT_EQ(frames[4].raw, make_sync_read_request(kIds, 0x29, 7));
  for (std::size_t i = 0; i < kIds.size(); ++i) {
    EXPECT_EQ(emulator.regs(kIds[i], 0x29, 7), motion[i]);
  }
  expect_all_writes_in_whitelist(emulator);
}

// ---------------------------------------------------------------------------
// 6. Stale input is cleared before a request.
// ---------------------------------------------------------------------------
TEST(FollowerBusTest, StaleInputDiscardedBeforeSyncRead)
{
  EmulatorConfig config;
  config.ch343_mode = true;
  PtyEmulator emulator(config);

  real_bring_up::FollowerBus bus(make_options(emulator));
  std::string error;
  ASSERT_TRUE(bus.open(error)) << error;

  std::vector<int> ids;
  ASSERT_TRUE(bus.discover(ids, error)) << error;

  // Late replies from a previous read carrying a decoy 7-byte payload (0xEE).
  std::vector<std::uint8_t> stale;
  for (const int id : kIds) {
    const std::vector<std::uint8_t> frame = make_status_frame(id, 0, std::vector<std::uint8_t>(7, 0xEE));
    stale.insert(stale.end(), frame.begin(), frame.end());
  }
  emulator.inject_raw(stale);
  std::this_thread::sleep_for(milliseconds(20));

  std::vector<std::vector<std::uint8_t>> out;
  ASSERT_TRUE(bus.sync_read(kIds, 0x29, 7, out, error)) << error;
  ASSERT_EQ(out.size(), 6u);
  for (std::size_t i = 0; i < kIds.size(); ++i) {
    EXPECT_EQ(out[i], expected_motion_block(kIds[i]));
    EXPECT_EQ(std::find(out[i].begin(), out[i].end(), 0xEE), out[i].end());
  }
  check_wire(emulator, 2);
}

// ---------------------------------------------------------------------------
// 7. Open/termios/no-bus-IO, failure modes, close/reopen/destructor.
// ---------------------------------------------------------------------------
TEST(FollowerBusTest, OpenTermiosReopenAndFailures)
{
  {
    EmulatorConfig config;
    config.ch343_mode = true;
    PtyEmulator emulator(config);
    const std::string & slave_path = emulator.slave_path();
    ASSERT_EQ(count_open_fds_to(slave_path), 1);  // emulator's own slave fd

    real_bring_up::FollowerBusOptions options = make_options(emulator);
    options.response_timeout_ms = 60;
    real_bring_up::FollowerBus bus(options);
    std::string error;

    // Operations before open fail cleanly.
    EXPECT_FALSE(bus.is_open());
    std::vector<int> ids{42};
    std::vector<std::vector<std::uint8_t>> out{{0xAA}};
    EXPECT_FALSE(bus.discover(ids, error));
    EXPECT_NE(error.find("not open"), std::string::npos) << error;
    error.clear();
    EXPECT_FALSE(bus.sync_read(kIds, 0x1F, 2, out, error));
    EXPECT_NE(error.find("not open"), std::string::npos) << error;
    error.clear();
    EXPECT_FALSE(bus.write_u8(1, 0x28, 1, error));
    EXPECT_NE(error.find("not open"), std::string::npos) << error;
    error.clear();
    EXPECT_FALSE(bus.sync_write(kIds, 0x29, make_motion_payloads(kIds), error));
    EXPECT_NE(error.find("not open"), std::string::npos) << error;
    EXPECT_EQ(ids, (std::vector<int>{42}));
    EXPECT_EQ(out, (std::vector<std::vector<std::uint8_t>>{{0xAA}}));

    ASSERT_TRUE(bus.open(error)) << error;
    EXPECT_TRUE(bus.is_open());
    EXPECT_EQ(count_open_fds_to(slave_path), 2);

    // open() must not emit anything.
    std::this_thread::sleep_for(milliseconds(30));
    EXPECT_TRUE(emulator.frames().empty());
    EXPECT_EQ(emulator.flush_count(), 0u);
    EXPECT_TRUE(emulator.unexpected_bytes().empty());

    // Raw 8N1 / no flow control / no echo or canonical mode / 1 Mbaud.
    struct termios tio;
    ASSERT_EQ(::tcgetattr(emulator.slave_fd(), &tio), 0);
    EXPECT_EQ(::cfgetispeed(&tio), B1000000);
    EXPECT_EQ(::cfgetospeed(&tio), B1000000);
    EXPECT_EQ(static_cast<int>(tio.c_cflag & CSIZE), static_cast<int>(CS8));
    EXPECT_EQ(static_cast<int>(tio.c_cflag & (PARENB | CSTOPB)), 0);
    EXPECT_NE(static_cast<int>(tio.c_cflag & CLOCAL), 0);
    EXPECT_NE(static_cast<int>(tio.c_cflag & CREAD), 0);
#ifdef CRTSCTS
    EXPECT_EQ(static_cast<int>(tio.c_cflag & CRTSCTS), 0);
#endif
    EXPECT_EQ(static_cast<int>(tio.c_iflag & (IXON | IXOFF | IXANY)), 0);
    EXPECT_EQ(
      static_cast<int>(tio.c_iflag & (ICRNL | INLCR | IGNCR | ISTRIP | INPCK | BRKINT | PARMRK)), 0);
    EXPECT_EQ(static_cast<int>(tio.c_oflag & OPOST), 0);
    EXPECT_EQ(static_cast<int>(tio.c_lflag & (ECHO | ECHONL | ICANON | ISIG | IEXTEN)), 0);
    EXPECT_EQ(static_cast<int>(tio.c_cc[VMIN]), 0);
    EXPECT_EQ(static_cast<int>(tio.c_cc[VTIME]), 0);

    // Reopen while open: old fd replaced, still exactly one driver fd.
    ASSERT_TRUE(bus.open(error)) << error;
    EXPECT_TRUE(bus.is_open());
    EXPECT_EQ(count_open_fds_to(slave_path), 2);
    ASSERT_TRUE(bus.discover(ids, error)) << error;
    EXPECT_EQ(ids, kIds);
    ASSERT_TRUE(bus.write_u8(1, 0x28, 1, error)) << error;

    bus.close();
    EXPECT_FALSE(bus.is_open());
    EXPECT_EQ(count_open_fds_to(slave_path), 1);
    bus.close();  // idempotent
    EXPECT_EQ(count_open_fds_to(slave_path), 1);
    error.clear();
    EXPECT_FALSE(bus.write_u8(1, 0x28, 0, error));
    EXPECT_NE(error.find("not open"), std::string::npos) << error;

    // Reopen after close and continue working.
    ASSERT_TRUE(bus.open(error)) << error;
    std::vector<std::vector<std::uint8_t>> torque;
    ASSERT_TRUE(bus.sync_read(kIds, 0x28, 1, torque, error)) << error;
    EXPECT_EQ(torque[0], (std::vector<std::uint8_t>{1}));  // state persisted in emulated servo
    EXPECT_EQ(count_open_fds_to(slave_path), 2);
  }
  // Emulator destructor not yet; bus destructor must have closed its fd.
  {
    EmulatorConfig config;
    config.ch343_mode = true;
    PtyEmulator emulator(config);
    const std::string & slave_path = emulator.slave_path();
    {
      real_bring_up::FollowerBus bus(make_options(emulator));
      std::string error;
      ASSERT_TRUE(bus.open(error)) << error;
      ASSERT_TRUE(bus.open(error)) << error;  // reopen while open
      EXPECT_EQ(count_open_fds_to(slave_path), 2);
    }
    EXPECT_EQ(count_open_fds_to(slave_path), 1);  // destructor closed the driver fd
    {
      real_bring_up::FollowerBus second(make_options(emulator));
      std::string error;
      ASSERT_TRUE(second.open(error)) << error;
      EXPECT_EQ(count_open_fds_to(slave_path), 2);
      std::vector<int> ids;
      ASSERT_TRUE(second.discover(ids, error)) << error;
      EXPECT_EQ(ids, kIds);
    }
    EXPECT_EQ(count_open_fds_to(slave_path), 1);
    check_wire(emulator, 1);
  }

  // Failure modes (no device I/O).
  {
    std::string error;
    real_bring_up::FollowerBusOptions options;
    options.port = "/dev/soarm101-follower-does-not-exist";
    real_bring_up::FollowerBus bus(options);
    EXPECT_FALSE(bus.open(error));
    EXPECT_FALSE(bus.is_open());
    EXPECT_NE(error.find("cannot open"), std::string::npos) << error;

    options.port = "/dev/null";  // not a TTY
    real_bring_up::FollowerBus bus_null(options);
    error.clear();
    EXPECT_FALSE(bus_null.open(error));
    EXPECT_FALSE(bus_null.is_open());
    EXPECT_NE(error.find("tcgetattr"), std::string::npos) << error;

    options.port = "";
    real_bring_up::FollowerBus bus_empty(options);
    error.clear();
    EXPECT_FALSE(bus_empty.open(error));
    EXPECT_NE(error.find("empty"), std::string::npos) << error;
  }
  {
    std::string error;
    real_bring_up::FollowerBusOptions options;
    options.port = "/dev/soarm101-follower-does-not-exist";
    options.baud_rate = 250000;  // removed from supported list (no B250000 in glibc)
    real_bring_up::FollowerBus bus(options);
    EXPECT_FALSE(bus.open(error));
    EXPECT_NE(error.find("baud"), std::string::npos) << error;

    options = real_bring_up::FollowerBusOptions{};
    options.port = "/dev/soarm101-follower-does-not-exist";
    options.expected_ids = {};
    real_bring_up::FollowerBus bus2(options);
    error.clear();
    EXPECT_FALSE(bus2.open(error));
    EXPECT_NE(error.find("expected_ids"), std::string::npos) << error;

    options = real_bring_up::FollowerBusOptions{};
    options.port = "/dev/soarm101-follower-does-not-exist";
    options.expected_ids = {1, 1};
    real_bring_up::FollowerBus bus3(options);
    error.clear();
    EXPECT_FALSE(bus3.open(error));
    EXPECT_NE(error.find("expected_ids"), std::string::npos) << error;

    options = real_bring_up::FollowerBusOptions{};
    options.port = "/dev/soarm101-follower-does-not-exist";
    options.flush_delay_ms = -1;
    real_bring_up::FollowerBus bus4(options);
    error.clear();
    EXPECT_FALSE(bus4.open(error));
    EXPECT_NE(error.find("timing"), std::string::npos) << error;
  }
}
