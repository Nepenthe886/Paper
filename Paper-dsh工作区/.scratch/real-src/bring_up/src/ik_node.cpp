// Copyright 2026 SO-ARM101 real-follower bring-up.
//
// ik_node: inverse kinematics for the SO-101 5-DOF arm, plus smooth joint-space
// execution through the existing ROS 2 interfaces.
//
//   /ik/solve   (real_bring_up/srv/SolveIK)  pure IK solve, no motion
//   /ik_target  (geometry_msgs/PoseStamped)  solve + smooth motion:
//        - target pose is expressed in `base_link` (frame_id "" or "base_link")
//        - seed = current /joint_states arm positions
//        - on success, quintic joint interpolation from the current arm joints
//          to the IK solution, published at command_rate_hz to /joint_commands
//          (only the five arm joints are written; the gripper is untouched)
//        - if the solve fails, nothing is executed and the current motion (if
//          any) is left running
//   /joint_states (sub)  current simulation follower joint positions
//   /joint_commands (pub) target positions consumed by the Gazebo plugin
//                         (the real follower mirrors /joint_states via
//                         follower_bridge, so it follows the IK motion too)
//
// Task-space modes:
//   "position" (default): XYZ target in base_link; orientation ignored.
//   "pose": weighted 6D target; succeeds only if both position and orientation
//           tolerances are met (the arm is 5-DOF, so arbitrary 6D poses are
//           generally unreachable).  The service lets each request choose its
//           own mode; /ik_target uses the node parameter task_mode.
//
// The chain is base_link -> gripper_frame_link (5 active joints); see
// docs/IK.md for usage, parameters and safety notes.

#include "real_bring_up/ik_solver.hpp"
#include "real_bring_up/srv/solve_ik.hpp"

#include <rclcpp/rclcpp.hpp>
#include <ament_index_cpp/get_package_share_directory.hpp>
#include <geometry_msgs/msg/pose_stamped.hpp>
#include <sensor_msgs/msg/joint_state.hpp>

#include <Eigen/Geometry>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdint>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

namespace real_bring_up
{
namespace
{
using SolveIK = real_bring_up::srv::SolveIK;
using JointState = sensor_msgs::msg::JointState;
using PoseStamped = geometry_msgs::msg::PoseStamped;

constexpr const char * kBaseFrame = "base_link";
constexpr double kQuaternionEpsilon = 1e-6;
}  // namespace

class IkNode : public rclcpp::Node
{
public:
  IkNode()
  : Node("ik_node")
  {
    declare_parameters();
    read_and_validate_parameters();
    load_solver();

    command_publisher_ = this->create_publisher<JointState>(
      command_topic_, rclcpp::QoS(10));
    joint_state_subscription_ = this->create_subscription<JointState>(
      joint_states_topic_, rclcpp::QoS(20),
      std::bind(&IkNode::OnJointState, this, std::placeholders::_1));
    target_subscription_ = this->create_subscription<PoseStamped>(
      target_topic_, rclcpp::QoS(10),
      std::bind(&IkNode::OnTarget, this, std::placeholders::_1));
    solve_service_ = this->create_service<SolveIK>(
      "/ik/solve",
      std::bind(
        &IkNode::HandleSolve, this, std::placeholders::_1, std::placeholders::_2));

    motion_timer_ = this->create_wall_timer(
      std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::duration<double>(1.0 / command_rate_hz_)),
      std::bind(&IkNode::OnMotionTimer, this));

    std::string limits_text;
    char buffer[160];
    for (std::size_t i = 0; i < solver_.joint_names().size(); ++i) {
      std::snprintf(
        buffer, sizeof(buffer), "%s%s[%.3f, %.3f]",
        i == 0 ? "" : " ", solver_.joint_names()[i].c_str(),
        solver_.lower_limits()[i], solver_.upper_limits()[i]);
      limits_text += buffer;
    }
    RCLCPP_INFO(
      this->get_logger(),
      "[ik_node] chain %s -> %s, active joints: %s",
      solver_.base_link().c_str(), solver_.tip_link().c_str(), limits_text.c_str());
    RCLCPP_INFO(
      this->get_logger(),
      "[ik_node] target pose frame: %s (world/spawn offsets are not used); "
      "default task_mode=%s; service /ik/solve; execute topic %s; commands %s; "
      "joint states %s",
      kBaseFrame, task_mode_.c_str(), target_topic_.c_str(), command_topic_.c_str(),
      joint_states_topic_.c_str());
    RCLCPP_INFO(
      this->get_logger(),
      "[ik_node] tolerances: position=%.6g m, orientation=%.6g rad; weights: "
      "position=%.3f, orientation=%.3f; execution: max_joint_speed=%.3f rad/s, "
      "min_move_duration=%.3f s, command_rate=%.1f Hz",
      position_tolerance_, orientation_tolerance_, position_weight_, orientation_weight_,
      max_joint_speed_, min_move_duration_, command_rate_hz_);
    RCLCPP_INFO(
      this->get_logger(),
      "[ik_node] 5-DOF arm: use mode 'position' (XYZ) for general targets, or "
      "mode 'pose' only for poses on the reachable manifold; unsuccessful solves never move");
  }

