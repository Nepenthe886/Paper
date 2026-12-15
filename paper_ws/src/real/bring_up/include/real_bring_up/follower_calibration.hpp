// Copyright 2026 SO-ARM101 real-follower bring-up.
//
// Pure C++ mapping between the simulation's follower URDF joint angles and
// the real SO-101 follower servo target positions ("reported position" counts,
// 0..4095, i.e. the coordinate used by presentPosition/targetPosition).
//
// The real follower was endpoint-calibrated on 2026-12-15 (see
// config/follower_calibration.yaml and docs/CALIBRATION.md).  After that
// calibration, reported position 2048 corresponds to URDF joint angle 0 for
// every joint, and each joint has a measured encoder scale plus direction:
//
//   reported_count_i = reference_count_i
//                      + sign_i * (angle_i - reference_angle_i) * counts_per_radian_i
//
// The follower URDF in the simulation uses the same "new calibration" joint
// zero and ranges, so the simulation joint angles can be mapped directly to
// target counts for the physical follower.

#ifndef REAL_BRING_UP__FOLLOWER_CALIBRATION_HPP_
#define REAL_BRING_UP__FOLLOWER_CALIBRATION_HPP_

#include <cstddef>
#include <string>
#include <vector>

namespace real_bring_up
{

class FollowerCalibration
{
public:
  static constexpr std::size_t kJointCount = 6;

  /// Configure the six-joint mapping.  All vectors must have exactly
  /// kJointCount entries.  Returns false and fills @p error on invalid input.
  bool configure(
    const std::vector<std::string> & joint_names,
    const std::vector<double> & signs,
    const std::vector<double> & counts_per_radian,
    const std::vector<double> & reference_counts,
    const std::vector<double> & reference_angles,
    std::string & error);

  bool configured() const noexcept {return configured_;}

  /// Sim URDF joint angles [rad] -> follower target reported counts.
  /// Rounds to the nearest count and clamps each target to [min_counts,
  /// max_counts] (the servo's EEPROM limits, read at preflight); @p clipped is
  /// set when at least one target had to be clamped.  All-or-nothing.
  bool angles_to_counts(
    const std::vector<double> & angles,
    const std::vector<int> & min_counts,
    const std::vector<int> & max_counts,
    std::vector<int> & counts,
    bool & clipped,
    std::string & error) const;

  /// Follower reported counts -> URDF joint angles [rad] (for readback).
  /// All-or-nothing.
  bool counts_to_angles(
    const std::vector<int> & counts,
    std::vector<double> & angles,
    std::string & error) const;

  const std::vector<std::string> & joint_names() const noexcept {return joint_names_;}
  const std::vector<double> & signs() const noexcept {return signs_;}
  const std::vector<double> & counts_per_radian() const noexcept {return counts_per_radian_;}
  const std::vector<double> & reference_counts() const noexcept {return reference_counts_;}
  const std::vector<double> & reference_angles() const noexcept {return reference_angles_;}

private:
  bool configured_{false};
  std::vector<std::string> joint_names_;
  std::vector<double> signs_;
  std::vector<double> counts_per_radian_;
  std::vector<double> reference_counts_;
  std::vector<double> reference_angles_;
};

}  // namespace real_bring_up

#endif  // REAL_BRING_UP__FOLLOWER_CALIBRATION_HPP_
