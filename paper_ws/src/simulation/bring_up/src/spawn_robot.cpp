// Copyright 2026 SO-101 simulation bring-up.
//
// C++ replacement for gazebo_ros's spawn_entity.py: read a URDF file, expand
// package:// mesh URIs to absolute installed paths and ask the
// gazebo_ros_factory /spawn_entity service to insert the model.
//
// Usage (launch file or command line):
//
//   ros2 run bring_up spawn_robot --ros-args
//     -p urdf:=/abs/path/so101_new_calib_camera.urdf -p z:=0.42
//
// Parameters (all declared with defaults, `urdf` is required):
//   urdf             (string, "")   path of the URDF to spawn
//   entity           (string, "so101")
//   x, y, z          (double, 0.0, 0.0, 0.42)
//   roll, pitch, yaw (double, 0.0)
//   timeout          (double, 60.0) seconds for service waits
//   reference_frame  (string, "world")

#include <ament_index_cpp/get_package_share_directory.hpp>

#include <gazebo_msgs/srv/spawn_entity.hpp>

#include <rclcpp/rclcpp.hpp>

#include <geometry_msgs/msg/quaternion.hpp>

#include <chrono>
#include <cmath>
#include <fstream>
#include <memory>
#include <regex>
#include <set>
#include <sstream>
#include <string>

namespace
{
using SpawnEntity = gazebo_msgs::srv::SpawnEntity;

/// \brief Read a whole file into a string; empty result on failure.
std::string ReadFile(const std::string & _path, std::string & _error)
{
  std::ifstream file(_path, std::ios::binary);
  if (!file.is_open()) {
    _error = "cannot open '" + _path + "'";
    return std::string();
  }
  std::ostringstream buffer;
  buffer << file.rdbuf();
  if (file.bad()) {
    _error = "error while reading '" + _path + "'";
    return std::string();
  }
  return buffer.str();
}

/// \brief Expand every `package://<pkg>/<rest>` URI to the installed absolute
/// path of the package share directory. Unresolvable packages are left
/// untouched (with a warning) so that spawning still has a chance to work.
std::string ExpandPackageUris(const std::string & _xml, const rclcpp::Logger & _logger)
{
  // package://<package>/<path>; the URI is always inside an XML attribute so
  // it stops at the next double quote or whitespace.
  static const std::regex kPackageUri(R"(package://([A-Za-z0-9_-]+)([^"\s]*))");

  std::string expanded;
  expanded.reserve(_xml.size());
  std::string::const_iterator cursor = _xml.cbegin();
  std::set<std::string> warned_packages;

  for (std::sregex_iterator it(_xml.cbegin(), _xml.cend(), kPackageUri), end; it != end; ++it) {
    expanded.append(cursor, it->prefix().second);

    const std::string package = (*it)[1].str();
    const std::string rest = (*it)[2].str();
    try {
      std::string path = ament_index_cpp::get_package_share_directory(package);
      if (!rest.empty() && rest.front() != '/') {
        path += '/';
      }
      path += rest;
      expanded += path;
    } catch (const std::exception & exc) {
      expanded += it->str();
      if (warned_packages.insert(package).second) {
        RCLCPP_WARN(
          _logger, "could not resolve package://%s/... (%s); keeping the URI as is",
          package.c_str(), exc.what());
      }
    }
    cursor = it->suffix().first;
  }
  expanded.append(cursor, _xml.cend());
  return expanded;
}

/// \brief Quaternion from roll/pitch/yaw using the ZYX (yaw-pitch-roll)
/// convention, which is the convention used by URDF/SDF.
geometry_msgs::msg::Quaternion QuaternionFromRpy(double _roll, double _pitch, double _yaw)
{
  const double cr = std::cos(_roll * 0.5);
  const double sr = std::sin(_roll * 0.5);
  const double cp = std::cos(_pitch * 0.5);
  const double sp = std::sin(_pitch * 0.5);
  const double cy = std::cos(_yaw * 0.5);
  const double sy = std::sin(_yaw * 0.5);

  geometry_msgs::msg::Quaternion q;
  q.w = cr * cp * cy + sr * sp * sy;
  q.x = sr * cp * cy - cr * sp * sy;
  q.y = cr * sp * cy + sr * cp * sy;
  q.z = cr * cp * sy - sr * sp * cy;
  return q;
}
}  // namespace

