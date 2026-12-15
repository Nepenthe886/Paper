// Copyright 2026 SO-ARM101 real-follower bring-up.
//
// Unit tests for the KDL/Eigen IK solver.  The URDF is the simulation
// follower description (same kinematics as the real follower); its path is
// supplied by CMake as IK_TEST_URDF_PATH.

#include "real_bring_up/ik_solver.hpp"

#include <gtest/gtest.h>

#include <Eigen/Geometry>

#include <algorithm>
#include <cmath>
#include <limits>
#include <string>
#include <vector>

namespace
{
using real_bring_up::IkSolver;
using real_bring_up::IkSolverOptions;

const char * kUrdfPath = IK_TEST_URDF_PATH;

IkSolver MakeSolver(IkSolverOptions options = IkSolverOptions())
{
  IkSolver solver;
  std::string error;
  EXPECT_TRUE(solver.initialize(kUrdfPath, options, error)) << error;
  return solver;
}

double QuaternionAngle(const Eigen::Quaterniond & a, const Eigen::Quaterniond & b)
{
  const double dot = std::min(1.0, std::abs(a.normalized().dot(b.normalized())));
  return 2.0 * std::acos(dot);
}

TEST(IkSolver, LoadsChainFromBaseToGripperFrame)
{
  IkSolver solver;
  std::string error;
  IkSolverOptions options;
  ASSERT_TRUE(solver.initialize(kUrdfPath, options, error)) << error;
  ASSERT_TRUE(solver.ready());

  const std::vector<std::string> expected = {
    "shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll"};
  EXPECT_EQ(solver.joint_names(), expected);
  EXPECT_EQ(solver.base_link(), "base_link");
  EXPECT_EQ(solver.tip_link(), "gripper_frame_link");
  ASSERT_EQ(solver.lower_limits().size(), 5u);
  ASSERT_EQ(solver.upper_limits().size(), 5u);
  EXPECT_NEAR(solver.lower_limits()[0], -1.91986, 1e-9);
  EXPECT_NEAR(solver.upper_limits()[0], 1.91986, 1e-9);
  EXPECT_NEAR(solver.lower_limits()[1], -1.74533, 1e-9);
  EXPECT_NEAR(solver.upper_limits()[1], 1.74533, 1e-9);
  EXPECT_NEAR(solver.lower_limits()[2], -1.69, 1e-9);
  EXPECT_NEAR(solver.upper_limits()[2], 1.69, 1e-9);
  EXPECT_NEAR(solver.lower_limits()[3], -1.65806, 1e-9);
  EXPECT_NEAR(solver.upper_limits()[3], 1.65806, 1e-9);
  EXPECT_NEAR(solver.lower_limits()[4], -2.74385, 1e-9);
  EXPECT_NEAR(solver.upper_limits()[4], 2.84121, 1e-9);
}

TEST(IkSolver, ZeroPoseForwardKinematics)
{
  auto solver = MakeSolver();
  Eigen::Vector3d position;
  Eigen::Quaterniond orientation;
  std::string error;
  ASSERT_TRUE(
    solver.compute_fk({0.0, 0.0, 0.0, 0.0, 0.0}, position, orientation, error)) << error;
  EXPECT_NEAR(position.x(), 0.391361, 1e-4);
  EXPECT_NEAR(position.y(), -0.000009, 1e-4);
  EXPECT_NEAR(position.z(), 0.226470, 1e-4);
  EXPECT_NEAR(orientation.norm(), 1.0, 1e-9);
  EXPECT_NEAR(std::abs(orientation.w()), 0.706900, 1e-3);
}

TEST(IkSolver, PositionModeReachesReachablePosition)
{
  auto solver = MakeSolver();
  const std::vector<double> q_goal = {0.35, 0.25, -0.45, 0.30, 0.20};
  Eigen::Vector3d target;
  Eigen::Quaterniond target_orientation;
  std::string error;
  ASSERT_TRUE(solver.compute_fk(q_goal, target, target_orientation, error)) << error;

  const std::vector<std::vector<double>> seeds = {
    {0.0, 0.0, 0.0, 0.0, 0.0},
    {-0.4, 0.5, -0.3, 0.2, -0.3},
    {0.1, 0.1, -0.1, 0.1, 0.1}};
  for (const auto & seed : seeds) {
    const auto solution = solver.solve(target, target_orientation, seed, "position");
    EXPECT_TRUE(solution.success) << solution.message;
    EXPECT_EQ(solution.positions.size(), 5u);
    EXPECT_LE(solution.position_error, 1e-4);
    if (!solution.success) {
      continue;
    }
    Eigen::Vector3d reached;
    Eigen::Quaterniond reached_orientation;
    ASSERT_TRUE(solver.compute_fk(solution.positions, reached, reached_orientation, error))
      << error;
    EXPECT_LE((reached - target).norm(), 1e-4);
    for (std::size_t i = 0; i < 5; ++i) {
      EXPECT_GE(solution.positions[i], solver.lower_limits()[i]);
      EXPECT_LE(solution.positions[i], solver.upper_limits()[i]);
    }
  }
}

TEST(IkSolver, PoseModeRecoversReachablePoseFromNearbySeed)
{
  auto solver = MakeSolver();
  const std::vector<std::vector<double>> goals = {
    {0.0, 0.0, 0.0, 0.0, 0.0},
    {0.35, 0.25, -0.45, 0.30, 0.20},
    {-0.2, 0.6, -0.8, 0.4, -0.5},
  };
  for (const auto & goal : goals) {
    Eigen::Vector3d target;
    Eigen::Quaterniond target_orientation;
    std::string error;
    ASSERT_TRUE(solver.compute_fk(goal, target, target_orientation, error)) << error;

    std::vector<double> seed = goal;
    const std::vector<double> perturbation = {0.04, -0.04, 0.04, -0.03, 0.03};
    for (std::size_t i = 0; i < 5; ++i) {
      seed[i] += perturbation[i];
      seed[i] = std::max(solver.lower_limits()[i] + 0.02,
          std::min(solver.upper_limits()[i] - 0.02, seed[i]));
    }
    const auto solution = solver.solve(target, target_orientation, seed, "pose");
    EXPECT_TRUE(solution.success) << solution.message;
    EXPECT_LE(solution.position_error, 1e-4);
    EXPECT_LE(solution.orientation_error, 1e-3);
    if (!solution.success) {
      continue;
    }
    Eigen::Vector3d reached;
    Eigen::Quaterniond reached_orientation;
    ASSERT_TRUE(solver.compute_fk(solution.positions, reached, reached_orientation, error))
      << error;
    EXPECT_LE((reached - target).norm(), 2e-4);
    EXPECT_LE(QuaternionAngle(reached_orientation, target_orientation), 2e-3);
  }
}

TEST(IkSolver, PoseModeAcceptsNegativeQuaternionRepresentation)
{
  auto solver = MakeSolver();
  const std::vector<double> goal = {0.2, 0.3, -0.3, 0.25, 0.1};
  Eigen::Vector3d target;
  Eigen::Quaterniond target_orientation;
  std::string error;
  ASSERT_TRUE(solver.compute_fk(goal, target, target_orientation, error)) << error;
  const Eigen::Quaterniond negated(-target_orientation.w(), -target_orientation.x(),
    -target_orientation.y(), -target_orientation.z());
  const auto solution = solver.solve(target, negated, goal, "pose");
  EXPECT_TRUE(solution.success) << solution.message;
  EXPECT_LE(solution.position_error, 1e-4);
  EXPECT_LE(solution.orientation_error, 1e-3);
}

TEST(IkSolver, UnreachableTargetFailsWithoutPositions)
{
  auto solver = MakeSolver();
  const Eigen::Vector3d target(2.0, 0.0, 0.0);
  for (const std::string mode : {"position", "pose"}) {
    const auto solution = solver.solve(
      target, Eigen::Quaterniond::Identity(), {0.0, 0.0, 0.0, 0.0, 0.0}, mode);
    EXPECT_FALSE(solution.success) << "mode " << mode << ": " << solution.message;
    EXPECT_TRUE(solution.positions.empty());
    EXPECT_GT(solution.position_error, 1e-4);
    EXPECT_FALSE(solution.message.empty());
  }
}

TEST(IkSolver, RejectsInvalidRequests)
{
  auto solver = MakeSolver();
  const Eigen::Vector3d target = solver.ready() ? Eigen::Vector3d(0.39, 0.0, 0.23) :
    Eigen::Vector3d::Zero();
  const Eigen::Quaterniond identity = Eigen::Quaterniond::Identity();

  auto invalid_mode = solver.solve(target, identity, {0, 0, 0, 0, 0}, "velocity");
  EXPECT_FALSE(invalid_mode.success);
  EXPECT_FALSE(invalid_mode.message.empty());

  auto wrong_seed = solver.solve(target, identity, {0, 0, 0, 0}, "position");
  EXPECT_FALSE(wrong_seed.success);

  auto nan_seed = solver.solve(
    target, identity,
    {0, 0, 0, 0, std::numeric_limits<double>::quiet_NaN()}, "position");
  EXPECT_FALSE(nan_seed.success);

  auto nan_target = solver.solve(
    Eigen::Vector3d(std::numeric_limits<double>::quiet_NaN(), 0.0, 0.23),
    identity, {0, 0, 0, 0, 0}, "position");
  EXPECT_FALSE(nan_target.success);

  auto zero_quaternion = solver.solve(target, Eigen::Quaterniond(0.0, 0.0, 0.0, 0.0),
      {0, 0, 0, 0, 0}, "pose");
  EXPECT_FALSE(zero_quaternion.success);
}

TEST(IkSolver, ReturnedPositionsRespectLimitsAndMargin)
{
  IkSolverOptions options;
  options.joint_limit_margin = 0.05;
  auto solver = MakeSolver(options);
  const std::vector<double> goal = {1.8, -1.5, 1.4, 1.4, 2.5};
  Eigen::Vector3d target;
  Eigen::Quaterniond target_orientation;
  std::string error;
  ASSERT_TRUE(solver.compute_fk(goal, target, target_orientation, error)) << error;
  const auto solution = solver.solve(target, target_orientation,
      {0.0, 0.0, 0.0, 0.0, 0.0}, "position");
  EXPECT_TRUE(solution.success) << solution.message;
  if (solution.success) {
    for (std::size_t i = 0; i < 5; ++i) {
      EXPECT_GE(solution.positions[i], solver.lower_limits()[i] + 0.05 - 1e-9);
      EXPECT_LE(solution.positions[i], solver.upper_limits()[i] - 0.05 + 1e-9);
    }
  }
}

TEST(IkSolver, InitializeRejectsBadUrdfOrChain)
{
  IkSolver solver;
  std::string error;
  EXPECT_FALSE(solver.initialize("/no/such/file.urdf", IkSolverOptions(), error));
  EXPECT_FALSE(error.empty());

  IkSolverOptions bad_chain;
  bad_chain.base_link = "no_such_base";
  EXPECT_FALSE(solver.initialize(kUrdfPath, bad_chain, error));
  EXPECT_FALSE(error.empty());

  IkSolverOptions bad_margin;
  bad_margin.joint_limit_margin = 10.0;
  EXPECT_FALSE(solver.initialize(kUrdfPath, bad_margin, error));
  EXPECT_FALSE(error.empty());
}

TEST(IkSolver, ComputeFkRejectsBadInput)
{
  auto solver = MakeSolver();
  Eigen::Vector3d position;
  Eigen::Quaterniond orientation;
  std::string error;
  EXPECT_FALSE(solver.compute_fk({0, 0, 0, 0}, position, orientation, error));
  EXPECT_FALSE(error.empty());
  EXPECT_FALSE(solver.compute_fk({0, 0, 0, 0, std::numeric_limits<double>::infinity()},
    position, orientation, error));
}
}  // namespace
