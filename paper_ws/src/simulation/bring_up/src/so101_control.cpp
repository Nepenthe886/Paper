// Copyright 2026 SO-101 simulation bring-up.
//
// Gazebo Classic 11 *system* plugin implementing the SO-101 simulation core:
//
//   * automatic model discovery (no hard-coded entity name),
//   * rate-limited position servo on the six actuated joints driven by
//     /joint_commands,
//   * sensor_msgs/msg/JointState published on /joint_states at 50 Hz of
//     simulated time.
//
// Loaded from the gzserver command line (not from the world SDF):
//
//   gzserver -s libgazebo_ros_init.so -s libgazebo_ros_factory.so
//            -s libso101_control.so <world>
//
// The ROS node is provided by gazebo_ros::Node::Get(); libgazebo_ros_init.so
// owns the executor that spins it, so no spinning happens here.
//
// CONTROL NOTE ---------------------------------------------------------------
// Control law: a rate-limited position servo built on physics::Joint::SetPosition().
//
// Why not an effort (torque) servo? Verified experimentally in this exact
// Gazebo/ODE setup:
//   * Joint::SetVelocity() + SetParam("fmax") stores a velocity target but
//     produces no motor torque, so the arm simply falls under gravity.
//   * A torque PID (Joint::SetForce()) is numerically stable on the shoulder/
//     elbow but chatter/blows up on the wrist/gripper joints: Gazebo Classic
//     does not model the STS3215 motor armature (MuJoCo's model uses
//     armature 0.028 kg*m^2), so those link inertias are ~1e-5 kg*m^2 and a
//     1 ms explicit integration cannot damp a torque loop on them.
// A rate-limited position servo is exact, smooth and stable for every joint,
// which is what a visualization/data-collection environment needs.  The Gazebo
// physics engine still simulates the rest of the world (gravity, contacts of
// other bodies), but the arm itself is kinematically commanded.
//
// Gravity compensation: gravity is switched off for the robot links so that
// the servo does not have to fight a gravity-driven fall between two position
// updates.  This emulates a perfect gravity-compensation controller; the arm
// still reacts to contacts (forces from other bodies), just not to gravity.
//
// Historical note: the earlier implementations (ODE velocity motor, then an
// effort PID) were both rejected for the reasons above; do not "fix" the servo
// back to SetVelocity()/SetForce() without modelling the motor armature.

#include <gazebo/common/Events.hh>
#include <gazebo/common/Time.hh>
#include <gazebo/common/UpdateInfo.hh>
#include <gazebo/gazebo.hh>
#include <gazebo/physics/Joint.hh>
#include <gazebo/physics/Model.hh>
#include <gazebo/physics/World.hh>
#include <gazebo/physics/physics.hh>

#include <gazebo_ros/node.hpp>

#include <rclcpp/rclcpp.hpp>
#include <sensor_msgs/msg/joint_state.hpp>

#include <algorithm>
#include <array>
#include <cstddef>
#include <exception>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

namespace
{
using JointState = sensor_msgs::msg::JointState;

constexpr std::size_t kNumJoints = 6;

// Contract order used by both /joint_commands and /joint_states.
constexpr const char * kJointNames[kNumJoints] = {
  "shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"};

// Rate-limited position servo constants.
constexpr double kServoVelocity = 2.5;   // rad/s, maximum joint speed
constexpr double kMaxControlStep = 0.05; // s, larger => sim was paused/reset

// 50 Hz expressed in simulated seconds.
constexpr double kPublishPeriod = 0.02;

/// \brief Index of a joint in the contract order, -1 when unknown.
int JointIndexFromName(const std::string & _name)
{
  for (std::size_t i = 0; i < kNumJoints; ++i) {
    if (_name == kJointNames[i]) {
      return static_cast<int>(i);
    }
  }
  return -1;
}
}  // namespace

