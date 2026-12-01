cmake_minimum_required(VERSION 3.16)
project(bring_up)

if(NOT CMAKE_CXX_STANDARD)
  set(CMAKE_CXX_STANDARD 17)
  set(CMAKE_CXX_STANDARD_REQUIRED ON)
endif()

find_package(ament_cmake REQUIRED)
find_package(rclcpp REQUIRED)
find_package(std_msgs REQUIRED)
find_package(sensor_msgs REQUIRED)
find_package(geometry_msgs REQUIRED)
find_package(gazebo_msgs REQUIRED)
find_package(gazebo_dev REQUIRED)
find_package(gazebo_ros REQUIRED)
find_package(ament_index_cpp REQUIRED)

# ---------------------------------------------------------------------------
# Gazebo system plugin: joint position servo + /joint_states publisher.
# Loaded by gzserver with: -s libso101_control.so
# ---------------------------------------------------------------------------
add_library(so101_control SHARED src/so101_control.cpp)
ament_target_dependencies(so101_control
  rclcpp
  sensor_msgs
  gazebo_dev
  gazebo_ros
)
target_compile_options(so101_control PRIVATE -Wall -Wextra)
install(TARGETS so101_control
  LIBRARY DESTINATION lib
)

# ---------------------------------------------------------------------------
# C++ node that spawns the SO-101 URDF into Gazebo (replaces spawn_entity.py)
# ---------------------------------------------------------------------------
add_executable(spawn_robot src/spawn_robot.cpp)
ament_target_dependencies(spawn_robot
  rclcpp
  gazebo_msgs
  ament_index_cpp
)
target_compile_options(spawn_robot PRIVATE -Wall -Wextra)
install(TARGETS spawn_robot
  DESTINATION lib/${PROJECT_NAME}
)

# ---------------------------------------------------------------------------
# Launch files, RViz configuration and the robot/world resources that live
# next to this package (../../robot, ../../world).
# ---------------------------------------------------------------------------
install(DIRECTORY launch config DESTINATION share/${PROJECT_NAME})
install(DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}/../world DESTINATION share/${PROJECT_NAME})
install(DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}/../robot DESTINATION share/${PROJECT_NAME})

ament_package()