int main(int argc, char ** argv)
{
  rclcpp::init(argc, argv);
  auto node = rclcpp::Node::make_shared("spawn_robot");
  const auto logger = node->get_logger();

  // Declare every parameter with its default (all can be overridden with
  // `--ros-args -p name:=value`, e.g. from a launch file).
  const auto urdf_path = node->declare_parameter<std::string>("urdf", "");
  const auto entity = node->declare_parameter<std::string>("entity", "so101");
  const auto x = node->declare_parameter<double>("x", 0.0);
  const auto y = node->declare_parameter<double>("y", 0.0);
  const auto z = node->declare_parameter<double>("z", 0.42);
  const auto roll = node->declare_parameter<double>("roll", 0.0);
  const auto pitch = node->declare_parameter<double>("pitch", 0.0);
  const auto yaw = node->declare_parameter<double>("yaw", 0.0);
  const auto timeout = node->declare_parameter<double>("timeout", 60.0);
  const auto reference_frame = node->declare_parameter<std::string>("reference_frame", "world");

  if (urdf_path.empty()) {
    RCLCPP_ERROR(logger, "parameter 'urdf' is required (path of the URDF file to spawn)");
    rclcpp::shutdown();
    return 1;
  }

  std::string read_error;
  const std::string urdf_xml = ReadFile(urdf_path, read_error);
  if (urdf_xml.empty()) {
    RCLCPP_ERROR(logger, "failed to read URDF: %s", read_error.c_str());
    rclcpp::shutdown();
    return 1;
  }
  RCLCPP_INFO(logger, "read URDF '%s' (%zu bytes)", urdf_path.c_str(), urdf_xml.size());

  const std::string spawn_xml = ExpandPackageUris(urdf_xml, logger);

  const auto service_timeout = std::chrono::duration<double>(timeout);
  auto client = node->create_client<SpawnEntity>("/spawn_entity");
  RCLCPP_INFO(logger, "waiting for /spawn_entity (timeout %.1f s) ...", timeout);
  if (!client->wait_for_service(service_timeout)) {
    RCLCPP_ERROR(logger, "/spawn_entity is not available (is libgazebo_ros_factory.so loaded?)");
    rclcpp::shutdown();
    return 2;
  }

  auto request = std::make_shared<SpawnEntity::Request>();
  request->name = entity;
  request->xml = spawn_xml;
  request->robot_namespace = "";
  request->initial_pose.position.x = x;
  request->initial_pose.position.y = y;
  request->initial_pose.position.z = z;
  request->initial_pose.orientation = QuaternionFromRpy(roll, pitch, yaw);
  request->reference_frame = reference_frame;

  RCLCPP_INFO(
    logger, "spawning entity '%s' at (%.3f, %.3f, %.3f) in frame '%s'",
    entity.c_str(), x, y, z, reference_frame.c_str());

  auto future = client->async_send_request(request);
  const auto result = rclcpp::spin_until_future_complete(node, future, service_timeout);
  if (result != rclcpp::FutureReturnCode::SUCCESS) {
    if (result == rclcpp::FutureReturnCode::TIMEOUT) {
      RCLCPP_ERROR(logger, "timed out after %.1f s waiting for the /spawn_entity response", timeout);
    } else {
      RCLCPP_ERROR(logger, "interrupted while waiting for the /spawn_entity response");
    }
    rclcpp::shutdown();
    return 3;
  }

  const auto response = future.get();
  if (!response) {
    RCLCPP_ERROR(logger, "/spawn_entity returned an empty response");
    rclcpp::shutdown();
    return 1;
  }
  if (!response->success) {
    RCLCPP_ERROR(
      logger, "failed to spawn entity '%s': %s", entity.c_str(),
      response->status_message.c_str());
    RCLCPP_ERROR(
      logger, "note: an entity with the same name may already exist in the world");
    rclcpp::shutdown();
    return 1;
  }

  RCLCPP_INFO(
    logger, "successfully spawned entity '%s' at (%.3f, %.3f, %.3f): %s",
    entity.c_str(), x, y, z, response->status_message.c_str());
  rclcpp::shutdown();
  return 0;
}
