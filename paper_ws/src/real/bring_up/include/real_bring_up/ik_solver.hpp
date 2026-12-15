// Copyright 2026 SO-ARM101 real-follower bring-up.
//
// Inverse kinematics for the SO-101 5-DOF arm (KDL chain base_link ->
// gripper_frame_link, Eigen damped least squares).
//
// The arm has five actuated joints plus a gripper:
//   shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll
// so arbitrary 6D poses are generally NOT reachable.  This solver supports:
//
//   * mode "position": task = target XYZ (3 equations) in the arm base frame.
//     Orientation is not constrained; it is reported as a diagnostic.  This
//     is the practical default for the 5-DOF arm.
//   * mode "pose": task = XYZ + orientation (6 equations), weighted by
//     IK options.  position_tolerance and orientation_tolerance are both
//     required for success.  It succeeds only if the target pose is on the
//     arm's reachable manifold (or within tolerance); otherwise it fails and
//     reports the residuals instead of commanding an arbitrary pose.
//
// Algorithm: iterative weighted damped least squares
//   A = W J,  b = W e
//   dq = A^T (A A^T + lambda^2 I)^-1 b
// with per-iteration step clamping, joint-limit clipping, and a finite
// iteration budget.  The seed is normally the current measured joint state.
//
// Frames: target position and orientation are expressed in the frame of
// `base_link`; the tip frame defaults to `gripper_frame_link`.  IK never uses
// the simulation-only `world` frame.  The simulation-only offset with which
// Gazebo spawns the robot is not part of the kinematics.

#ifndef REAL_BRING_UP__IK_SOLVER_HPP_
#define REAL_BRING_UP__IK_SOLVER_HPP_

#include <Eigen/Core>
#include <Eigen/Geometry>

#include <kdl/chain.hpp>

#include <string>
#include <vector>

namespace real_bring_up
{

struct IkSolverOptions
{
  std::string base_link{"base_link"};
  std::string tip_link{"gripper_frame_link"};
  /// Weights applied to position rows (metres) and orientation rows (radians)
  /// in "pose" mode.  Position weight must be > 0; orientation weight >= 0.
  double position_weight{1.0};
  double orientation_weight{1.0};
  double position_tolerance{1e-4};       // m
  double orientation_tolerance{1e-3};    // rad
  double damping{0.05};                  // task-space damping lambda
  double max_step{0.2};                  // max |dq_i| per iteration [rad]
  double joint_limit_margin{0.01};       // keep this far inside URDF limits [rad]
  int max_iterations{100};
};

struct IkSolution
{
  bool success{false};
  std::string message;
  std::vector<std::string> joint_names;
  std::vector<double> positions;  // empty on failure
  double position_error{0.0};     // m, at the returned/last iterate
  double orientation_error{0.0};  // rad
};

/// Pure C++ IK solver (no ROS dependencies).  Not thread-safe for concurrent
/// solve() calls; create one instance per thread or serialize calls.
class IkSolver
{
public:
  IkSolver() = default;

  /// Load the URDF, build the KDL chain from options.base_link to
  /// options.tip_link, extract active joint names and URDF joint limits.
  /// Returns false and fills @p error on any problem (missing links,
  /// fixed/unsupported joints, missing limits, bad options).
  bool initialize(
    const std::string & urdf_file,
    const IkSolverOptions & options,
    std::string & error);

  /// Solve IK for @p target_position and @p target_orientation expressed in
  /// base_link.  @p seed must contain one value per active chain joint (the
  /// node passes the current /joint_states); it is clamped to the joint
  /// limits before iterations.  @p mode is "position" or "pose".
  /// On failure `success` is false, `positions` is empty, and the message
  /// contains the residual or validation error.
  IkSolution solve(
    const Eigen::Vector3d & target_position,
    const Eigen::Quaterniond & target_orientation,
    const std::vector<double> & seed,
    const std::string & mode) const;

  /// Forward kinematics for the active chain joints (for tests/diagnostics).
  bool compute_fk(
    const std::vector<double> & positions,
    Eigen::Vector3d & position,
    Eigen::Quaterniond & orientation,
    std::string & error) const;

  bool ready() const noexcept {return ready_;}
  const std::vector<std::string> & joint_names() const noexcept {return joint_names_;}
  const std::vector<double> & lower_limits() const noexcept {return lower_limits_;}
  const std::vector<double> & upper_limits() const noexcept {return upper_limits_;}
  const std::string & base_link() const noexcept {return options_.base_link;}
  const std::string & tip_link() const noexcept {return options_.tip_link;}
  const IkSolverOptions & options() const noexcept {return options_;}

private:
  bool ready_{false};
  IkSolverOptions options_;
  KDL::Chain chain_;
  std::vector<std::string> joint_names_;
  std::vector<double> lower_limits_;
  std::vector<double> upper_limits_;
};

}  // namespace real_bring_up

#endif  // REAL_BRING_UP__IK_SOLVER_HPP_