  ~IkNode() override
  {
    if (motion_active_) {
      RCLCPP_WARN(
        this->get_logger(),
        "[ik_node] shutting down while a motion is in progress; the last published "
        "/joint_commands target remains in effect");
    }
  }

private:
  void declare_parameters()
  {
    this->declare_parameter<std::string>("urdf_file", "");
    this->declare_parameter<std::string>("base_link", "base_link");
    this->declare_parameter<std::string>("tip_link", "gripper_frame_link");
    this->declare_parameter<std::string>("task_mode", "position");
    this->declare_parameter<double>("position_weight", 1.0);
    this->declare_parameter<double>("orientation_weight", 1.0);
    this->declare_parameter<double>("position_tolerance", 1e-4);
    this->declare_parameter<double>("orientation_tolerance", 1e-3);
    this->declare_parameter<double>("damping", 0.05);
    this->declare_parameter<double>("max_step", 0.2);
    this->declare_parameter<double>("joint_limit_margin", 0.01);
    this->declare_parameter<std::int64_t>("max_iterations", 100);
    this->declare_parameter<double>("max_joint_speed", 0.4);
    this->declare_parameter<double>("min_move_duration", 0.5);
    this->declare_parameter<double>("command_rate_hz", 50.0);
    this->declare_parameter<std::string>("joint_states_topic", "/joint_states");
    this->declare_parameter<std::string>("command_topic", "/joint_commands");
    this->declare_parameter<std::string>("target_topic", "/ik_target");
  }

  void read_and_validate_parameters()
  {
    urdf_file_ = this->get_parameter("urdf_file").as_string();
    base_link_ = this->get_parameter("base_link").as_string();
    tip_link_ = this->get_parameter("tip_link").as_string();
    task_mode_ = this->get_parameter("task_mode").as_string();
    position_weight_ = this->get_parameter("position_weight").as_double();
    orientation_weight_ = this->get_parameter("orientation_weight").as_double();
    position_tolerance_ = this->get_parameter("position_tolerance").as_double();
    orientation_tolerance_ = this->get_parameter("orientation_tolerance").as_double();
    damping_ = this->get_parameter("damping").as_double();
    max_step_ = this->get_parameter("max_step").as_double();
    joint_limit_margin_ = this->get_parameter("joint_limit_margin").as_double();
    max_iterations_ = static_cast<int>(this->get_parameter("max_iterations").as_int());
    max_joint_speed_ = this->get_parameter("max_joint_speed").as_double();
    min_move_duration_ = this->get_parameter("min_move_duration").as_double();
    command_rate_hz_ = this->get_parameter("command_rate_hz").as_double();
    joint_states_topic_ = this->get_parameter("joint_states_topic").as_string();
    command_topic_ = this->get_parameter("command_topic").as_string();
    target_topic_ = this->get_parameter("target_topic").as_string();

    if (urdf_file_.empty()) {
      try {
        urdf_file_ = ament_index_cpp::get_package_share_directory("bring_up") +
          "/robot/so101_new_calib_camera.urdf";
      } catch (const std::exception & error) {
        throw std::runtime_error(
                "parameter 'urdf_file' is empty and the bring_up package share could not be "
                "located (" + std::string(error.what()) + "); pass urdf_file:=/abs/path.urdf");
      }
    }
    if (base_link_.empty() || tip_link_.empty()) {
      throw std::runtime_error("base_link and tip_link must not be empty");
    }
    if (task_mode_ != "position" && task_mode_ != "pose") {
      throw std::runtime_error("task_mode must be 'position' or 'pose'");
    }
    if (!std::isfinite(position_weight_) || position_weight_ <= 0.0 ||
      !std::isfinite(orientation_weight_) || orientation_weight_ < 0.0)
    {
      throw std::runtime_error("position_weight must be > 0 and orientation_weight >= 0");
    }
    if (!std::isfinite(position_tolerance_) || position_tolerance_ <= 0.0 ||
      !std::isfinite(orientation_tolerance_) || orientation_tolerance_ <= 0.0)
    {
      throw std::runtime_error("position_tolerance and orientation_tolerance must be > 0");
    }
    if (!std::isfinite(damping_) || damping_ <= 0.0) {
      throw std::runtime_error("damping must be > 0");
    }
    if (!std::isfinite(max_step_) || max_step_ <= 0.0) {
      throw std::runtime_error("max_step must be > 0");
    }
    if (!std::isfinite(joint_limit_margin_) || joint_limit_margin_ < 0.0) {
      throw std::runtime_error("joint_limit_margin must be >= 0");
    }
    if (max_iterations_ < 1 || max_iterations_ > 10000) {
      throw std::runtime_error("max_iterations must be within [1, 10000]");
    }
    if (!std::isfinite(max_joint_speed_) || max_joint_speed_ < 0.01 ||
      max_joint_speed_ > 5.0)
    {
      throw std::runtime_error("max_joint_speed must be within [0.01, 5.0] rad/s");
    }
    if (!std::isfinite(min_move_duration_) || min_move_duration_ < 0.0 ||
      min_move_duration_ > 30.0)
    {
      throw std::runtime_error("min_move_duration must be within [0, 30] s");
    }
    if (!std::isfinite(command_rate_hz_) || command_rate_hz_ < 5.0 ||
      command_rate_hz_ > 200.0)
    {
      throw std::runtime_error("command_rate_hz must be within [5, 200] Hz");
    }
    if (joint_states_topic_.empty() || command_topic_.empty() || target_topic_.empty()) {
      throw std::runtime_error("topic names must not be empty");
    }
  }