namespace so101_sim
{
/// \brief System plugin: joint servo + /joint_states publisher for the SO-101.
class ControlPlugin : public gazebo::SystemPlugin
{
public:
  ControlPlugin() = default;
  ~ControlPlugin() override
  {
    this->Teardown();
    this->node_.reset();
  }

  // SystemPlugin interface ---------------------------------------------------
  void Load(int _argc, char **_argv) override
  {
    // Everything interesting depends on the world, which does not exist yet
    // while system plugins are loaded from the command line.
    (void)_argc;
    (void)_argv;
  }

  /// Called after the world has been loaded. Note that Gazebo Classic calls
  /// SystemPlugin::Init() *before* the world exists (physics::get_world()
  /// throws "no worlds" at this point and an uncaught exception kills
  /// gzserver), so the world handle is resolved lazily from the first
  /// world-update callback instead.
  void Init() override
  {
    if (this->setup_done_) {
      return;
    }
    this->node_ = gazebo_ros::Node::Get();
    if (!this->node_) {
      gzerr << "[so101_control] Could not get a gazebo_ros::Node.\n";
      return;
    }
    this->Setup();
    RCLCPP_INFO(
      this->node_->get_logger(),
      "[so101_control] loaded: publishing /joint_states at 50 Hz "
      "(sim time), following /joint_commands with a rate-limited position servo");
  }

  /// World reset: tear the ROS plumbing down and rebuild it, then let the
  /// model be re-discovered by OnUpdate().
  void Reset() override
  {
    this->Teardown();
    this->model_.reset();
    this->joints_.clear();
    this->incomplete_warned_ = false;
    this->has_published_ = false;
    this->last_control_sim_sec_ = 0.0;
    if (!this->node_) {
      this->node_ = gazebo_ros::Node::Get();
    }
    if (this->node_) {
      this->Setup();
      RCLCPP_INFO(this->node_->get_logger(), "[so101_control] reset: waiting for the model again");
    }
  }

private:
  /// \brief Resolve the world handle (throwing when the world does not exist
  /// yet, which is the case while Init() runs).
  bool EnsureWorld()
  {
    if (this->world_) {
      return true;
    }
    try {
      this->world_ = gazebo::physics::get_world();
    } catch (const std::exception &) {
      this->world_.reset();
    }
    return static_cast<bool>(this->world_);
  }

  /// Create publisher/subscriber and the world-update connection.
  void Setup()
  {
    this->publisher_ = this->node_->create_publisher<JointState>("/joint_states", rclcpp::QoS(20));
    this->subscription_ = this->node_->create_subscription<JointState>(
      "/joint_commands", rclcpp::QoS(10),
      std::bind(&ControlPlugin::OnJointCommand, this, std::placeholders::_1));
    this->update_connection_ = gazebo::event::Events::ConnectWorldUpdateBegin(
      std::bind(&ControlPlugin::OnUpdate, this, std::placeholders::_1));
    this->setup_done_ = true;
  }

  /// Drop subscriber, publisher and event connection.
  void Teardown()
  {
    if (this->subscription_) {
      this->subscription_.reset();
    }
    if (this->publisher_) {
      this->publisher_.reset();
    }
    if (this->update_connection_) {
      this->update_connection_.reset();
    }
    this->setup_done_ = false;
  }

