#!/usr/bin/env python3
"""SO-101 Gazebo Classic 11 + RViz2 bringup (ROS 2 Humble).

This is the only Python file of the simulation environment (project rule:
launch files are allowed to be Python, everything else is C++).

Data flow / 数据流:

  gzserver (Gazebo Classic 11)
    -s libgazebo_ros_init.so      Gazebo <-> ROS 2 ( /clock, reset services)
    -s libgazebo_ros_factory.so   /spawn_entity, /delete_entity services
    -s libso101_control.so        bring_up C++ system plugin: /joint_commands
                                  -> rate-limited joint position servo,
                                  publishes /joint_states
    <world>                       world SDF (table + ground + light)

  spawn_robot (bring_up C++ node)
    Calls /spawn_entity to insert the URDF at (x, y, z, roll, pitch, yaw).
    package:// mesh URIs are expanded to installed absolute paths.

  robot_state_publisher
    Publishes /robot_description (transient local) and /tf, /tf_static.

  rviz2 (optional, default on)
    config/so101.rviz: Grid + RobotModel + TF + wrist camera image.

  gzclient (optional, default off)
    Gazebo GUI window, needs a working OpenGL/X11 display.

Camera pose override:

  The URDF contains a Gazebo camera sensor whose pose is patched at launch
  time from the `camera_pose` argument (`x y z roll pitch yaw`, sensor frame
  relative to the wrist_camera_link).  This makes it possible to try another
  camera orientation without editing/rebuilding the URDF.

  Convention (verified by rendering in this setup): a Gazebo Classic camera
  renders along its sensor +X with +Z up (image right = -Y).
    camera_pose='x y z roll pitch yaw'
    default '0 0 0.0265 0 -1.5708 3.14159'  sensor at the lens front, looking
                                            along link +Z (gripper / workspace)
    '0 0 0 0 -1.5708 3.14159'               same direction but sensor inside the
                                            module -> black lens barrel visible
    '0 0 0 0 1.5708 0'                      looks back at the robot (wrong)
    '3.14159 -1.5708 3.14159'               same direction, image rotated 180

Typical usage / 常用启动方式:

  ros2 launch bring_up bring_up.launch.py
  ros2 launch bring_up bring_up.launch.py rviz:=false
  ros2 launch bring_up bring_up.launch.py gzclient:=true
  ros2 launch bring_up bring_up.launch.py z:=0.45 entity:=so101
  ros2 launch bring_up bring_up.launch.py camera_pose:='0 0 0 0 -1.5708 0'
  ros2 launch bring_up bring_up.launch.py --show-args
"""

import os
import re
import tempfile

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.actions import ExecuteProcess
from launch.actions import OpaqueFunction
from launch.conditions import IfCondition
from launch.substitutions import Command
from launch.substitutions import LaunchConfiguration
from launch.substitutions import PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue
from launch_ros.substitutions import FindPackageShare

CAMERA_SENSOR_RE = re.compile(
    r'(<sensor\s+name="wrist_camera"\s+type="camera">\s*)<pose>[^<]*</pose>')


def _urdf_with_camera_pose(urdf_path, camera_pose):
    """Return a path to a copy of the URDF with the wrist camera pose patched."""
    try:
        with open(urdf_path, encoding='utf-8') as stream:
            urdf_text = stream.read()
    except OSError:
        return urdf_path

    patched = CAMERA_SENSOR_RE.sub(
        lambda match: match.group(1) + '<pose>' + camera_pose + '</pose>',
        urdf_text, count=1)
    if patched == urdf_text:
        return urdf_path

    file_descriptor, temp_path = tempfile.mkstemp(
        prefix='so101_wrist_camera_', suffix='.urdf')
    with os.fdopen(file_descriptor, 'w', encoding='utf-8') as stream:
        stream.write(patched)
    return temp_path