  void load_solver()
  {
    IkSolverOptions options;
    options.base_link = base_link_;
    options.tip_link = tip_link_;
    options.position_weight = position_weight_;
    options.orientation_weight = orientation_weight_;
    options.position_tolerance = position_tolerance_;
    options.orientation_tolerance = orientation_tolerance_;
    options.damping = damping_;
    options.max_step = max_step_;
    options.joint_limit_margin = joint_limit_margin_;
    options.max_iterations = max_iterations_;

    std::string error;
    if (!solver_.initialize(urdf_file_, options, error)) {
      throw std::runtime_error("cannot initialize IK solver: " + error);
    }
    arm_joint_names_ = solver_.joint_names();
  }

  void OnJointState(const JointState::SharedPtr message)
  {
    if (message->name.size() != message->position.size()) {
      return;
    }
    for (std::size_t i = 0; i < message->name.size(); ++i) {
      if (std::isfinite(message->position[i])) {
        latest_positions_[message->name[i]] = message->position[i];
      }
    }
  }

  bool GetCurrentArmPositions(std::vector<double> & positions) const
  {
    positions.clear();
    positions.reserve(arm_joint_names_.size());
    for (const auto & name : arm_joint_names_) {
      const auto it = latest_positions_.find(name);
      if (it == latest_positions_.end()) {
        return false;
      }
      positions.push_back(it->second);
    }
    return true;
  }

  /// Validate frame/position/action mode and build target pose.  For position
  /// mode a missing/zero quaternion is accepted and replaced by identity (it
  /// is not used); pose mode requires a valid unit quaternion.
  bool PrepareTarget(
    const PoseStamped & target,
    const std::string & mode,
    Eigen::Vector3d & position,
    Eigen::Quaterniond & orientation,
    std::string & error) const
  {
    if (mode != "position" && mode != "pose") {
      error = "invalid mode '" + mode + "' (expected 'position' or 'pose')";
      return false;
    }
    const std::string & frame = target.header.frame_id;
    if (!frame.empty() && frame != kBaseFrame) {
      error = "target frame_id must be empty or '" + std::string(kBaseFrame) +
        "' (got '" + frame + "'); this IK node works in base_link coordinates";
      return false;
    }
    const auto & p = target.pose.position;
    if (!std::isfinite(p.x) || !std::isfinite(p.y) || !std::isfinite(p.z)) {
      error = "target position contains a non-finite value";
      return false;
    }
    position = Eigen::Vector3d(p.x, p.y, p.z);

    const auto & q = target.pose.orientation;
    const auto & c = q;
    const double norm = std::sqrt(c.x * c.x + c.y * c.y + c.z * c.z + c.w * c.w);
    const bool finite = std::isfinite(c.x) && std::isfinite(c.y) &&
      std::isfinite(c.z) && std::isfinite(c.w);
    if (mode == "position" && (!finite || norm < kQuaternionEpsilon)) {
      orientation = Eigen::Quaterniond::Identity();
      return true;
    }
    if (!finite || norm < kQuaternionEpsilon) {
      error = "target orientation is not a valid quaternion (norm=" +
        std::to_string(norm) + "); required for mode 'pose'";
      return false;
    }
    orientation = Eigen::Quaterniond(c.w, c.x, c.y, c.z).normalized();
    return true;
  }

