cmake_minimum_required(VERSION 3.16)
project(real_bring_up)

if(NOT CMAKE_CXX_STANDARD)
  set(CMAKE_CXX_STANDARD 17)
  set(CMAKE_CXX_STANDARD_REQUIRED ON)
endif()

if(CMAKE_COMPILER_IS_GNUCXX OR CMAKE_CXX_COMPILER_ID MATCHES "Clang")
  add_compile_options(-Wall -Wextra -Wpedantic)
endif()

find_package(ament_cmake REQUIRED)
find_package(rclcpp REQUIRED)
find_package(sensor_msgs REQUIRED)
find_package(std_msgs REQUIRED)
find_package(geometry_msgs REQUIRED)
find_package(OpenCV REQUIRED)
find_package(ament_index_cpp REQUIRED)
find_package(kdl_parser REQUIRED)
find_package(urdf REQUIRED)
find_package(Eigen3 REQUIRED)
find_package(rosidl_default_generators REQUIRED)

rosidl_generate_interfaces(${PROJECT_NAME}
  "srv/SolveIK.srv"
  DEPENDENCIES geometry_msgs
)

# ---------------------------------------------------------------------------
# Pure C++ calibration mapping: simulation URDF angle <-> follower reported
# count (inverse of the endpoint calibration).
# ---------------------------------------------------------------------------
add_library(follower_calibration STATIC src/follower_calibration.cpp)
target_include_directories(follower_calibration PUBLIC
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
  $<INSTALL_INTERFACE:include>
)

# ---------------------------------------------------------------------------
# C++ serial bus for the physical follower (STS3215, factory firmware).
# Writes are restricted to allowed RAM motion/control registers.
# ---------------------------------------------------------------------------
add_library(follower_bus STATIC src/follower_bus.cpp)
target_include_directories(follower_bus PUBLIC
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
  $<INSTALL_INTERFACE:include>
)
target_link_libraries(follower_bus PUBLIC pthread)

# ---------------------------------------------------------------------------
# follower_bridge: /joint_states (simulation pose shown by RViz2) -> real
# follower motion commands, with preflight, seeding, telemetry and readback.
# ---------------------------------------------------------------------------
add_executable(follower_bridge src/follower_bridge.cpp)
target_link_libraries(follower_bridge follower_calibration follower_bus)
ament_target_dependencies(follower_bridge rclcpp sensor_msgs std_msgs)
install(TARGETS follower_bridge
  DESTINATION lib/${PROJECT_NAME}
)

# ---------------------------------------------------------------------------
# IK: pure C++ KDL/Eigen damped least squares solver for the 5-DOF arm.
# ---------------------------------------------------------------------------
add_library(ik_solver STATIC src/ik_solver.cpp)
target_include_directories(ik_solver PUBLIC
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
  $<INSTALL_INTERFACE:include>
)
target_link_libraries(ik_solver PUBLIC
  kdl_parser::kdl_parser
  urdf::urdf
  Eigen3::Eigen
)

add_executable(ik_node src/ik_node.cpp)
target_link_libraries(ik_node ik_solver)
ament_target_dependencies(ik_node rclcpp sensor_msgs geometry_msgs ament_index_cpp)
rosidl_get_typesupport_target(cpp_typesupport_target ${PROJECT_NAME} rosidl_typesupport_cpp)
target_link_libraries(ik_node ${cpp_typesupport_target})
install(TARGETS ik_node
  DESTINATION lib/${PROJECT_NAME}
)

# ---------------------------------------------------------------------------
# real_camera: physical USB wrist camera -> /real_camera/image_raw (rgb8) +
# /real_camera/camera_info.  OpenCV V4L2 capture; mock_image for tests.
# ---------------------------------------------------------------------------
add_executable(real_camera src/real_camera.cpp)
target_include_directories(real_camera SYSTEM PRIVATE ${OpenCV_INCLUDE_DIRS})
target_link_libraries(real_camera ${OpenCV_LIBS})
ament_target_dependencies(real_camera rclcpp sensor_msgs std_msgs)
install(TARGETS real_camera
  DESTINATION lib/${PROJECT_NAME}
)

# ---------------------------------------------------------------------------
# Launch files, calibration, udev binding, helper scripts and documentation.
# ---------------------------------------------------------------------------
foreach(resource_dir launch config docs udev scripts)
  if(EXISTS ${CMAKE_CURRENT_SOURCE_DIR}/${resource_dir})
    install(DIRECTORY ${resource_dir} DESTINATION share/${PROJECT_NAME})
  endif()
endforeach()
if(EXISTS ${CMAKE_CURRENT_SOURCE_DIR}/README.md)
  install(FILES README.md DESTINATION share/${PROJECT_NAME})
endif()

# ---------------------------------------------------------------------------
# Tests (no physical hardware required: PTY-emulated follower bus).
# ---------------------------------------------------------------------------
if(BUILD_TESTING)
  find_package(ament_cmake_gtest REQUIRED)

  ament_add_gtest(test_follower_calibration test/test_follower_calibration.cpp)
  if(TARGET test_follower_calibration)
    target_link_libraries(test_follower_calibration follower_calibration)
  endif()

  if(EXISTS ${CMAKE_CURRENT_SOURCE_DIR}/test/test_follower_bus.cpp)
    ament_add_gtest(test_follower_bus test/test_follower_bus.cpp)
    if(TARGET test_follower_bus)
      target_link_libraries(test_follower_bus follower_bus util pthread)
    endif()
  endif()

  if(EXISTS ${CMAKE_CURRENT_SOURCE_DIR}/test/test_ik_solver.cpp)
    get_filename_component(IK_TEST_URDF_PATH
      "${CMAKE_CURRENT_SOURCE_DIR}/../../simulation/robot/so101_new_calib_camera.urdf" ABSOLUTE)
    ament_add_gtest(test_ik_solver test/test_ik_solver.cpp)
    if(TARGET test_ik_solver)
      target_link_libraries(test_ik_solver ik_solver)
      target_compile_definitions(test_ik_solver PRIVATE
        IK_TEST_URDF_PATH="${IK_TEST_URDF_PATH}")
    endif()
  endif()
endif()

ament_package()