def _launch_nodes(context, *args, **kwargs):
    """Create the ROS nodes that need the (possibly camera-patched) URDF."""
    urdf_path = LaunchConfiguration('urdf').perform(context)
    camera_pose = LaunchConfiguration('camera_pose').perform(context)
    rviz = LaunchConfiguration('rviz')
    use_sim_time = LaunchConfiguration('use_sim_time')
    entity = LaunchConfiguration('entity')
    x = LaunchConfiguration('x')
    y = LaunchConfiguration('y')
    z = LaunchConfiguration('z')
    roll = LaunchConfiguration('roll')
    pitch = LaunchConfiguration('pitch')
    yaw = LaunchConfiguration('yaw')

    spawn_urdf = _urdf_with_camera_pose(urdf_path, camera_pose)
    share_dir = FindPackageShare('bring_up')

    robot_state_publisher = Node(
        package='robot_state_publisher',
        executable='robot_state_publisher',
        output='screen',
        parameters=[{
            'robot_description': ParameterValue(
                Command(['cat ', spawn_urdf]), value_type=str),
            'use_sim_time': ParameterValue(use_sim_time, value_type=bool),
        }],
    )

    spawn_robot = Node(
        package='bring_up',
        executable='spawn_robot',
        output='screen',
        parameters=[{
            'urdf': ParameterValue(spawn_urdf, value_type=str),
            'entity': ParameterValue(entity, value_type=str),
            'x': ParameterValue(x, value_type=float),
            'y': ParameterValue(y, value_type=float),
            'z': ParameterValue(z, value_type=float),
            'roll': ParameterValue(roll, value_type=float),
            'pitch': ParameterValue(pitch, value_type=float),
            'yaw': ParameterValue(yaw, value_type=float),
            'timeout': 60.0,
            'reference_frame': 'world',
        }],
    )

    rviz_node = Node(
        package='rviz2',
        executable='rviz2',
        output='screen',
        arguments=[
            '-d',
            PathJoinSubstitution([share_dir, 'config', 'so101.rviz']),
        ],
        condition=IfCondition(rviz),
        parameters=[{
            'use_sim_time': ParameterValue(use_sim_time, value_type=bool),
        }],
    )

    return [robot_state_publisher, spawn_robot, rviz_node]


def generate_launch_description():
    """Build the SO-101 simulation launch description."""
    world = LaunchConfiguration('world')
    gzclient = LaunchConfiguration('gzclient')

    declared_arguments = [
        DeclareLaunchArgument(
            'world',
            default_value=PathJoinSubstitution(
                [FindPackageShare('bring_up'), 'world', 'so101.world']),
            description='Gazebo world SDF file (installed with the bring_up package).'),
        DeclareLaunchArgument(
            'urdf',
            default_value=PathJoinSubstitution(
                [FindPackageShare('bring_up'), 'robot',
                 'so101_new_calib_camera.urdf']),
            description='URDF file of the SO-101 arm (with wrist camera).'),
        DeclareLaunchArgument(
            'camera_pose',
            default_value='0 0 0.0265 0 -1.5708 3.14159',
            description=(
                'Wrist camera sensor pose "x y z roll pitch yaw" relative to '
                'wrist_camera_link (patched into the URDF at launch time).')),
        DeclareLaunchArgument(
            'entity', default_value='so101',
            description='Gazebo entity name of the spawned robot.'),
        DeclareLaunchArgument(
            'x', default_value='0.0', description='Spawn position X [m].'),
        DeclareLaunchArgument(
            'y', default_value='0.0', description='Spawn position Y [m].'),
        DeclareLaunchArgument(
            'z', default_value='0.42',
            description='Spawn position Z [m] (table top height).'),
        DeclareLaunchArgument(
            'roll', default_value='0.0', description='Spawn roll [rad].'),
        DeclareLaunchArgument(
            'pitch', default_value='0.0', description='Spawn pitch [rad].'),
        DeclareLaunchArgument(
            'yaw', default_value='0.0', description='Spawn yaw [rad].'),
        DeclareLaunchArgument(
            'rviz', default_value='true', description='Start RViz2.'),
        DeclareLaunchArgument(
            'gzclient', default_value='false',
            description='Start the Gazebo GUI client (needs a working OpenGL display).'),
        DeclareLaunchArgument(
            'use_sim_time', default_value='true',
            description='Use the Gazebo /clock as ROS time for all ROS 2 nodes.'),
    ]

    # System plugins are loaded explicitly with -s; libso101_control.so is
    # installed into install/bring_up/lib and found through LD_LIBRARY_PATH
    # after sourcing install/setup.bash.  The world file has no ROS plugins.
    gzserver = ExecuteProcess(
        cmd=[
            'gzserver',
            '--verbose',
            '-s', 'libgazebo_ros_init.so',
            '-s', 'libgazebo_ros_factory.so',
            '-s', 'libso101_control.so',
            world,
        ],
        output='screen',
    )

    gzclient_process = ExecuteProcess(
        cmd=['gzclient'],
        output='screen',
        condition=IfCondition(gzclient),
    )

    return LaunchDescription(
        declared_arguments + [
            gzserver,
            gzclient_process,
            OpaqueFunction(function=_launch_nodes),
        ])