  /// Look for the first model that owns the six actuated joints. The entity
  /// name is deliberately not hard-coded so that whatever the spawner calls
  /// the robot keeps working.
  bool BindModel()
  {
    if (!this->world_ || !this->node_) {
      return false;
    }

    for (const auto & model : this->world_->Models()) {
      if (!model) {
        continue;
      }
      if (!model->GetJoint("shoulder_pan")) {
        // Not the arm; keep scanning.
        continue;
      }

      std::array<gazebo::physics::JointPtr, kNumJoints> joints;
      bool complete = true;
      for (std::size_t i = 0; i < kNumJoints; ++i) {
        joints[i] = model->GetJoint(kJointNames[i]);
        if (!joints[i]) {
          complete = false;
          break;
        }
      }
      if (!complete) {
        if (!this->incomplete_warned_) {
          this->incomplete_warned_ = true;
          RCLCPP_WARN(
            this->node_->get_logger(),
            "[so101_control] model '%s' has a 'shoulder_pan' joint but not all six "
            "actuated joints; skipping it", model->GetName().c_str());
        }
        continue;
      }

      this->model_ = model;
      this->joints_.assign(joints.begin(), joints.end());
      // The position servo is an idealised joint servo.  Disable gravity for
      // the robot links so the servos do not have to fight a gravity-driven
      // fall between two position updates (Gazebo Classic has no motor
      // armature model, see the note at the top of this file).  This is the
      // simulation equivalent of a perfect gravity compensation controller;
      // contacts with other bodies still produce forces on the arm.
      for (const auto & link : model->GetLinks()) {
        if (link) {
          link->SetGravityMode(false);
        }
      }
      {
        // Start from (and therefore hold) the pose the arm was spawned in.
        std::lock_guard<std::mutex> lock(this->q_des_mutex_);
        for (std::size_t i = 0; i < kNumJoints; ++i) {
          this->q_des_[i] = joints[i]->Position(0);
        }
      }
        this->has_published_ = false;
      this->last_pub_sim_sec_ = 0.0;
      this->last_control_sim_sec_ = 0.0;
      RCLCPP_INFO(
        this->node_->get_logger(),
        "[so101_control] bound to model '%s' (%zu joints), holding spawn pose",
        model->GetName().c_str(), kNumJoints);
      return true;
    }
    return false;
  }

  /// Per-physics-step: position servo + 50 Hz /joint_states.
  void OnUpdate(const gazebo::common::UpdateInfo & _info)
  {
    (void)_info;
    if (!this->node_ || !this->publisher_) {
      return;
    }
    if (!this->world_ && !this->EnsureWorld()) {
      RCLCPP_INFO_THROTTLE(
        this->node_->get_logger(), *this->node_->get_clock(), 1000,
        "[so101_control] waiting for the world to be created ...");
      return;
    }

    if (!this->model_ || this->joints_.size() != kNumJoints) {
      if (!this->BindModel()) {
        // Low-frequency (<= 1 Hz) waiting log; the robot may simply not be
        // spawned yet.
        RCLCPP_INFO_THROTTLE(
          this->node_->get_logger(), *this->node_->get_clock(), 1000,
          "[so101_control] waiting for a model with joint 'shoulder_pan' ...");
        return;
      }
    }

    const gazebo::common::Time sim_time = this->world_->SimTime();
    const double now_sec = sim_time.Double();

    // Publish on simulated time so the rate is exactly 50 Hz of sim time and
    // nothing happens while the world is paused (sim time does not advance).
    if (!this->has_published_ || (now_sec - this->last_pub_sim_sec_) >= kPublishPeriod) {
      this->PublishJointStates(sim_time);
      this->last_pub_sim_sec_ = now_sec;
      this->has_published_ = true;
    }

    // Simulated-time step for the integrator; 0 while paused or on reset.
    double dt = now_sec - this->last_control_sim_sec_;
    if (!(dt > 0.0) || dt > kMaxControlStep) {
      dt = 0.0;
    }
    this->last_control_sim_sec_ = now_sec;

    double desired[kNumJoints];
    {
      std::lock_guard<std::mutex> lock(this->q_des_mutex_);
      for (std::size_t i = 0; i < kNumJoints; ++i) {
        desired[i] = this->q_des_[i];
      }
    }

    // Rate-limited position servo.  Each physics step the joint is moved
    // towards the target by at most kServoVelocity * dt, which yields smooth,
    // numerically exact tracking and holds the pose when no command is given.
    for (std::size_t i = 0; i < kNumJoints; ++i) {
      const auto & joint = this->joints_[i];
      if (!joint) {
        continue;
      }
      double target = desired[i];
      const double lower = joint->LowerLimit(0);
      const double upper = joint->UpperLimit(0);
      if (upper > lower + 1e-6) {
        target = std::clamp(target, lower, upper);
      }

      const double position = joint->Position(0);
      double step = target - position;
      if (dt > 0.0) {
        const double max_step = kServoVelocity * dt;
        step = std::clamp(step, -max_step, max_step);
      } else {
        step = 0.0;
      }
      joint->SetPosition(0, position + step);
      joint->SetForce(0, 0.0);  // pure kinematic servo: no residual torque
      this->servo_rate_[i] = dt > 0.0 ? step / dt : 0.0;
    }

  }