  void HandleSolve(
    const std::shared_ptr<SolveIK::Request> request,
    std::shared_ptr<SolveIK::Response> response)
  {
    response->success = false;
    response->joint_names = arm_joint_names_;
    response->positions.clear();
    response->position_error = 0.0;
    response->orientation_error = 0.0;

    try {
      const std::string mode = request->mode.empty() ? task_mode_ : request->mode;
      Eigen::Vector3d target_position;
      Eigen::Quaterniond target_orientation;
      std::string error;
      if (!PrepareTarget(request->target, mode, target_position, target_orientation, error)) {
        response->message = error;
        RCLCPP_WARN(this->get_logger(), "[ik_node] /ik/solve rejected: %s", error.c_str());
        return;
      }

      std::vector<double> seed;
      if (request->seed.empty()) {
        if (!GetCurrentArmPositions(seed)) {
          response->message =
            "no seed provided and no current /joint_states arm positions are available yet";
          return;
        }
      } else {
        seed.assign(request->seed.begin(), request->seed.end());
      }

      const IkSolution solution = solver_.solve(
        target_position, target_orientation, seed, mode);
      response->success = solution.success;
      response->message = solution.message;
      response->joint_names = solution.joint_names;
      response->positions = solution.positions;
      response->position_error = solution.position_error;
      response->orientation_error = solution.orientation_error;
      if (solution.success) {
        RCLCPP_INFO(
          this->get_logger(),
          "[ik_node] /ik/solve mode=%s OK: %s",
          mode.c_str(), solution.message.c_str());
      } else {
        RCLCPP_WARN(
          this->get_logger(),
          "[ik_node] /ik/solve mode=%s failed: %s",
          mode.c_str(), solution.message.c_str());
      }
    } catch (const std::exception & error) {
      response->success = false;
      response->positions.clear();
      response->message = std::string("internal error: ") + error.what();
      RCLCPP_ERROR(this->get_logger(), "[ik_node] /ik/solve error: %s", error.what());
    }
  }

  void OnTarget(const PoseStamped::SharedPtr target)
  {
    try {
      std::vector<double> start;
      if (!GetCurrentArmPositions(start)) {
        RCLCPP_WARN(
          this->get_logger(),
          "[ik_node] ignoring %s: no current /joint_states arm positions yet "
          "(is the simulation running?)", target_topic_.c_str());
        return;
      }
      Eigen::Vector3d target_position;
      Eigen::Quaterniond target_orientation;
      std::string error;
      if (!PrepareTarget(*target, task_mode_, target_position, target_orientation, error)) {
        RCLCPP_WARN(
          this->get_logger(), "[ik_node] ignoring %s: %s",
          target_topic_.c_str(), error.c_str());
        return;
      }

      const IkSolution solution = solver_.solve(
        target_position, target_orientation, start, task_mode_);
      if (!solution.success) {
        RCLCPP_WARN(
          this->get_logger(),
          "[ik_node] target rejected (mode=%s): %s; no joint commands were changed",
          task_mode_.c_str(), solution.message.c_str());
        return;
      }

      double max_delta = 0.0;
      for (std::size_t i = 0; i < start.size(); ++i) {
        max_delta = std::max(max_delta, std::abs(solution.positions[i] - start[i]));
      }
      motion_start_ = std::chrono::steady_clock::now();
      motion_duration_ = std::max(
        min_move_duration_, max_delta / max_joint_speed_);
      motion_duration_ = std::max(motion_duration_, 1e-3);
      motion_active_ = true;
      motion_q_start_ = start;
      motion_q_goal_ = solution.positions;
      motion_position_error_ = solution.position_error;
      motion_orientation_error_ = solution.orientation_error;

      if (command_publisher_->get_subscription_count() == 0) {
        RCLCPP_WARN(
          this->get_logger(),
          "[ik_node] no subscriber on %s yet; is the simulation running? "
          "The trajectory will still be streamed and may not move the arm",
          command_topic_.c_str());
      }
      RCLCPP_INFO(
        this->get_logger(),
        "[ik_node] accepted target (mode=%s, %s): pos_err=%.6g m, ori_err=%.6g rad, "
        "duration=%.2f s, max |dq|=%.3f rad -> streaming to %s",
        task_mode_.c_str(), solution.message.c_str(), solution.position_error,
        solution.orientation_error, motion_duration_, max_delta, command_topic_.c_str());
    } catch (const std::exception & error) {
      RCLCPP_ERROR(this->get_logger(), "[ik_node] target handling error: %s", error.what());
    }
  }

