// Copyright 2026 SO-ARM101 real-follower bring-up.
//
// follower_bridge: make the physical SO-101 *follower* mirror the simulated
// follower that Gazebo and RViz2 display.
//
// Data flow:
//   Gazebo /joint_commands -> libso101_control.so -> /joint_states -> RViz2
//                                                         |
//                                                         +-> follower_bridge
//                                                               | (URDF angle ->
//                                                               |  reported count,
//                                                               |  clamp to EEPROM limits)
//                                                               v
//                                         STS3215 follower servos (SYNC_WRITE)
//
// /joint_states is the simulation's *current* pose, i.e. exactly what RViz2
// shows, so tracking it makes the real arm follow RViz2 rather than a
// theoretical command.  A message timeout holds the last target.
//
// Safety / scope:
//   * Only RAM motion/control registers are written: torqueEnable (0x28, via
//     individual WRITE), and the 7-byte motion block 0x29..0x2F
//     (acceleration, targetPosition, goalPWM=0, goalVelocity).  EEPROM settings
//     are never written; FollowerBus enforces the whitelist.
//   * Preflight checks factory 3.x firmware, position mode, unit scaling,
//     response status level, zero protection status, valid limits and (when
//     verify_calibration=true) the EEPROM positionCorrection values that the
//     calibration in config/follower_calibration.yaml depends on.
//   * On connect, each servo is seeded with target = its current position and
//     torque is enabled/kept enabled, so the arm holds its pose before tracking
//     starts (no jump).  If torque was already enabled it is never disabled.
//   * On exit the last target is retained and torque stays enabled.  Power off
//     to release the arm.  Ctrl+C / closing serial does not stop the servos.
//   * The real follower is never fed back into /joint_states; readback goes to
//     /real_follower/joint_states, /real_follower/servo_counts and
//     /real_follower/target_counts for monitoring and verification.
//
// URDF joint order (matches the simulation and the calibration arrays):
//   shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper

#include "real_bring_up/follower_bus.hpp"
#include "real_bring_up/follower_calibration.hpp"

