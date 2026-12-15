// Copyright 2026 SO-ARM101 real-follower bring-up.
//
// KDL + Eigen damped-least-squares IK for the 5-DOF SO-101 arm.
// See include/real_bring_up/ik_solver.hpp for the task/frame contract.

#include "real_bring_up/ik_solver.hpp"

#include <kdl/chainfksolverpos_recursive.hpp>
#include <kdl/chainjnttojacsolver.hpp>
#include <kdl/frames.hpp>
#include <kdl/jacobian.hpp>
#include <kdl/jntarray.hpp>
#include <kdl_parser/kdl_parser.hpp>
#include <urdf_parser/urdf_parser.h>

#include <algorithm>
#include <cmath>
#include <limits>
#include <sstream>

namespace real_bring_up
{
namespace
{
bool IsFinite(double value)
{
  return std::isfinite(value);
}

Eigen::Vector3d ToEigen(const KDL::Vector & vector)
{
  return Eigen::Vector3d(vector.x(), vector.y(), vector.z());
}

Eigen::Matrix3d ToEigenRotation(const KDL::Rotation & rotation)
{
  Eigen::Matrix3d matrix;
  matrix.col(0) = ToEigen(rotation.UnitX());
  matrix.col(1) = ToEigen(rotation.UnitY());
  matrix.col(2) = ToEigen(rotation.UnitZ());
  return matrix;
}

Eigen::Vector3d RotationError(
  const Eigen::Matrix3d & current, const Eigen::Matrix3d & target)
{
  // Rotation that takes the current orientation to the target orientation,
  // expressed in the base frame (matches the KDL Jacobian angular rows).
  const Eigen::Matrix3d error_matrix = target * current.transpose();
  const Eigen::AngleAxisd angle_axis(error_matrix);
  if (angle_axis.angle() < 1e-12) {
    return Eigen::Vector3d::Zero();
  }
  return angle_axis.angle() * angle_axis.axis();
}

std::string FormatError(double position_error, double orientation_error)
{
  std::ostringstream stream;
  stream << "position_error=" << position_error << " m, orientation_error="
         << orientation_error << " rad";
  return stream.str();
}
}  // namespace

bool IkSolver::initialize(
  const std::string & urdf_file,
  const IkSolverOptions & options,
  std::string & error)
{
  ready_ = false;
  options_ = options;
  joint_names_.clear();
  lower_limits_.clear();
  upper_limits_.clear();
  chain_ = KDL::Chain();
  error.clear();

  if (urdf_file.empty()) {
    error = "URDF file path is empty";
    return false;
  }
  if (options.base_link.empty() || options.tip_link.empty()) {
    error = "base_link and tip_link must not be empty";
    return false;
  }
  if (!IsFinite(options.position_weight) || options.position_weight <= 0.0 ||
    !IsFinite(options.orientation_weight) || options.orientation_weight < 0.0)
  {
    error = "position_weight must be > 0 and orientation_weight must be >= 0";
    return false;
  }
  if (!IsFinite(options.position_tolerance) || options.position_tolerance <= 0.0 ||
    !IsFinite(options.orientation_tolerance) || options.orientation_tolerance <= 0.0)
  {
    error = "position_tolerance and orientation_tolerance must be finite and > 0";
    return false;
  }
  if (!IsFinite(options.damping) || options.damping <= 0.0) {
    error = "damping must be finite and > 0";
    return false;
  }
  if (!IsFinite(options.max_step) || options.max_step <= 0.0) {
    error = "max_step must be finite and > 0";
    return false;
  }
  if (!IsFinite(options.joint_limit_margin) || options.joint_limit_margin < 0.0) {
    error = "joint_limit_margin must be finite and >= 0";
    return false;
  }
  if (options.max_iterations < 1 || options.max_iterations > 10000) {
    error = "max_iterations must be within [1, 10000]";
    return false;
  }

  KDL::Tree tree;
  if (!kdl_parser::treeFromFile(urdf_file, tree)) {
    error = "failed to parse URDF or build KDL tree from '" + urdf_file + "'";
    return false;
  }
  KDL::Chain chain;
  if (!tree.getChain(options.base_link, options.tip_link, chain)) {
    error = "cannot find KDL chain from '" + options.base_link + "' to '" +
      options.tip_link + "' in '" + urdf_file + "'";
    return false;
  }

  urdf::ModelInterfaceSharedPtr model = urdf::parseURDFFile(urdf_file);
  if (!model) {
    error = "failed to parse URDF model '" + urdf_file + "' for joint limits";
    return false;
  }

  for (unsigned int segment_index = 0; segment_index < chain.getNrOfSegments();
    ++segment_index)
  {
    const KDL::Joint & joint = chain.getSegment(segment_index).getJoint();
    if (joint.getType() == KDL::Joint::None) {
      continue;
    }
    const std::string name = joint.getName();
    const KDL::Joint::JointType joint_type = joint.getType();
    if (joint_type != KDL::Joint::RotAxis && joint_type != KDL::Joint::RotX &&
      joint_type != KDL::Joint::RotY && joint_type != KDL::Joint::RotZ)
    {
      error = "joint '" + name + "' is not a revolute joint; only revolute "
              "joints are supported by this IK solver";
      return false;
    }
    const urdf::JointConstSharedPtr urdf_joint = model->getJoint(name);
    if (!urdf_joint || !urdf_joint->limits) {
      error = "joint '" + name + "' has no URDF limits";
      return false;
    }
    const double lower = urdf_joint->limits->lower;
    const double upper = urdf_joint->limits->upper;
    if (!IsFinite(lower) || !IsFinite(upper) || lower >= upper) {
      error = "joint '" + name + "' has invalid URDF limits";
      return false;
    }
    if (options.joint_limit_margin >= 0.5 * (upper - lower)) {
      error = "joint_limit_margin is too large for joint '" + name + "'";
      return false;
    }
    joint_names_.push_back(name);
    lower_limits_.push_back(lower);
    upper_limits_.push_back(upper);
  }

  if (joint_names_.empty()) {
    error = "the chain from '" + options.base_link + "' to '" + options.tip_link +
      "' has no actuated revolute joints";
    return false;
  }

  chain_ = chain;
  ready_ = true;
  return true;
}

IkSolution IkSolver::solve(
  const Eigen::Vector3d & target_position,
  const Eigen::Quaterniond & target_orientation,
  const std::vector<double> & seed,
  const std::string & mode) const
{
  IkSolution result;
  result.joint_names = joint_names_;

  auto fail = [&](const std::string & message) -> IkSolution {
      result.success = false;
      result.positions.clear();
      result.message = message;
      return result;
    };

  if (!ready_) {
    return fail("IK solver is not initialized");
  }
  if (mode != "position" && mode != "pose") {
    return fail("invalid mode '" + mode + "' (expected 'position' or 'pose')");
  }
  const bool pose_mode = (mode == "pose");
  const std::size_t joint_count = joint_names_.size();

  if (!target_position.allFinite()) {
    return fail("target position is not finite");
  }
  const double quaternion_norm = target_orientation.norm();
  if (!target_orientation.coeffs().allFinite() || quaternion_norm < 1e-9) {
    return fail("target orientation is not a valid quaternion");
  }
  if (seed.size() != joint_count) {
    return fail(
            "seed must contain " + std::to_string(joint_count) + " values (got " +
            std::to_string(seed.size()) + ")");
  }
  for (const double value : seed) {
    if (!IsFinite(value)) {
      return fail("seed contains a non-finite value");
    }
  }
  const Eigen::Quaterniond normalized_target = target_orientation.normalized();
  const Eigen::Matrix3d target_rotation = normalized_target.toRotationMatrix();

  // Active joint limits, shrunk by the configured safety margin.
  std::vector<double> lower(joint_count);
  std::vector<double> upper(joint_count);
  for (std::size_t i = 0; i < joint_count; ++i) {
    lower[i] = lower_limits_[i] + options_.joint_limit_margin;
    upper[i] = upper_limits_[i] - options_.joint_limit_margin;
  }

  KDL::JntArray q(joint_count);
  for (std::size_t i = 0; i < joint_count; ++i) {
    q(i) = std::max(lower[i], std::min(upper[i], seed[i]));
  }

  KDL::ChainFkSolverPos_recursive fk_solver(chain_);
  KDL::ChainJntToJacSolver jacobian_solver(chain_);

  Eigen::Vector3d position_current;
  Eigen::Matrix3d rotation_current;
  Eigen::MatrixXd jacobian;
  Eigen::Vector3d position_error_vector;
  Eigen::Vector3d orientation_error_vector;

  auto evaluate = [&]() -> bool {
      KDL::Frame frame;
      if (fk_solver.JntToCart(q, frame) < 0) {
        return false;
      }
      KDL::Jacobian kdl_jacobian(static_cast<unsigned int>(joint_count));
      if (jacobian_solver.JntToJac(q, kdl_jacobian) < 0) {
        return false;
      }
      jacobian = kdl_jacobian.data;
      position_current = ToEigen(frame.p);
      rotation_current = ToEigenRotation(frame.M);
      position_error_vector = target_position - position_current;
      orientation_error_vector = RotationError(rotation_current, target_rotation);
      return position_error_vector.allFinite() &&
             orientation_error_vector.allFinite() &&
             jacobian.allFinite();
    };

  bool converged = false;
  int iterations = 0;
  for (int iteration = 0; iteration <= options_.max_iterations; ++iteration) {
    if (!evaluate()) {
      return fail("forward kinematics / Jacobian evaluation failed");
    }
    const double position_error = position_error_vector.norm();
    const double orientation_error = orientation_error_vector.norm();
    result.position_error = position_error;
    result.orientation_error = orientation_error;

    const bool position_ok = position_error <= options_.position_tolerance;
    const bool orientation_ok = orientation_error <= options_.orientation_tolerance;
    if (position_ok && (!pose_mode || orientation_ok)) {
      converged = true;
      break;
    }
    if (iteration == options_.max_iterations) {
      break;
    }

    // Weighted damped least squares:
    //   A = W J, b = W e, dq = A^T (A A^T + lambda^2 I)^-1 b
    const int task_rows = pose_mode ? 6 : 3;
    Eigen::MatrixXd A = Eigen::MatrixXd::Zero(task_rows, static_cast<int>(joint_count));
    Eigen::VectorXd b = Eigen::VectorXd::Zero(task_rows);
    A.block(0, 0, 3, static_cast<int>(joint_count)) =
      options_.position_weight * jacobian.block(0, 0, 3, static_cast<int>(joint_count));
    b.segment<3>(0) = options_.position_weight * position_error_vector;
    if (pose_mode) {
      A.block(3, 0, 3, static_cast<int>(joint_count)) =
        options_.orientation_weight * jacobian.block(3, 0, 3, static_cast<int>(joint_count));
      b.segment<3>(3) = options_.orientation_weight * orientation_error_vector;
    }

    Eigen::MatrixXd normal = A * A.transpose();
    normal.diagonal().array() += options_.damping * options_.damping;
    const Eigen::VectorXd y = normal.ldlt().solve(b);
    Eigen::VectorXd delta = A.transpose() * y;
    if (!delta.allFinite()) {
      return fail("IK linear solve produced non-finite joint increments");
    }

    const double max_abs_delta = delta.cwiseAbs().maxCoeff();
    if (max_abs_delta > options_.max_step) {
      delta *= options_.max_step / max_abs_delta;
    }

    for (std::size_t i = 0; i < joint_count; ++i) {
      const double candidate = q(static_cast<unsigned int>(i)) + delta(static_cast<int>(i));
      q(static_cast<unsigned int>(i)) = std::max(lower[i], std::min(upper[i], candidate));
    }
    ++iterations;
  }

  if (!evaluate()) {
    return fail("final forward kinematics evaluation failed");
  }
  result.position_error = position_error_vector.norm();
  result.orientation_error = orientation_error_vector.norm();
  result.success = converged;
  if (!converged) {
    result.positions.clear();
    result.message = "IK did not converge within " + std::to_string(iterations) +
      " iterations (" + FormatError(result.position_error, result.orientation_error) + ")";
    return result;
  }

  result.positions.resize(joint_count);
  for (std::size_t i = 0; i < joint_count; ++i) {
    result.positions[i] = q(static_cast<unsigned int>(i));
  }
  result.message = "IK converged in " + std::to_string(iterations) + " iterations (" +
    FormatError(result.position_error, result.orientation_error) + ")";
  return result;
}

bool IkSolver::compute_fk(
  const std::vector<double> & positions,
  Eigen::Vector3d & position,
  Eigen::Quaterniond & orientation,
  std::string & error) const
{
  error.clear();
  if (!ready_) {
    error = "IK solver is not initialized";
    return false;
  }
  if (positions.size() != joint_names_.size()) {
    error = "positions must contain " + std::to_string(joint_names_.size()) +
      " values (got " + std::to_string(positions.size()) + ")";
    return false;
  }
  KDL::JntArray q(static_cast<unsigned int>(joint_names_.size()));
  for (std::size_t i = 0; i < joint_names_.size(); ++i) {
    if (!IsFinite(positions[i])) {
      error = "positions contain a non-finite value";
      return false;
    }
    q(static_cast<unsigned int>(i)) = positions[i];
  }
  KDL::ChainFkSolverPos_recursive fk_solver(chain_);
  KDL::Frame frame;
  if (fk_solver.JntToCart(q, frame) < 0) {
    error = "forward kinematics failed";
    return false;
  }
  position = ToEigen(frame.p);
  double qx = 0.0, qy = 0.0, qz = 0.0, qw = 1.0;
  frame.M.GetQuaternion(qx, qy, qz, qw);
  orientation = Eigen::Quaterniond(qw, qx, qy, qz);
  orientation.normalize();
  return true;
}

}  // namespace real_bring_up
