# Copyright 2026 paper_ws RealSense D435 bring-up.
#
# Convenience launch file for the Intel RealSense D435 in this workspace.
# It starts realsense2_camera_node directly (instead of including the upstream
# rs_launch.py) so that:
#
#   * serial_no is passed as a *string* parameter.  A plain numeric serial such
#     as 254622070861 would otherwise be auto-converted to an integer by ROS 2
#     launch and the node rejects it ("parameter 'serial_no' has invalid type").
#     The wrapper's own workaround is an "_" prefix; here ParameterValue keeps
#     the plain serial in the docs and on the command line.
#   * the launch arguments stay short and no "unsupported parameter" warnings
#     from rs_launch.py are printed.
#
# Camera binding:
#   serial_no defaults to 254622070861 (this D435's RealSense serial, as shown
#   by rs-enumerate-devices), so the node always binds to this unit even when
#   another RealSense camera is connected.  realsense2_camera does not accept a
#   /dev/videoN path; the serial is its stable binding.  The udev aliases
#   /dev/d435-color, /dev/d435-camera, /dev/d435-depth and /dev/d435-ir are for
#   V4L2/OpenCV users (see ../udev/99-d435-camera.rules and the README).
#
# Defaults (verified on this host: D435 serial 254622070861, firmware 5.17.0.10,
# USB 3.2, kernel 6.8.0-149-generic / Ubuntu 22.04, ROS 2 Humble):
#   * node        : /camera (root namespace; topics /camera/...)
#   * color       : 640x480 @ 30 fps, rgb8
#   * depth       : 640x480 @ 30 fps, Z16 (mm)
#   * aligned depth to color, point cloud, frame sync enabled
#   * IR streams off; initial_reset off
#
# Usage:
#   ros2 launch realsense_d435_bringup d435.launch.py
#   ros2 launch realsense_d435_bringup d435.launch.py color_profile:=1280x720x30
#   ros2 launch realsense_d435_bringup d435.launch.py enable_pointcloud:=false
#   ros2 launch realsense_d435_bringup d435.launch.py serial_no:=<other serial>
#
# For parameters not exposed here, call upstream directly:
#   ros2 launch realsense2_camera rs_launch.py camera_namespace:=/ ...

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    declared_arguments = [
        DeclareLaunchArgument(
            'camera_name', default_value='camera',
            description='ROS node name; topics and frame IDs use /<camera_name>/... and <camera_name>_*_frame'),
        DeclareLaunchArgument(
            'serial_no', default_value='254622070861',
            description='RealSense camera serial to bind to (default: this workspace D435). '
                        'Override for another D435 with the serial from rs-enumerate-devices'),
        DeclareLaunchArgument(
            'color_profile', default_value='640x480x30',
            description='RGB profile as <width>x<height>x<fps>'),
        DeclareLaunchArgument(
            'depth_profile', default_value='640x480x30',
            description='Depth profile as <width>x<height>x<fps>'),
        DeclareLaunchArgument(
            'enable_pointcloud', default_value='true',
            description='Publish /camera/depth/color/points (PointCloud2 with RGB)'),
        DeclareLaunchArgument(
            'enable_align_depth', default_value='true',
            description='Publish /camera/aligned_depth_to_color/image_raw'),
        DeclareLaunchArgument(
            'enable_sync', default_value='true',
            description='Enable frame synchronization between depth and RGB'),
        DeclareLaunchArgument(
            'enable_infra', default_value='false',
            description='Enable both D435 infrared streams (off by default)'),
        DeclareLaunchArgument(
            'initial_reset', default_value='false',
            description='Hardware-reset the camera on startup (needs USB write access / udev)'),
        DeclareLaunchArgument(
            'log_level', default_value='info',
            description='realsense2_camera log level'),
    ]

    realsense_node = Node(
        package='realsense2_camera',
        executable='realsense2_camera_node',
        namespace='/',
        name=LaunchConfiguration('camera_name'),
        parameters=[{
            'camera_name': ParameterValue(LaunchConfiguration('camera_name'), value_type=str),
            'serial_no': ParameterValue(LaunchConfiguration('serial_no'), value_type=str),
            'enable_color': True,
            'enable_depth': True,
            'enable_infra1': ParameterValue(LaunchConfiguration('enable_infra'), value_type=bool),
            'enable_infra2': ParameterValue(LaunchConfiguration('enable_infra'), value_type=bool),
            'rgb_camera.color_profile': ParameterValue(
                LaunchConfiguration('color_profile'), value_type=str),
            'depth_module.depth_profile': ParameterValue(
                LaunchConfiguration('depth_profile'), value_type=str),
            'enable_sync': ParameterValue(LaunchConfiguration('enable_sync'), value_type=bool),
            'align_depth.enable': ParameterValue(
                LaunchConfiguration('enable_align_depth'), value_type=bool),
            'pointcloud.enable': ParameterValue(
                LaunchConfiguration('enable_pointcloud'), value_type=bool),
            # Texture stream for the point cloud: 2 = color (same default as
            # upstream rs_launch.py).  Without it the filter defaults to
            # "Process - Any" and the point cloud has only x/y/z (no rgb).
            'pointcloud.stream_filter': 2,
            'pointcloud.stream_index_filter': 0,
            'initial_reset': ParameterValue(
                LaunchConfiguration('initial_reset'), value_type=bool),
            'publish_tf': True,
        }],
        output='screen',
        arguments=['--ros-args', '--log-level', LaunchConfiguration('log_level')],
        emulate_tty=True,
    )

    return LaunchDescription(declared_arguments + [realsense_node])