  void OnMotionTimer()
  {
    if (!motion_active_) {
      return;
    }
    const auto now = std::chrono::steady_clock::now();
    const double elapsed = std::chrono::duration<double>(now - motion_start_).count();
    const double fraction = std::max(0.0, std::min(1.0, elapsed / motion_duration_));
    // Quintic smoothstep: zero velocity and acceleration at both ends.
    const double blend = fraction * fraction * fraction *
      (fraction * (fraction * 6.0 - 15.0) + 10.0);

    JointState command;
    command.header.stamp = this->now();
    command.name = arm_joint_names_;
    command.position.resize(arm_joint_names_.size());
    for (std::size_t i = 0; i < arm_joint_names_.size(); ++i) {
      command.position[i] = motion_q_start_[i] +
        blend * (motion_q_goal_[i] - motion_q_start_[i]);
    }
    command_publisher_->publish(command);

    if (fraction >= 1.0) {
      motion_active_ = false;
      RCLCPP_INFO(
        this->get_logger(),
        "[ik_node] motion finished: target reached (pos_err=%.6g m, ori_err=%.6g rad); "
        "holding final joint target",
        motion_position_error_, motion_orientation_error_);
    }
  }

  // Parameters.
  std::string urdf_file_;
  std::string base_link_;
  std::string tip_link_;
  std::string task_mode_;
  double position_weight_{1.0};
  double orientation_weight_{1.0};
  double position_tolerance_{1e-4};
  double orientation_tolerance_{1e-3};
  double damping_{0.05};
  double max_step_{0.2};
  double joint_limit_margin_{0.01};
  int max_iterations_{100};
  double max_joint_speed_{0.4};
  double min_move_duration_{0.5};
  double command_rate_hz_{50.0};
  std::string joint_states_topic_;
  std::string command_topic_;
  std::string target_topic_;

  IkSolver solver_;
  std::vector<std::string> arm_joint_names_;

  // Current simulation state (all joints published on /joint_states).
  std::map<std::string, double> latest_positions_;

  // ROS interfaces.
  rclcpp::Publisher<JointState>::SharedPtr command_publisher_;
  rclcpp::Subscription<JointState>::SharedPtr joint_state_subscription_;
  rclcpp::Subscription<PoseStamped>::SharedPtr target_subscription_;
  rclcpp::Service<SolveIK>::SharedPtr solve_service_;
  rclcpp::TimerBase::SharedPtr motion_timer_;

  // Joint-space motion state.
  bool motion_active_{false};
  std::chrono::steady_clock::time_point motion_start_;
  double motion_duration_{0.0};
  std::vector<double> motion_q_start_;
  std::vector<double> motion_q_goal_;
  double motion_position_error_{0.0};
  double motion_orientation_error_{0.0};
};

}  // namespace real_bring_up

int main(int argc, char ** argv)
{
  rclcpp::init(argc, argv);
  int exit_code = 0;
  try {
    auto node = std::make_shared<real_bring_up::IkNode>();
    rclcpp::spin(node);
  } catch (const std::exception & error) {
    RCLCPP_FATAL(rclcpp::get_logger("ik_node"), "ik_node failed: %s", error.what());
    exit_code = 1;
  }
  if (rclcpp::ok()) {
    rclcpp::shutdown();
  }
  return exit_code;
}
