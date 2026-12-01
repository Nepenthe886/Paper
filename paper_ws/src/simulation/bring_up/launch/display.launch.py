#!/usr/bin/env python3
"""SO-101 pure URDF / TF preview (no Gazebo) - ROS 2 Humble.

Starts robot_state_publisher and RViz2 only.  Useful to check that the URDF
parses, the mesh paths resolve and the TF tree (world -> base_link -> ...)
is correct without running a physics simulation.

Usage / 用法:

  ros2 launch bring_up display.launch.py
  ros2 launch bring_up display.launch.py urdf:=/path/to/robot.urdf
  ros2 launch bring_up display.launch.py rviz:=false   # rsp only

Note: use_sim_time defaults to false here; pass use_sim_time:=true if a
/clock source is running next to this preview.
"""

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import Command
from launch.substitutions import LaunchConfiguration
from launch.substitutions import PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue
from launch_ros.substitutions import FindPackageShare


def generate_launch_description():
    """Build the pure visualization launch description."""
    urdf = LaunchConfiguration('urdf')
    rviz = LaunchConfiguration('rviz')
    use_sim_time = LaunchConfiguration('use_sim_time')

    share_dir = FindPackageShare('bring_up')

    declared_arguments = [
        DeclareLaunchArgument(
            'urdf',
            default_value=PathJoinSubstitution(
                [share_dir, 'robot', 'so101_new_calib_camera.urdf']),
            description='URDF file to preview.'),
        DeclareLaunchArgument(
            'rviz', default_value='true', description='Start RViz2.'),
        DeclareLaunchArgument(
            'use_sim_time', default_value='false',
            description='Use sim time (set true only if a /clock source exists).'),
    ]

    robot_state_publisher = Node(
        package='robot_state_publisher',
        executable='robot_state_publisher',
        output='screen',
        parameters=[{
            'robot_description': ParameterValue(Command(['cat ', urdf]), value_type=str),
            'use_sim_time': ParameterValue(use_sim_time, value_type=bool),
        }],
    )

    rviz_node = Node(
        package='rviz2',
        executable='rviz2',
        output='screen',
        arguments=[
            '-d',
            PathJoinSubstitution([share_dir, 'config', 'display.rviz']),
        ],
        condition=IfCondition(rviz),
        parameters=[{
            'use_sim_time': ParameterValue(use_sim_time, value_type=bool),
        }],
    )

    return LaunchDescription(declared_arguments + [robot_state_publisher, rviz_node])