  /// Build and publish one JointState message from the live joint state.
  void PublishJointStates(const gazebo::common::Time & _sim_time)
  {
    JointState msg;
    msg.header.stamp = rclcpp::Time(
      static_cast<int64_t>(_sim_time.sec), static_cast<uint64_t>(_sim_time.nsec));
    // frame_id intentionally left empty (robot_state_publisher owns the TF side).
    msg.name.assign(kJointNames, kJointNames + kNumJoints);
    msg.position.resize(kNumJoints, 0.0);
    msg.velocity.resize(kNumJoints, 0.0);
    msg.effort.resize(kNumJoints, 0.0);
    for (std::size_t i = 0; i < kNumJoints; ++i) {
      const auto & joint = this->joints_[i];
      msg.position[i] = joint->Position(0);
      msg.velocity[i] = this->servo_rate_[i];
      msg.effort[i] = joint->GetForce(0);
    }
    this->publisher_->publish(msg);
  }

  /// /joint_commands callback: update the desired joint positions.
  void OnJointCommand(const JointState::SharedPtr _msg)
  {
    if (!_msg || !this->node_) {
      return;
    }

    bool first_command = false;
    {
      std::lock_guard<std::mutex> lock(this->q_des_mutex_);
      if (_msg->name.empty()) {
        // No names: positions are in contract order.
        const std::size_t count = std::min<std::size_t>(_msg->position.size(), kNumJoints);
        for (std::size_t i = 0; i < count; ++i) {
          this->q_des_[i] = _msg->position[i];
        }
      } else {
        const std::size_t count = std::min<std::size_t>(_msg->name.size(), _msg->position.size());
        for (std::size_t i = 0; i < count; ++i) {
          const int index = JointIndexFromName(_msg->name[i]);
          if (index < 0) {
            continue;  // Unknown joint name: ignore it.
          }
          this->q_des_[static_cast<std::size_t>(index)] = _msg->position[i];
        }
      }
      if (!this->has_command_) {
        this->has_command_ = true;
        first_command = true;
      }
    }

    if (first_command) {
      RCLCPP_INFO(
        this->node_->get_logger(),
        "[so101_control] first /joint_commands received, following it");
    }
  }

  // Gazebo / ROS handles.
  gazebo::physics::WorldPtr world_;
  gazebo::physics::ModelPtr model_;
  std::vector<gazebo::physics::JointPtr> joints_;

  gazebo_ros::Node::SharedPtr node_;
  rclcpp::Publisher<JointState>::SharedPtr publisher_;
  rclcpp::Subscription<JointState>::SharedPtr subscription_;
  gazebo::event::ConnectionPtr update_connection_;

  // Servo target state, guarded because the ROS executor thread writes it
  // while the physics thread reads it.
  std::mutex q_des_mutex_;
  std::array<double, kNumJoints> q_des_{};
  bool has_command_ = false;

  // Publication pacing, driven by simulated time only.
  bool has_published_ = false;
  double last_pub_sim_sec_ = 0.0;
  double last_control_sim_sec_ = 0.0;

  // Rate applied by the position servo on the last step, published as the
  // JointState velocity field.
  std::array<double, kNumJoints> servo_rate_{};
  bool setup_done_ = false;
  bool incomplete_warned_ = false;
};
}  // namespace so101_sim

GZ_REGISTER_SYSTEM_PLUGIN(so101_sim::ControlPlugin)