#include <rclcpp/rclcpp.hpp>
#include <sensor_msgs/msg/joint_state.hpp>
#include <std_msgs/msg/int32_multi_array.hpp>

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <memory>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace real_bring_up
{
namespace
{
using JointState = sensor_msgs::msg::JointState;
using Int32MultiArray = std_msgs::msg::Int32MultiArray;

constexpr std::array<const char *, FollowerCalibration::kJointCount> kExpectedJointNames = {
  "shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"};

// Defaults mirror config/follower_calibration.yaml (derived from the follower
// endpoint calibration applied on 2026-12-15; see docs/CALIBRATION.md).
// M2/M3 were observed physically reversed with -1 on 2026-12-15; all +1 now
// matches the real follower direction (and the upstream SO-101 default map).
const std::vector<double> kDefaultSigns = {1.0, 1.0, 1.0, 1.0, 1.0, 1.0};
const std::vector<double> kDefaultCountsPerRadian = {
  708.384986405, 677.522302373, 655.621301775, 693.581655670, 689.518107236, 772.971821427};
const std::vector<double> kDefaultReferenceCounts = {2048.0, 2048.0, 2048.0, 2048.0, 2048.0, 2048.0};
const std::vector<double> kDefaultReferenceAngles = {0.0, 0.0, 0.0, 0.0, 0.0, 0.0};
const std::vector<std::int64_t> kDefaultExpectedCorrections = {-1563, -1285, 943, -1965, -434, -2027};

// STS3215 factory register addresses used by the bridge.
constexpr std::uint8_t kFirmwareAddress = 0x00;
constexpr std::uint8_t kResponseStatusLevelAddress = 0x08;
constexpr std::uint8_t kSettingsBlockAddress = 0x09;   // minAngleLimit .. operationMode (0x21)
constexpr std::uint8_t kSettingsBlockLength = 25;      // 0x09..0x21 inclusive
constexpr std::uint8_t kConfigFlagsAddress = 0x12;
constexpr std::uint8_t kScalingDivisorAddress = 0x1E;
constexpr std::uint8_t kPositionCorrectionAddress = 0x1F;
constexpr std::uint8_t kOperationModeAddress = 0x21;
constexpr std::uint8_t kControlBlockAddress = 0x28;    // torqueEnable .. moving (0x42)
constexpr std::uint8_t kControlBlockLength = 27;       // 0x28..0x42 inclusive
constexpr std::uint8_t kTorqueEnableAddress = 0x28;
constexpr std::uint8_t kLockAddress = 0x37;
constexpr std::uint8_t kPresentPositionAddress = 0x38;
constexpr std::uint8_t kAsyncWritePendingAddress = 0x40;
constexpr std::uint8_t kServoStatusAddress = 0x41;
constexpr std::uint8_t kMotionSettingsAddress = 0x52;  // motionRateScale..maximumAcceleration
constexpr std::uint8_t kMotionSettingsLength = 4;

constexpr int kMotionBlockAddress = 0x29;
constexpr int kMotionBlockLength = 7;
constexpr int kOpenSettleMs = 120;
constexpr int kDiscoveryAttempts = 3;
constexpr int kDiscoveryRetryMs = 150;
constexpr int kPostEnableSettleMs = 30;
constexpr int kWriteFailureLimit = 3;
constexpr int kTelemetryFailureLimit = 3;
constexpr int kMaxServoId = 253;
constexpr int kMinReportedCount = 0;
constexpr int kMaxReportedCount = 4095;
constexpr double kMinRateHz = 1.0;
constexpr double kMaxRateHz = 100.0;
constexpr double kMinTelemetryHz = 0.5;

bool ShouldLog(std::chrono::steady_clock::time_point & last, int period_ms)
{
  const auto now = std::chrono::steady_clock::now();
  if (last.time_since_epoch().count() == 0 ||
    now - last >= std::chrono::milliseconds(period_ms))
  {
    last = now;
    return true;
  }
  return false;
}

std::string JoinInts(const std::vector<int> & values)
{
  std::string result;
  for (std::size_t i = 0; i < values.size(); ++i) {
    if (i != 0) {
      result += ",";
    }
    result += std::to_string(values[i]);
  }
  return result;
}

std::string JoinInt64s(const std::vector<std::int64_t> & values)
{
  std::string result;
  for (std::size_t i = 0; i < values.size(); ++i) {
    if (i != 0) {
      result += ",";
    }
    result += std::to_string(values[i]);
  }
  return result;
}

std::string JoinDoubles(const std::vector<double> & values)
{
  std::string result;
  char buffer[64];
  for (std::size_t i = 0; i < values.size(); ++i) {
    if (i != 0) {
      result += ",";
    }
    std::snprintf(buffer, sizeof(buffer), "%.6f", values[i]);
    result += buffer;
  }
  return result;
}

std::uint16_t ReadU16(const std::vector<std::uint8_t> & data, std::size_t offset)
{
  return static_cast<std::uint16_t>(
    static_cast<std::uint16_t>(data[offset]) |
    (static_cast<std::uint16_t>(data[offset + 1]) << 8));
}

std::int16_t ReadI16(const std::vector<std::uint8_t> & data, std::size_t offset)
{
  return static_cast<std::int16_t>(ReadU16(data, offset));
}

std::uint8_t ReadU8(const std::vector<std::uint8_t> & data, std::size_t offset)
{
  return data[offset];
}

/// STS3215 EEPROM positionCorrection (0x1F) uses the firmware's factory
/// "position offset" encoding rather than two's complement.  See
/// STS32XX-Firmware firmware/core/registers/registers.c
/// register_decode_position_offset() and host RegisterCodec.js.
std::int32_t DecodePositionOffset(std::uint16_t raw)
{
  if (raw < 0x0800u) {
    return static_cast<std::int32_t>(raw);
  }
  if (raw == 0x0800u) {
    return 0;
  }
  if (raw < 0x1000u) {
    return 0x0800 - static_cast<std::int32_t>(raw);
  }
  if (raw < 0x1800u) {
    return static_cast<std::int32_t>(raw) - 0x0800;
  }
  if (raw < 0x2000u) {
    return 0x1000 - static_cast<std::int32_t>(raw);
  }
  return 0;
}

std::vector<std::uint8_t> EncodeU16(std::uint16_t value)
{
  return {static_cast<std::uint8_t>(value & 0xFFu), static_cast<std::uint8_t>((value >> 8) & 0xFFu)};
}
}  // namespace

class FollowerBridge : public rclcpp::Node
{
public:
  FollowerBridge()
  : Node("follower_bridge")
  {
    declare_parameters();
    read_and_validate_parameters();

    joint_readback_publisher_ = this->create_publisher<JointState>(
      "/real_follower/joint_states", rclcpp::QoS(10));
    servo_counts_publisher_ = this->create_publisher<Int32MultiArray>(
      "/real_follower/servo_counts", rclcpp::QoS(10));
    target_counts_publisher_ = this->create_publisher<Int32MultiArray>(
      "/real_follower/target_counts", rclcpp::QoS(10));

    // /joint_states is the simulation's current follower pose, which is exactly
    // what RViz2 renders (robot_state_publisher subscribes to it).
    sim_state_subscription_ = this->create_subscription<JointState>(
      "/joint_states", rclcpp::QoS(20),
      std::bind(&FollowerBridge::OnSimJointState, this, std::placeholders::_1));

    bus_ = std::make_unique<FollowerBus>(options_);
    start_time_ = std::chrono::steady_clock::now();
    next_connect_attempt_ = start_time_;

    timer_ = this->create_wall_timer(
      std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::duration<double>(1.0 / rate_hz_)),
      std::bind(&FollowerBridge::OnTimer, this));

    RCLCPP_INFO(
      this->get_logger(),
      "[follower_bridge] started: port=%s baud=%d ids=[%s] rate=%.1f Hz "
      "max_speed=%.1f counts/s accel=%.1f counts/s^2 telemetry=%.1f Hz verify_calibration=%s",
      options_.port.c_str(), options_.baud_rate, JoinInts(ids_).c_str(), rate_hz_,
      max_speed_counts_per_s_, acceleration_counts_per_s2_, telemetry_rate_hz_,
      verify_calibration_ ? "true" : "false");
    RCLCPP_INFO(
      this->get_logger(),
      "[follower_bridge] calibration: signs=[%s] counts_per_radian=[%s] "
      "reference_counts=[%s] reference_angles=[%s] expected_position_corrections=[%s]",
      JoinDoubles(signs_).c_str(), JoinDoubles(counts_per_radian_).c_str(),
      JoinDoubles(reference_counts_).c_str(), JoinDoubles(reference_angles_).c_str(),
      JoinInt64s(expected_corrections_).c_str());
    RCLCPP_INFO(
      this->get_logger(),
      "[follower_bridge] following /joint_states (RViz2 follower); "
      "only RAM motion registers are writable, EEPROM settings are never written");
  }

  ~FollowerBridge() override
  {
    if (hardware_ready_) {
      RCLCPP_INFO(
        this->get_logger(),
        "[follower_bridge] shutting down: holding last target, torque remains enabled "
        "(power off the follower to release it)");
    } else {
      RCLCPP_INFO(this->get_logger(), "[follower_bridge] shutting down");
    }
    if (bus_) {
      bus_->close();
    }
  }

private:
  void declare_parameters()
  {
    this->declare_parameter<std::string>("port", "/dev/soarm101-follower");
    this->declare_parameter<std::int64_t>("baud_rate", 1000000);
    this->declare_parameter<double>("rate_hz", 50.0);
    this->declare_parameter<std::vector<std::int64_t>>(
      "ids", std::vector<std::int64_t>{1, 2, 3, 4, 5, 6});
    this->declare_parameter<std::vector<std::string>>(
      "joint_names",
      std::vector<std::string>(kExpectedJointNames.begin(), kExpectedJointNames.end()));
    this->declare_parameter<std::vector<double>>("signs", kDefaultSigns);
    this->declare_parameter<std::vector<double>>("counts_per_radian", kDefaultCountsPerRadian);
    this->declare_parameter<std::vector<double>>("reference_counts", kDefaultReferenceCounts);
    this->declare_parameter<std::vector<double>>("reference_angles", kDefaultReferenceAngles);
    this->declare_parameter<std::vector<std::int64_t>>(
      "expected_position_corrections", kDefaultExpectedCorrections);
    this->declare_parameter<bool>("verify_calibration", true);
    this->declare_parameter<double>("max_speed_counts_per_s", 2000.0);
    this->declare_parameter<double>("acceleration_counts_per_s2", 2000.0);
    this->declare_parameter<double>("command_timeout_s", 0.5);
    this->declare_parameter<double>("telemetry_rate_hz", 10.0);
    this->declare_parameter<double>("reconnect_interval_s", 1.0);
    this->declare_parameter<std::int64_t>("flush_delay_ms", 3);
    this->declare_parameter<std::int64_t>("response_timeout_ms", 80);
    this->declare_parameter<std::int64_t>("discovery_timeout_ms", 250);
  }

  void read_and_validate_parameters()
  {
    options_.port = this->get_parameter("port").as_string();
    options_.baud_rate = static_cast<int>(this->get_parameter("baud_rate").as_int());
    rate_hz_ = this->get_parameter("rate_hz").as_double();
    ids_.clear();
    // Copy the array: get_parameter() returns a temporary Parameter, so a
    // range-for over its as_integer_array() reference would dangle.
    const auto ids64 = this->get_parameter("ids").as_integer_array();
    for (const auto id : ids64) {
      if (id < 1 || id > kMaxServoId) {
        throw std::runtime_error(
                "servo IDs must be in [1, 253] (got " + std::to_string(id) + ")");
      }
      if (std::find(ids_.begin(), ids_.end(), static_cast<int>(id)) != ids_.end()) {
        throw std::runtime_error("servo IDs must be unique");
      }
      ids_.push_back(static_cast<int>(id));
    }
    if (ids_.size() != FollowerCalibration::kJointCount) {
      throw std::runtime_error("parameter 'ids' must contain exactly 6 servo IDs");
    }
    options_.expected_ids = ids_;

    joint_names_ = this->get_parameter("joint_names").as_string_array();
    if (joint_names_.size() != FollowerCalibration::kJointCount) {
      throw std::runtime_error("parameter 'joint_names' must contain exactly 6 names");
    }
    for (std::size_t i = 0; i < FollowerCalibration::kJointCount; ++i) {
      if (joint_names_[i] != kExpectedJointNames[i]) {
        throw std::runtime_error(
                "joint_names must be [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, "
                "wrist_roll, gripper] in this order");
      }
    }

    signs_ = this->get_parameter("signs").as_double_array();
    counts_per_radian_ = this->get_parameter("counts_per_radian").as_double_array();
    reference_counts_ = this->get_parameter("reference_counts").as_double_array();
    reference_angles_ = this->get_parameter("reference_angles").as_double_array();
    std::string calibration_error;
    if (!calibration_.configure(
        joint_names_, signs_, counts_per_radian_, reference_counts_, reference_angles_,
        calibration_error))
    {
      throw std::runtime_error("invalid follower calibration: " + calibration_error);
    }

    expected_corrections_ = this->get_parameter("expected_position_corrections").as_integer_array();
    if (expected_corrections_.size() != FollowerCalibration::kJointCount) {
      throw std::runtime_error(
              "parameter 'expected_position_corrections' must contain exactly 6 integers");
    }
    for (const auto correction : expected_corrections_) {
      if (correction < -32768 || correction > 32767) {
        throw std::runtime_error("expected_position_corrections values must fit in int16");
      }
    }
    verify_calibration_ = this->get_parameter("verify_calibration").as_bool();
    max_speed_counts_per_s_ = this->get_parameter("max_speed_counts_per_s").as_double();
    acceleration_counts_per_s2_ = this->get_parameter("acceleration_counts_per_s2").as_double();
    command_timeout_s_ = this->get_parameter("command_timeout_s").as_double();
    telemetry_rate_hz_ = this->get_parameter("telemetry_rate_hz").as_double();
    reconnect_interval_s_ = this->get_parameter("reconnect_interval_s").as_double();
    options_.flush_delay_ms = static_cast<int>(this->get_parameter("flush_delay_ms").as_int());
    options_.response_timeout_ms = static_cast<int>(
      this->get_parameter("response_timeout_ms").as_int());
    options_.discovery_timeout_ms = static_cast<int>(
      this->get_parameter("discovery_timeout_ms").as_int());

    if (options_.port.empty()) {
      throw std::runtime_error("parameter 'port' must not be empty");
    }
    if (!std::isfinite(rate_hz_) || rate_hz_ < kMinRateHz || rate_hz_ > kMaxRateHz) {
      throw std::runtime_error("rate_hz must be within [1, 100]");
    }
    if (!std::isfinite(max_speed_counts_per_s_) || max_speed_counts_per_s_ < 20.0 ||
      max_speed_counts_per_s_ > 10000.0)
    {
      throw std::runtime_error("max_speed_counts_per_s must be within [20, 10000] counts/s");
    }
    if (!std::isfinite(acceleration_counts_per_s2_) || acceleration_counts_per_s2_ < 100.0 ||
      acceleration_counts_per_s2_ > 30000.0)
    {
      throw std::runtime_error("acceleration_counts_per_s2 must be within [100, 30000] counts/s^2");
    }
    if (!std::isfinite(command_timeout_s_) || command_timeout_s_ < 0.1 || command_timeout_s_ > 10.0) {
      throw std::runtime_error("command_timeout_s must be within [0.1, 10] s");
    }
    if (!std::isfinite(telemetry_rate_hz_) || telemetry_rate_hz_ < 0.0 ||
      (telemetry_rate_hz_ > 0.0 && telemetry_rate_hz_ < kMinTelemetryHz) ||
      telemetry_rate_hz_ > rate_hz_)
    {
      throw std::runtime_error(
              "telemetry_rate_hz must be 0 (disabled) or within [0.5, rate_hz]");
    }
    if (!std::isfinite(reconnect_interval_s_) || reconnect_interval_s_ < 0.1 ||
      reconnect_interval_s_ > 30.0)
    {
      throw std::runtime_error("reconnect_interval_s must be within [0.1, 30] s");
    }
    if (options_.flush_delay_ms < 0 || options_.flush_delay_ms > 100) {
      throw std::runtime_error("flush_delay_ms must be within [0, 100]");
    }
    if (options_.response_timeout_ms < 5 || options_.response_timeout_ms > 1000) {
      throw std::runtime_error("response_timeout_ms must be within [5, 1000]");
    }
    if (options_.discovery_timeout_ms < 50 || options_.discovery_timeout_ms > 5000) {
      throw std::runtime_error("discovery_timeout_ms must be within [50, 5000]");
    }
  }

  // -------------------------------------------------------------------------
  // Simulation state subscription
  // -------------------------------------------------------------------------
  void OnSimJointState(const JointState::SharedPtr message)
  {
    if (message->name.size() != message->position.size()) {
      if (ShouldLog(last_sim_warn_, 2000)) {
        RCLCPP_WARN(
          this->get_logger(),
          "[follower_bridge] ignoring /joint_states: name/position sizes differ (%zu/%zu)",
          message->name.size(), message->position.size());
      }
      return;
    }

    std::array<double, FollowerCalibration::kJointCount> angles{};
    std::array<bool, FollowerCalibration::kJointCount> found{};
    found.fill(false);
    for (std::size_t i = 0; i < message->name.size(); ++i) {
      for (std::size_t j = 0; j < FollowerCalibration::kJointCount; ++j) {
        if (message->name[i] == kExpectedJointNames[j]) {
          if (!std::isfinite(message->position[i])) {
            if (ShouldLog(last_sim_warn_, 2000)) {
              RCLCPP_WARN(
                this->get_logger(),
                "[follower_bridge] ignoring /joint_states: non-finite position for %s",
                kExpectedJointNames[j]);
            }
            return;
          }
          angles[j] = message->position[i];
          found[j] = true;
          break;
        }
      }
    }
    for (std::size_t j = 0; j < FollowerCalibration::kJointCount; ++j) {
      if (!found[j]) {
        if (ShouldLog(last_sim_warn_, 2000)) {
          RCLCPP_WARN(
            this->get_logger(),
            "[follower_bridge] ignoring /joint_states: missing joint '%s'",
            kExpectedJointNames[j]);
        }
        return;
      }
    }

    {
      const auto now = std::chrono::steady_clock::now();
      latest_sim_angles_.assign(angles.begin(), angles.end());
      last_sim_state_time_ = now;
      has_sim_state_ = true;
      ++sim_frames_;
      if (sim_frames_ == 1) {
        RCLCPP_INFO(
          this->get_logger(),
          "[follower_bridge] received first sim /joint_states (stamp %.3f s); "
          "target pose = [%s] rad",
          rclcpp::Time(message->header.stamp).seconds(), JoinDoubles(latest_sim_angles_).c_str());
      }
    }
  }

  // -------------------------------------------------------------------------
  // Main wall-time loop
  // -------------------------------------------------------------------------
  void OnTimer()
  {
    const auto now = std::chrono::steady_clock::now();

    if (!hardware_ready_) {
      if (now < next_connect_attempt_) {
        return;
      }
      if (!ConnectAndPrepare()) {
        next_connect_attempt_ = std::chrono::steady_clock::now() +
          std::chrono::duration_cast<std::chrono::steady_clock::duration>(
          std::chrono::duration<double>(reconnect_interval_s_));
        return;
      }
      hardware_ready_ = true;
      write_failures_ = 0;
      telemetry_failures_ = 0;
      next_telemetry_ = std::chrono::steady_clock::now();
      tracking_active_ = false;
    }

    const auto cycle_now = std::chrono::steady_clock::now();
    const bool sim_fresh = has_sim_state_ &&
      (cycle_now - last_sim_state_time_ <=
      std::chrono::duration_cast<std::chrono::steady_clock::duration>(
        std::chrono::duration<double>(command_timeout_s_)));

    if (sim_fresh) {
      if (!TrackOnce()) {
        if (!hardware_ready_) {
          return;
        }
      }
    } else if (tracking_active_) {
      tracking_active_ = false;
      if (ShouldLog(last_timeout_warn_, 2000)) {
        RCLCPP_WARN(
          this->get_logger(),
          "[follower_bridge] no fresh /joint_states for more than %.2f s; "
          "holding last target (is Gazebo running?)", command_timeout_s_);
      }
    }

    if (!hardware_ready_) {
      return;
    }
    if (telemetry_rate_hz_ > 0.0 && std::chrono::steady_clock::now() >= next_telemetry_) {
      PublishTelemetry();
    }
  }

  // -------------------------------------------------------------------------
  // Connect, preflight, seed and enable
  // -------------------------------------------------------------------------
  bool ConnectAndPrepare()
  {
    std::string error;
    if (bus_->is_open()) {
      bus_->close();
    }
    if (!bus_->open(error)) {
      if (ShouldLog(last_connect_warn_, 2000)) {
        RCLCPP_WARN(
          this->get_logger(),
          "[follower_bridge] cannot open follower bus %s: %s; retrying every %.1f s",
          options_.port.c_str(), error.c_str(), reconnect_interval_s_);
      }
      return false;
    }

    std::this_thread::sleep_for(std::chrono::milliseconds(kOpenSettleMs));
    bool discovered = false;
    std::string last_discovery_error;
    for (int attempt = 1; attempt <= kDiscoveryAttempts; ++attempt) {
      std::vector<int> found_ids;
      std::string discovery_error;
      if (bus_->discover(found_ids, discovery_error)) {
        bool all = found_ids.size() == ids_.size();
        for (std::size_t i = 0; all && i < ids_.size(); ++i) {
          if (found_ids[i] != ids_[i]) {
            all = false;
          }
        }
        if (all) {
          discovered = true;
          break;
        }
        last_discovery_error = "discovered IDs [" + JoinInts(found_ids) +
          "] do not match expected [" + JoinInts(ids_) + "]";
      } else {
        last_discovery_error = discovery_error;
      }
      if (attempt < kDiscoveryAttempts) {
        std::this_thread::sleep_for(std::chrono::milliseconds(kDiscoveryRetryMs));
      }
    }
    if (!discovered) {
      bus_->close();
      if (ShouldLog(last_connect_warn_, 2000)) {
        RCLCPP_WARN(
          this->get_logger(),
          "[follower_bridge] follower bus %s did not answer for IDs [%s]: %s; "
          "retrying every %.1f s",
          options_.port.c_str(), JoinInts(ids_).c_str(), last_discovery_error.c_str(),
          reconnect_interval_s_);
      }
      return false;
    }
    RCLCPP_INFO(
      this->get_logger(), "[follower_bridge] PING discovery OK on %s: servo IDs [%s]",
      options_.port.c_str(), JoinInts(ids_).c_str());

    if (!ReadPreflight(error)) {
      bus_->close();
      if (ShouldLog(last_connect_warn_, 1000)) {
        RCLCPP_ERROR(
          this->get_logger(), "[follower_bridge] preflight failed: %s", error.c_str());
      }
      return false;
    }

    if (!SeedAndEnable(error)) {
      bus_->close();
      if (ShouldLog(last_connect_warn_, 1000)) {
        RCLCPP_ERROR(
          this->get_logger(), "[follower_bridge] motor seeding/enable failed: %s",
          error.c_str());
      }
      return false;
    }

    RCLCPP_INFO(
      this->get_logger(),
      "[follower_bridge] follower ready: all 6 servos are seeded at their current positions "
      "and torque is enabled; waiting for simulation /joint_states to track");
    return true;
  }

  bool ReadAllBlock(
    std::uint8_t address, std::uint8_t length,
    std::vector<std::vector<std::uint8_t>> & out,
    const char * what, std::string & error)
  {
    if (!bus_->sync_read(ids_, address, length, out, error)) {
      error = std::string("reading ") + what + " failed: " + error;
      return false;
    }
    if (out.size() != ids_.size()) {
      error = std::string("reading ") + what + " returned an unexpected number of replies";
      return false;
    }
    for (const auto & payload : out) {
      if (payload.size() != length) {
        error = std::string("reading ") + what + " returned an unexpected payload size";
        return false;
      }
    }
    return true;
  }

  bool ReadPreflight(std::string & error)
  {
    error.clear();
    std::vector<std::vector<std::uint8_t>> firmware, status_level, settings, control, motion;
    if (!ReadAllBlock(kFirmwareAddress, 2, firmware, "firmware version", error) ||
      !ReadAllBlock(kResponseStatusLevelAddress, 1, status_level, "responseStatusLevel", error) ||
      !ReadAllBlock(
        kSettingsBlockAddress, kSettingsBlockLength, settings, "settings block 0x09..0x21", error) ||
      !ReadAllBlock(
        kControlBlockAddress, kControlBlockLength, control, "control block 0x28..0x42", error) ||
      !ReadAllBlock(
        kMotionSettingsAddress, kMotionSettingsLength, motion,
        "motion settings 0x52..0x55", error))
    {
      return false;
    }

    min_limits_.assign(FollowerCalibration::kJointCount, 0);
    max_limits_.assign(FollowerCalibration::kJointCount, 0);
    accel_regs_.assign(FollowerCalibration::kJointCount, 1);
    goal_velocity_regs_.assign(FollowerCalibration::kJointCount, 1);

    bool calibration_ok = true;
    std::string calibration_details;
    std::string info_line;

    for (std::size_t i = 0; i < ids_.size(); ++i) {
      const int id = ids_[i];
      const std::uint8_t fw_major = ReadU8(firmware[i], 0);
      const std::uint8_t fw_minor = ReadU8(firmware[i], 1);
      const std::uint8_t response_level = ReadU8(status_level[i], 0);
      const int min_limit = ReadU16(settings[i], 0);
      const int max_limit = ReadU16(settings[i], 2);
      const std::uint8_t config_flags = ReadU8(settings[i], kConfigFlagsAddress - kSettingsBlockAddress);
      const std::uint8_t scaling_divisor =
        ReadU8(settings[i], kScalingDivisorAddress - kSettingsBlockAddress);
      const int position_correction = DecodePositionOffset(
        ReadU16(settings[i], kPositionCorrectionAddress - kSettingsBlockAddress));
      const std::uint8_t operation_mode =
        ReadU8(settings[i], kOperationModeAddress - kSettingsBlockAddress);
      const std::uint8_t torque_enable =
        ReadU8(control[i], kTorqueEnableAddress - kControlBlockAddress);
      const std::int16_t target_position =
        ReadI16(control[i], 0x2A - kControlBlockAddress);
      const std::uint8_t lock = ReadU8(control[i], kLockAddress - kControlBlockAddress);
      const int present_position =
        ReadU16(control[i], kPresentPositionAddress - kControlBlockAddress);
      const std::uint8_t async_pending =
        ReadU8(control[i], kAsyncWritePendingAddress - kControlBlockAddress);
      const std::uint8_t servo_status =
        ReadU8(control[i], kServoStatusAddress - kControlBlockAddress);
      const std::uint8_t motion_rate_scale = ReadU8(motion[i], 0);
      const std::uint8_t min_velocity = ReadU8(motion[i], 1);
      const std::uint8_t max_velocity = ReadU8(motion[i], 2);
      const std::uint8_t max_accel = ReadU8(motion[i], 3);
      (void)target_position;
      (void)min_velocity;

      auto fail = [&](const std::string & reason) -> bool {
          error = "servo ID " + std::to_string(id) + ": " + reason;
          return false;
        };

      if (fw_major != 3) {
        return fail(
                "firmware " + std::to_string(fw_major) + "." + std::to_string(fw_minor) +
                " is not supported; this bridge uses factory 3.x legacy position commands");
      }
      if (response_level != 1) {
        return fail(
                "responseStatusLevel=" + std::to_string(response_level) +
                " (must be 1 so WRITE acknowledgements can be checked)");
      }
      if (operation_mode != 0) {
        return fail(
                "operationMode=" + std::to_string(operation_mode) +
                " (must be 0, absolute position mode)");
      }
      if (scaling_divisor != 0 && scaling_divisor != 1) {
        return fail(
                "positionScalingDivisor=" + std::to_string(scaling_divisor) +
                " (must be unit resolution: 0 or 1)");
      }
      if (servo_status != 0) {
        return fail("servoStatus=0x" + [&]() {
                  char buffer[8];
                  std::snprintf(buffer, sizeof(buffer), "%02X", servo_status);
                  return std::string(buffer);
                }() + " (protection alarm active; clear the alarm/power-cycle first)");
      }
      if (torque_enable != 0 && torque_enable != 1) {
        return fail(
                "torqueEnable=" + std::to_string(torque_enable) +
                " (expected 0 or 1; use the local UI to select hold mode first)");
      }
      if (min_limit < kMinReportedCount || max_limit > kMaxReportedCount ||
        min_limit >= max_limit)
      {
        return fail(
                "invalid saved limits [" + std::to_string(min_limit) + ", " +
                std::to_string(max_limit) + "]");
      }
      if (present_position < kMinReportedCount || present_position > kMaxReportedCount) {
        return fail("presentPosition out of range: " + std::to_string(present_position));
      }
      if (max_velocity == 0) {
        return fail("maximumVelocity is 0 (invalid saved motion limits)");
      }
      if (lock != 1) {
        if (ShouldLog(last_lock_warn_, 5000)) {
          RCLCPP_WARN(
            this->get_logger(),
            "[follower_bridge] servo ID %d: lock=%u (expected 1); only RAM registers are written",
            id, static_cast<unsigned int>(lock));
        }
      }
      if (async_pending != 0) {
        if (ShouldLog(last_lock_warn_, 5000)) {
          RCLCPP_WARN(
            this->get_logger(),
            "[follower_bridge] servo ID %d: asyncWritePending=%u; a previous EEPROM save "
            "may still be pending", id, static_cast<unsigned int>(async_pending));
        }
      }
      if (position_correction != static_cast<int>(expected_corrections_[i])) {
        calibration_ok = false;
        calibration_details += " [ID " + std::to_string(id) + " expected " +
          std::to_string(expected_corrections_[i]) + ", EEPROM " +
          std::to_string(position_correction) + "]";
      }

      min_limits_[i] = min_limit;
      max_limits_[i] = max_limit;

      // Motion registers, following the same conversion as the verified local
      // UI / official LegacyReplay path:
      //   acceleration register = min(round(accel / 100), maximumAcceleration)
      //   goalVelocity register = floor(speed / scale), scale = 1 if
      //     configurationFlags bit 2 (0x4) else motionRateScale
      const int acceleration_register = std::max(
        1, std::min(
          static_cast<int>(std::lround(acceleration_counts_per_s2_ / 100.0)),
          std::min(254, static_cast<int>(max_accel == 0 ? 254 : max_accel))));
      const double speed_scale = (config_flags & 0x04) != 0 ?
        1.0 : std::max(1.0, static_cast<double>(motion_rate_scale));
      const double speed_cap = std::min(
        max_speed_counts_per_s_, static_cast<double>(max_velocity) * 50.0);
      const long long goal_velocity = std::max(
        1LL, std::min(
          32767LL, static_cast<long long>(std::floor(speed_cap / speed_scale))));
      accel_regs_[i] = acceleration_register;
      goal_velocity_regs_[i] = static_cast<int>(goal_velocity);

      char line[320];
      std::snprintf(
        line, sizeof(line),
        "servo ID %d: fw %u.%u limits=[%d,%d] corr=%d flags=0x%02X scale=%u maxVel=%u "
        "maxAccel=%u torque=%u present=%d -> accelReg=%d goalVelReg=%d",
        id, static_cast<unsigned int>(fw_major), static_cast<unsigned int>(fw_minor),
        min_limit, max_limit, position_correction,
        static_cast<unsigned int>(config_flags), static_cast<unsigned int>(motion_rate_scale),
        static_cast<unsigned int>(max_velocity), static_cast<unsigned int>(max_accel),
        static_cast<unsigned int>(torque_enable), present_position,
        acceleration_register, static_cast<int>(goal_velocity));
      info_line += "\n  ";
      info_line += line;
    }
    RCLCPP_INFO(this->get_logger(), "[follower_bridge] preflight:%s", info_line.c_str());

    if (!calibration_ok) {
      const std::string message =
        "EEPROM positionCorrection does not match the calibration in "
        "config/follower_calibration.yaml:" + calibration_details +
        ". The zero/angles would be wrong. Re-run endpoint calibration and update the YAML, "
        "or set verify_calibration:=false only if you are certain.";
      if (verify_calibration_) {
        error = message;
        return false;
      }
      RCLCPP_WARN(this->get_logger(), "[follower_bridge] %s (verify_calibration=false: continuing)",
        message.c_str());
    } else {
      RCLCPP_INFO(
        this->get_logger(),
        "[follower_bridge] EEPROM positionCorrection matches the calibration for all 6 servos");
    }
    return true;
  }

  std::vector<std::uint8_t> MakeMotionPayload(
    std::size_t index, int target_count) const
  {
    std::vector<std::uint8_t> payload;
    payload.reserve(kMotionBlockLength);
    payload.push_back(static_cast<std::uint8_t>(accel_regs_[index]));
    const auto target = EncodeU16(static_cast<std::uint16_t>(target_count));
    payload.insert(payload.end(), target.begin(), target.end());
    payload.push_back(0);  // goalPWM low
    payload.push_back(0);  // goalPWM high
    const auto velocity = EncodeU16(static_cast<std::uint16_t>(goal_velocity_regs_[index]));
    payload.insert(payload.end(), velocity.begin(), velocity.end());
    return payload;
  }

  bool ReadControlBlock(
    std::vector<std::vector<std::uint8_t>> & control, std::string & error)
  {
    return ReadAllBlock(
      kControlBlockAddress, kControlBlockLength, control, "control block 0x28..0x42", error);
  }

  bool SeedAndEnable(std::string & error)
  {
    error.clear();
    std::vector<std::vector<std::uint8_t>> control;
    if (!ReadControlBlock(control, error)) {
      return false;
    }
    std::vector<int> present(ids_.size(), 0);
    std::vector<int> torque(ids_.size(), 0);
    for (std::size_t i = 0; i < ids_.size(); ++i) {
      present[i] = ReadU16(control[i], kPresentPositionAddress - kControlBlockAddress);
      torque[i] = ReadU8(control[i], kTorqueEnableAddress - kControlBlockAddress);
      const int status = ReadU8(control[i], kServoStatusAddress - kControlBlockAddress);
      if (status != 0) {
        error = "servo ID " + std::to_string(ids_[i]) + " reports servoStatus=0x" +
          std::to_string(status) + " before seeding";
        return false;
      }
      if (present[i] < kMinReportedCount || present[i] > kMaxReportedCount) {
        error = "servo ID " + std::to_string(ids_[i]) + " has invalid presentPosition " +
          std::to_string(present[i]);
        return false;
      }
    }

    // Seed every target with the servo's current position while torque is
    // whatever it already is (never disable an already-holding servo).
    std::vector<std::vector<std::uint8_t>> seed_payloads;
    seed_payloads.reserve(ids_.size());
    for (std::size_t i = 0; i < ids_.size(); ++i) {
      seed_payloads.push_back(MakeMotionPayload(i, present[i]));
    }
    if (!bus_->sync_write(ids_, kMotionBlockAddress, seed_payloads, error)) {
      error = "seeding current-position targets failed: " + error;
      return false;
    }
    PublishTargetCounts(present);

    // Enable torque only where it is currently off.
    for (std::size_t i = 0; i < ids_.size(); ++i) {
      if (torque[i] == 0) {
        if (!bus_->write_u8(ids_[i], kTorqueEnableAddress, 1, error)) {
          error = "enabling torque on servo ID " + std::to_string(ids_[i]) + " failed: " + error;
          return false;
        }
      }
    }

    std::this_thread::sleep_for(std::chrono::milliseconds(kPostEnableSettleMs));
    if (!ReadControlBlock(control, error)) {
      return false;
    }
    for (std::size_t i = 0; i < ids_.size(); ++i) {
      const int status = ReadU8(control[i], kServoStatusAddress - kControlBlockAddress);
      const int torque_now = ReadU8(control[i], kTorqueEnableAddress - kControlBlockAddress);
      if (status != 0 || torque_now != 1) {
        error = "servo ID " + std::to_string(ids_[i]) + " not ready after enable (torque=" +
          std::to_string(torque_now) + ", status=" + std::to_string(status) + ")";
        return false;
      }
    }
    last_target_counts_ = present;
    last_target_valid_ = true;
    return true;
  }

  // -------------------------------------------------------------------------
  // Tracking + telemetry
  // -------------------------------------------------------------------------
  bool TrackOnce()
  {
    std::vector<int> targets;
    bool clipped = false;
    std::string error;
    if (!calibration_.angles_to_counts(
        latest_sim_angles_, min_limits_, max_limits_, targets, clipped, error))
    {
      if (ShouldLog(last_target_warn_, 2000)) {
        RCLCPP_WARN(
          this->get_logger(),
          "[follower_bridge] cannot convert sim joint state to follower targets: %s",
          error.c_str());
      }
      return false;
    }
    if (clipped && ShouldLog(last_clip_warn_, 2000)) {
      RCLCPP_WARN(
        this->get_logger(),
        "[follower_bridge] one or more targets were clamped to the follower EEPROM limits "
        "(sim pose outside the real arm range)");
    }

    std::vector<std::vector<std::uint8_t>> payloads;
    payloads.reserve(ids_.size());
    for (std::size_t i = 0; i < ids_.size(); ++i) {
      payloads.push_back(MakeMotionPayload(i, targets[i]));
    }
    if (!bus_->sync_write(ids_, kMotionBlockAddress, payloads, error)) {
      ++write_failures_;
      if (ShouldLog(last_write_warn_, 1000)) {
        RCLCPP_WARN(
          this->get_logger(),
          "[follower_bridge] SYNC_WRITE motion failed (%d/%d): %s",
          write_failures_, kWriteFailureLimit, error.c_str());
      }
      if (write_failures_ >= kWriteFailureLimit) {
        TriggerReconnect("too many motion write failures");
      }
      return false;
    }
    write_failures_ = 0;
    last_target_counts_ = targets;
    last_target_valid_ = true;
    PublishTargetCounts(targets);

    if (!tracking_active_) {
      tracking_active_ = true;
      RCLCPP_INFO(
        this->get_logger(),
        "[follower_bridge] tracking simulation follower: target counts [%s] "
        "(speed limit %.0f counts/s, accel %.0f counts/s^2)",
        JoinInts(targets).c_str(), max_speed_counts_per_s_, acceleration_counts_per_s2_);
    }
    return true;
  }

  void PublishTargetCounts(const std::vector<int> & targets)
  {
    Int32MultiArray message;
    message.layout.dim.resize(1);
    message.layout.dim[0].label = "follower_targets";
    message.layout.dim[0].size = static_cast<std::uint32_t>(targets.size());
    message.layout.dim[0].stride = static_cast<std::uint32_t>(targets.size());
    message.data.assign(targets.begin(), targets.end());
    target_counts_publisher_->publish(message);
  }

  void PublishTelemetry()
  {
    // Advance the schedule before doing I/O: a failed read must not make the
    // 50 Hz control loop retry telemetry on every tick (which would saturate
    // the half-duplex bus and turn one timeout into a reconnect loop).
    next_telemetry_ = std::chrono::steady_clock::now() +
      std::chrono::duration_cast<std::chrono::steady_clock::duration>(
      std::chrono::duration<double>(1.0 / telemetry_rate_hz_));

    std::vector<std::vector<std::uint8_t>> control;
    std::string error;
    if (!ReadControlBlock(control, error)) {
      ++telemetry_failures_;
      if (ShouldLog(last_telemetry_warn_, 2000)) {
        RCLCPP_WARN(
          this->get_logger(),
          "[follower_bridge] telemetry read failed (%d/%d): %s",
          telemetry_failures_, kTelemetryFailureLimit, error.c_str());
      }
      if (telemetry_failures_ >= kTelemetryFailureLimit) {
        TriggerReconnect("too many telemetry read failures");
      }
      return;
    }
    telemetry_failures_ = 0;

    std::vector<int> present(ids_.size(), 0);
    bool fault = false;
    for (std::size_t i = 0; i < ids_.size(); ++i) {
      present[i] = ReadU16(control[i], kPresentPositionAddress - kControlBlockAddress);
      const int status = ReadU8(control[i], kServoStatusAddress - kControlBlockAddress);
      const int torque_now = ReadU8(control[i], kTorqueEnableAddress - kControlBlockAddress);
      if (status != 0 || torque_now != 1) {
        fault = true;
        if (ShouldLog(last_telemetry_warn_, 2000)) {
          RCLCPP_ERROR(
            this->get_logger(),
            "[follower_bridge] servo ID %d fault: torque=%d status=%d",
            ids_[i], torque_now, status);
        }
      }
      if (present[i] < kMinReportedCount || present[i] > kMaxReportedCount) {
        if (ShouldLog(last_telemetry_warn_, 2000)) {
          RCLCPP_WARN(
            this->get_logger(),
            "[follower_bridge] servo ID %d returned invalid presentPosition %d",
            ids_[i], present[i]);
        }
        return;
      }
    }

    std::vector<double> angles;
    if (!calibration_.counts_to_angles(present, angles, error)) {
      if (ShouldLog(last_telemetry_warn_, 2000)) {
        RCLCPP_WARN(
          this->get_logger(), "[follower_bridge] cannot convert readback: %s", error.c_str());
      }
      return;
    }

    const rclcpp::Time stamp = this->now();
    JointState joint_state;
    joint_state.header.stamp = stamp;
    joint_state.name = joint_names_;
    joint_state.position = angles;
    joint_readback_publisher_->publish(joint_state);

    Int32MultiArray counts_msg;
    counts_msg.layout.dim.resize(1);
    counts_msg.layout.dim[0].label = "follower_present";
    counts_msg.layout.dim[0].size = static_cast<std::uint32_t>(present.size());
    counts_msg.layout.dim[0].stride = static_cast<std::uint32_t>(present.size());
    counts_msg.data.assign(present.begin(), present.end());
    servo_counts_publisher_->publish(counts_msg);

    if (fault) {
      TriggerReconnect("servo fault reported by telemetry");
    }
  }

  void TriggerReconnect(const char * reason)
  {
    if (!bus_->is_open() && !hardware_ready_) {
      return;
    }
    RCLCPP_ERROR(
      this->get_logger(),
      "[follower_bridge] %s; closing %s and reconnecting in %.1f s "
      "(servos hold their last target)", reason, options_.port.c_str(), reconnect_interval_s_);
    bus_->close();
    hardware_ready_ = false;
    tracking_active_ = false;
    write_failures_ = 0;
    telemetry_failures_ = 0;
    next_connect_attempt_ = std::chrono::steady_clock::now() +
      std::chrono::duration_cast<std::chrono::steady_clock::duration>(
      std::chrono::duration<double>(reconnect_interval_s_));
  }

  // -------------------------------------------------------------------------
  // State
  // -------------------------------------------------------------------------
  FollowerBusOptions options_;
  std::unique_ptr<FollowerBus> bus_;
  FollowerCalibration calibration_;
  std::vector<int> ids_;
  std::vector<std::string> joint_names_;
  std::vector<double> signs_;
  std::vector<double> counts_per_radian_;
  std::vector<double> reference_counts_;
  std::vector<double> reference_angles_;
  std::vector<std::int64_t> expected_corrections_;
  bool verify_calibration_{true};
  double rate_hz_{50.0};
  double max_speed_counts_per_s_{2000.0};
  double acceleration_counts_per_s2_{2000.0};
  double command_timeout_s_{0.5};
  double telemetry_rate_hz_{10.0};
  double reconnect_interval_s_{1.0};

  // Per-servo values from preflight.
  std::vector<int> min_limits_;
  std::vector<int> max_limits_;
  std::vector<int> accel_regs_;
  std::vector<int> goal_velocity_regs_;

  // ROS interfaces.
  rclcpp::Publisher<JointState>::SharedPtr joint_readback_publisher_;
  rclcpp::Publisher<Int32MultiArray>::SharedPtr servo_counts_publisher_;
  rclcpp::Publisher<Int32MultiArray>::SharedPtr target_counts_publisher_;
  rclcpp::Subscription<JointState>::SharedPtr sim_state_subscription_;
  rclcpp::TimerBase::SharedPtr timer_;

  // Runtime state.
  std::chrono::steady_clock::time_point start_time_;
  std::chrono::steady_clock::time_point next_connect_attempt_;
  std::chrono::steady_clock::time_point next_telemetry_;
  std::chrono::steady_clock::time_point last_sim_state_time_;
  std::chrono::steady_clock::time_point last_sim_warn_{};
  std::chrono::steady_clock::time_point last_connect_warn_{};
  std::chrono::steady_clock::time_point last_lock_warn_{};
  std::chrono::steady_clock::time_point last_write_warn_{};
  std::chrono::steady_clock::time_point last_target_warn_{};
  std::chrono::steady_clock::time_point last_clip_warn_{};
  std::chrono::steady_clock::time_point last_timeout_warn_{};
  std::chrono::steady_clock::time_point last_telemetry_warn_{};
  bool hardware_ready_{false};
  bool tracking_active_{false};
  bool has_sim_state_{false};
  bool last_target_valid_{false};
  std::vector<double> latest_sim_angles_;
  std::vector<int> last_target_counts_;
  int write_failures_{0};
  int telemetry_failures_{0};
  std::uint64_t sim_frames_{0};
};

}  // namespace real_bring_up

int main(int argc, char ** argv)
{
  rclcpp::init(argc, argv);
  int exit_code = 0;
  try {
    auto node = std::make_shared<real_bring_up::FollowerBridge>();
    rclcpp::spin(node);
  } catch (const std::exception & error) {
    RCLCPP_FATAL(
      rclcpp::get_logger("follower_bridge"), "follower_bridge failed: %s", error.what());
    exit_code = 1;
  }
  if (rclcpp::ok()) {
    rclcpp::shutdown();
  }
  return exit_code;
}
