// Copyright 2026 SO-ARM101 real-follower bring-up.
//
// Implementation of the follower STS3215 serial bus.  See the header for the
// safety contract (writes are whitelisted to RAM control/motion registers and
// never touch EEPROM).  Protocol summary:
//
//   request  : FF FF id length instruction params... checksum
//   status   : FF FF id length error data... checksum
//   checksum : ~(sum of bytes from id through the last parameter) & 0xFF
//   length   : parameters + 2 (for read requests: address/length params only;
//              for status replies: data bytes + 2)
//
// Only the following instructions are ever emitted:
//   PING (0x01), SYNC_READ (0x82), WRITE (0x03, torqueEnable only),
//   SYNC_WRITE (0x83, allowed motion block only).
// The single 0x00 byte after every frame is an adapter flush byte, not an STS
// frame (CH343 quirk; see header).

#include "real_bring_up/follower_bus.hpp"

#include <cerrno>
#include <cstring>
#include <fcntl.h>
#include <poll.h>
#include <termios.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <set>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

namespace real_bring_up
{
namespace
{
constexpr int kMinServoId = 1;
constexpr int kMaxServoId = 253;
constexpr std::uint8_t kMinStatusLength = 2;
constexpr std::size_t kMaxFrameBytes = 260;

std::string HexByte(std::uint8_t value)
{
  char buffer[8];
  std::snprintf(buffer, sizeof(buffer), "0x%02X", static_cast<unsigned int>(value));
  return std::string(buffer);
}

bool MapBaudRate(int baud_rate, speed_t & speed)
{
  switch (baud_rate) {
    case 9600: speed = B9600; return true;
    case 19200: speed = B19200; return true;
    case 38400: speed = B38400; return true;
    case 57600: speed = B57600; return true;
    case 115200: speed = B115200; return true;
    case 230400: speed = B230400; return true;
    case 460800: speed = B460800; return true;
    case 500000: speed = B500000; return true;
    case 921600: speed = B921600; return true;
    case 1000000: speed = B1000000; return true;
    default: return false;
  }
}

std::uint8_t Checksum(const std::vector<std::uint8_t> & bytes, std::size_t begin, std::size_t end)
{
  unsigned int sum = 0;
  for (std::size_t i = begin; i < end; ++i) {
    sum += bytes[i];
  }
  return static_cast<std::uint8_t>((~sum) & 0xFFu);
}

std::vector<std::uint8_t> MakeFrame(
  std::uint8_t id, std::uint8_t instruction, const std::vector<std::uint8_t> & params)
{
  std::vector<std::uint8_t> frame;
  frame.reserve(params.size() + 6);
  frame.push_back(0xFF);
  frame.push_back(0xFF);
  frame.push_back(id);
  frame.push_back(static_cast<std::uint8_t>(params.size() + 2));
  frame.push_back(instruction);
  frame.insert(frame.end(), params.begin(), params.end());
  frame.push_back(Checksum(frame, 2, frame.size()));
  return frame;
}

bool ValidateServoIds(const std::vector<int> & ids, std::string & error)
{
  if (ids.empty()) {
    error = "servo ID list is empty";
    return false;
  }
  if (ids.size() > 251) {
    error = "too many servo IDs for one SYNC_READ";
    return false;
  }
  std::set<int> seen;
  for (const int id : ids) {
    if (id < kMinServoId || id > kMaxServoId) {
      error = "invalid servo ID " + std::to_string(id) + " (valid: 1..253)";
      return false;
    }
    if (!seen.insert(id).second) {
      error = "duplicate servo ID " + std::to_string(id);
      return false;
    }
  }
  return true;
}

std::chrono::milliseconds RemainingMs(std::chrono::steady_clock::time_point deadline)
{
  const auto now = std::chrono::steady_clock::now();
  if (now >= deadline) {
    return std::chrono::milliseconds(0);
  }
  return std::chrono::duration_cast<std::chrono::milliseconds>(deadline - now);
}
}  // namespace

FollowerBus::FollowerBus(FollowerBusOptions options)
: options_(std::move(options))
{
}

FollowerBus::~FollowerBus()
{
  this->close();
}

bool FollowerBus::open(std::string & error)
{
  error.clear();
  this->close();

  speed_t speed = B1000000;
  if (!MapBaudRate(options_.baud_rate, speed)) {
    error = "unsupported baud rate " + std::to_string(options_.baud_rate);
    return false;
  }
  std::string id_error;
  if (!ValidateServoIds(options_.expected_ids, id_error)) {
    error = "invalid expected_ids: " + id_error;
    return false;
  }
  if (options_.flush_delay_ms < 0 || options_.response_timeout_ms <= 0 ||
    options_.discovery_timeout_ms <= 0)
  {
    error = "invalid timing options (flush_delay_ms >= 0, timeouts > 0 required)";
    return false;
  }
  if (options_.port.empty()) {
    error = "serial port path is empty";
    return false;
  }

  const int fd = ::open(options_.port.c_str(), O_RDWR | O_NOCTTY | O_NONBLOCK | O_CLOEXEC);
  if (fd < 0) {
    error = "cannot open '" + options_.port + "': " + std::strerror(errno);
    return false;
  }

  struct termios tio;
  if (::tcgetattr(fd, &tio) != 0) {
    error = "tcgetattr('" + options_.port + "') failed: " + std::strerror(errno);
    ::close(fd);
    return false;
  }
  ::cfmakeraw(&tio);
  tio.c_cflag |= (CLOCAL | CREAD);
  tio.c_cflag &= ~static_cast<tcflag_t>(CSTOPB | PARENB | CRTSCTS);
  tio.c_iflag &= ~static_cast<tcflag_t>(IXON | IXOFF | IXANY);
  tio.c_cc[VMIN] = 0;
  tio.c_cc[VTIME] = 0;
  if (::cfsetispeed(&tio, speed) != 0 || ::cfsetospeed(&tio, speed) != 0) {
    error = "cannot set baud rate " + std::to_string(options_.baud_rate);
    ::close(fd);
    return false;
  }
  if (::tcsetattr(fd, TCSANOW, &tio) != 0) {
    error = "tcsetattr('" + options_.port + "') failed: " + std::strerror(errno);
    ::close(fd);
    return false;
  }
  ::tcflush(fd, TCIOFLUSH);
  this->fd_ = fd;
  return true;
}

void FollowerBus::close()
{
  if (this->fd_ >= 0) {
    ::close(this->fd_);
    this->fd_ = -1;
  }
}

bool FollowerBus::is_open() const
{
  return this->fd_ >= 0;
}

void FollowerBus::clear_stale_input()
{
  if (this->fd_ >= 0) {
    ::tcflush(this->fd_, TCIFLUSH);
  }
}

bool FollowerBus::write_all(const std::uint8_t * data, std::size_t size, std::string & error)
{
  if (this->fd_ < 0) {
    error = "serial port is not open";
    return false;
  }
  std::size_t offset = 0;
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(500);
  while (offset < size) {
    const ssize_t written = ::write(this->fd_, data + offset, size - offset);
    if (written > 0) {
      offset += static_cast<std::size_t>(written);
      continue;
    }
    if (written < 0 && errno == EINTR) {
      continue;
    }
    if (written < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
      const auto remaining = RemainingMs(deadline);
      if (remaining.count() <= 0) {
        error = "timed out writing to serial port";
        return false;
      }
      struct pollfd pfd;
      pfd.fd = this->fd_;
      pfd.events = POLLOUT;
      pfd.revents = 0;
      const int polled = ::poll(&pfd, 1, static_cast<int>(remaining.count()));
      if (polled < 0 && errno != EINTR) {
        error = std::string("poll(POLLOUT) failed: ") + std::strerror(errno);
        return false;
      }
      continue;
    }
    error = std::string("serial write failed: ") + std::strerror(errno);
    return false;
  }
  return true;
}

bool FollowerBus::drain_output(std::string & error)
{
  if (this->fd_ < 0) {
    error = "serial port is not open";
    return false;
  }
  int result = 0;
  do {
    result = ::tcdrain(this->fd_);
  } while (result != 0 && errno == EINTR);
  if (result != 0) {
    error = std::string("tcdrain failed: ") + std::strerror(errno);
    return false;
  }
  return true;
}

bool FollowerBus::send_frame(const std::vector<std::uint8_t> & frame, std::string & error)
{
  error.clear();
  if (this->fd_ < 0) {
    error = "serial port is not open";
    return false;
  }
  this->clear_stale_input();
  if (!this->write_all(frame.data(), frame.size(), error)) {
    return false;
  }
  if (!this->drain_output(error)) {
    return false;
  }
  // CH343: wait briefly, then send one 0x00 byte to release the pending reply.
  if (options_.flush_delay_ms > 0) {
    std::this_thread::sleep_for(std::chrono::milliseconds(options_.flush_delay_ms));
  }
  const std::uint8_t flush_byte = 0x00;
  if (!this->write_all(&flush_byte, 1, error)) {
    return false;
  }
  return this->drain_output(error);
}

bool FollowerBus::discover(std::vector<int> & ids, std::string & error)
{
  error.clear();
  if (this->fd_ < 0) {
    error = "serial port is not open";
    return false;
  }
  std::vector<int> expected = options_.expected_ids;
  std::sort(expected.begin(), expected.end());
  expected.erase(std::unique(expected.begin(), expected.end()), expected.end());

  const std::vector<std::uint8_t> frame = MakeFrame(kBroadcastId, kPingInstruction, {});
  if (!this->send_frame(frame, error)) {
    return false;
  }

  std::vector<ExpectedReply> wanted;
  wanted.reserve(expected.size());
  for (const int id : expected) {
    wanted.push_back(ExpectedReply{id, 1});  // status error byte only
  }
  std::vector<std::vector<std::uint8_t>> replies;
  if (!this->collect_replies(wanted, options_.discovery_timeout_ms, replies, error)) {
    error = "PING discovery failed: " + error;
    return false;
  }
  ids = expected;
  return true;
}

bool FollowerBus::sync_read(
  const std::vector<int> & ids,
  std::uint8_t address,
  std::uint8_t length,
  std::vector<std::vector<std::uint8_t>> & payloads,
  std::string & error)
{
  error.clear();
  if (this->fd_ < 0) {
    error = "serial port is not open";
    return false;
  }
  if (length == 0 || length > 250) {
    error = "invalid read length " + std::to_string(length);
    return false;
  }
  if (static_cast<unsigned int>(address) + static_cast<unsigned int>(length) > 256u) {
    error = "read range exceeds the 8-bit register space";
    return false;
  }
  std::string id_error;
  if (!ValidateServoIds(ids, id_error)) {
    error = id_error;
    return false;
  }

  std::vector<std::uint8_t> params;
  params.push_back(address);
  params.push_back(length);
  for (const int id : ids) {
    params.push_back(static_cast<std::uint8_t>(id));
  }
  const std::vector<std::uint8_t> frame = MakeFrame(kBroadcastId, kSyncReadInstruction, params);
  if (!this->send_frame(frame, error)) {
    return false;
  }

  std::vector<ExpectedReply> wanted;
  wanted.reserve(ids.size());
  for (const int id : ids) {
    wanted.push_back(ExpectedReply{id, static_cast<std::size_t>(length) + 1});
  }
  std::vector<std::vector<std::uint8_t>> replies;
  if (!this->collect_replies(wanted, options_.response_timeout_ms, replies, error)) {
    error = "SYNC_READ failed: " + error;
    return false;
  }
  payloads = std::move(replies);
  return true;
}

bool FollowerBus::write_u8(int id, std::uint8_t address, std::uint8_t value, std::string & error)
{
  error.clear();
  if (this->fd_ < 0) {
    error = "serial port is not open";
    return false;
  }
  if (id < kMinServoId || id > kMaxServoId) {
    error = "invalid servo ID " + std::to_string(id);
    return false;
  }
  if (address != kTorqueEnableAddress) {
    // Hard safety whitelist: only torqueEnable may be written this way.
    error = "write_u8 refused: address " + HexByte(address) +
      " is not whitelisted (only torqueEnable 0x28)";
    return false;
  }

  const std::vector<std::uint8_t> params = {address, value};
  const std::vector<std::uint8_t> frame = MakeFrame(static_cast<std::uint8_t>(id), kWriteInstruction, params);
  if (!this->send_frame(frame, error)) {
    return false;
  }
  std::vector<ExpectedReply> wanted = {ExpectedReply{id, 1}};
  std::vector<std::vector<std::uint8_t>> replies;
  if (!this->collect_replies(wanted, options_.response_timeout_ms, replies, error)) {
    error = "WRITE torqueEnable failed: " + error;
    return false;
  }
  return true;
}

bool FollowerBus::sync_write(
  const std::vector<int> & ids,
  std::uint8_t address,
  const std::vector<std::vector<std::uint8_t>> & payloads,
  std::string & error)
{
  error.clear();
  if (this->fd_ < 0) {
    error = "serial port is not open";
    return false;
  }
  std::string id_error;
  if (!ValidateServoIds(ids, id_error)) {
    error = id_error;
    return false;
  }
  if (payloads.size() != ids.size() || payloads.empty()) {
    error = "SYNC_WRITE payload count does not match servo ID count";
    return false;
  }
  const std::size_t data_length = payloads.front().size();
  if (data_length == 0 || data_length > 125) {
    error = "invalid SYNC_WRITE payload length " + std::to_string(data_length);
    return false;
  }
  for (const auto & payload : payloads) {
    if (payload.size() != data_length) {
      error = "all SYNC_WRITE payloads must have the same length";
      return false;
    }
  }
  const unsigned int first = address;
  const unsigned int last = first + static_cast<unsigned int>(data_length) - 1u;
  // Hard safety whitelist: only the RAM control/motion block is writable.
  if (first < kTorqueEnableAddress || last > kMaxWritableAddress) {
    error = "SYNC_WRITE refused: address range " + HexByte(address) + ".." + HexByte(
      static_cast<std::uint8_t>(std::min(last, 255u))) +
      " is not whitelisted (allowed: 0x28..0x2F RAM control/motion only)";
    return false;
  }

  std::vector<std::uint8_t> params;
  params.reserve(2 + ids.size() * (1 + data_length));
  params.push_back(address);
  params.push_back(static_cast<std::uint8_t>(data_length));
  for (std::size_t i = 0; i < ids.size(); ++i) {
    params.push_back(static_cast<std::uint8_t>(ids[i]));
    params.insert(params.end(), payloads[i].begin(), payloads[i].end());
  }
  if (params.size() > 0xFD) {
    error = "SYNC_WRITE frame too large";
    return false;
  }
  const std::vector<std::uint8_t> frame = MakeFrame(kBroadcastId, kSyncWriteInstruction, params);
  if (!this->send_frame(frame, error)) {
    return false;
  }
  // Broadcast SYNC_WRITE produces no reply.  If a late/adapter-buffered reply
  // exists, discard it so it cannot be mistaken for a later request's reply.
  this->clear_stale_input();
  return true;
}

bool FollowerBus::collect_replies(
  const std::vector<ExpectedReply> & wanted,
  int timeout_ms,
  std::vector<std::vector<std::uint8_t>> & replies,
  std::string & error)
{
  error.clear();
  if (this->fd_ < 0) {
    error = "serial port is not open";
    return false;
  }
  if (wanted.empty()) {
    replies.clear();
    return true;
  }
  if (timeout_ms <= 0) {
    error = "invalid response timeout";
    return false;
  }

  std::vector<std::vector<std::uint8_t>> result(wanted.size());
  std::vector<bool> found(wanted.size(), false);
  std::size_t remaining_count = wanted.size();
  std::vector<std::uint8_t> rx;
  rx.reserve(512);
  std::uint8_t chunk[256];
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
  // Status packet length field = data bytes + 2, so a reply's LEN is
  // payload_size + 1.  Reject larger LEN values immediately instead of waiting
  // for up to 255 garbage bytes (a truncated bogus header would otherwise
  // swallow later valid replies and cause a spurious timeout).
  std::size_t max_status_length = 0;
  for (const auto & expected : wanted) {
    max_status_length = std::max(max_status_length, expected.payload_size + 1);
  }

  auto process_buffer = [&]() -> bool {
      while (true) {
        std::size_t header = 0;
        bool header_found = false;
        for (std::size_t i = 0; i + 1 < rx.size(); ++i) {
          if (rx[i] == 0xFF && rx[i + 1] == 0xFF) {
            header = i;
            header_found = true;
            break;
          }
        }
        if (!header_found) {
          if (!rx.empty() && rx.back() == 0xFF) {
            rx.assign(1, 0xFF);
          } else {
            rx.clear();
          }
          return true;
        }
        if (header > 0) {
          rx.erase(rx.begin(), rx.begin() + static_cast<std::ptrdiff_t>(header));
        }
        if (rx.size() < 4) {
          return true;
        }
        const std::uint8_t length = rx[3];
        if (length < kMinStatusLength || length > max_status_length) {
          rx.erase(rx.begin());
          continue;
        }
        const std::size_t frame_length = 4u + length;
        if (rx.size() < frame_length) {
          return true;
        }
        const std::uint8_t expected_checksum = Checksum(rx, 2, frame_length - 1);
        if (expected_checksum != rx[frame_length - 1]) {
          rx.erase(rx.begin());
          continue;
        }
        const int id = rx[2];
        const std::uint8_t status_error = rx[4];
        const std::size_t data_length = static_cast<std::size_t>(length) - 2u;

        std::size_t wanted_index = wanted.size();
        for (std::size_t i = 0; i < wanted.size(); ++i) {
          if (wanted[i].id == id) {
            wanted_index = i;
            break;
          }
        }
        if (wanted_index == wanted.size()) {
          // Reply from a servo we did not ask for: ignore it.
          rx.erase(rx.begin(), rx.begin() + static_cast<std::ptrdiff_t>(frame_length));
          continue;
        }
        if (status_error != 0) {
          error = "servo ID " + std::to_string(id) + " reported status error " +
            HexByte(status_error);
          return false;
        }
        if (wanted[wanted_index].payload_size != data_length + 1u) {
          // A valid-checksum frame with the wrong payload shape (e.g. a late
          // PING reply during a SYNC_READ) is not usable for this request;
          // drop it and let the missing-ID timeout report the real failure.
          rx.erase(rx.begin(), rx.begin() + static_cast<std::ptrdiff_t>(frame_length));
          continue;
        }
        if (!found[wanted_index]) {
          found[wanted_index] = true;
          --remaining_count;
          result[wanted_index].assign(rx.begin() + 5, rx.begin() + 5 +
            static_cast<std::ptrdiff_t>(data_length));
        }
        rx.erase(rx.begin(), rx.begin() + static_cast<std::ptrdiff_t>(frame_length));
      }
    };

  while (true) {
    if (!process_buffer()) {
      return false;
    }
    if (remaining_count == 0) {
      replies = std::move(result);
      return true;
    }
    const auto remaining = RemainingMs(deadline);
    if (remaining.count() <= 0) {
      break;
    }
    struct pollfd pfd;
    pfd.fd = this->fd_;
    pfd.events = POLLIN;
    pfd.revents = 0;
    const int polled = ::poll(&pfd, 1, static_cast<int>(remaining.count()));
    if (polled < 0) {
      if (errno == EINTR) {
        continue;
      }
      error = std::string("poll(POLLIN) failed: ") + std::strerror(errno);
      return false;
    }
    if (polled == 0) {
      break;
    }
    if (pfd.revents & (POLLERR | POLLHUP | POLLNVAL)) {
      error = "serial port error while waiting for a reply";
      return false;
    }
    if (!(pfd.revents & POLLIN)) {
      continue;
    }
    const ssize_t count = ::read(this->fd_, chunk, sizeof(chunk));
    if (count > 0) {
      rx.insert(rx.end(), chunk, chunk + count);
      continue;
    }
    if (count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) {
      continue;
    }
    if (count == 0) {
      continue;
    }
    error = std::string("serial read failed: ") + std::strerror(errno);
    return false;
  }

  std::ostringstream missing;
  bool first = true;
  for (std::size_t i = 0; i < wanted.size(); ++i) {
    if (!found[i]) {
      if (!first) {
        missing << ", ";
      }
      missing << wanted[i].id;
      first = false;
    }
  }
  error = "timed out waiting for status reply from servo ID(s) [" + missing.str() + "]";
  return false;
}

}  // namespace real_bring_up
