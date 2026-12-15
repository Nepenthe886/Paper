#!/usr/bin/env python3
"""TEMPORARY Test-A launch: real Gazebo sim + fake leader pipeline + leader.rviz.

Mirrors `.scratch/real-src/bring_up/launch/bring_up.launch.py` but replaces
`leader_reader` with `.scratch/real-gui/fake_leader_pub.py`, so the RViz/TF
architecture can be validated before the real package is built.  Not shipped.
"""
import os
import re

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.actions import ExecuteProcess
from launch.actions import GroupAction
from launch.actions import IncludeLaunchDescription
from launch.actions import OpaqueFunction
from launch.conditions import IfCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue

SCRATCH = '/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch/real-gui'
SIM_SHARE = '/home/nepenthe/zmf/Paper/paper_ws/install/bring_up/share/bring_up'
REAL_SRC = '/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch/real-src/bring_up'


def _leader_description(path):
    with open(path, encoding='utf-8') as stream:
        text = stream.read()
    return re.sub(r'filename="assets/', 'filename="package://bring_up/robot/assets/', text)


def _setup(context, *args, **kwargs):
    rviz = LaunchConfiguration('rviz')
    use_sim_time = LaunchConfiguration('use_sim_time')
    rviz_config = LaunchConfiguration('rviz_config').perform(context)
    leader_urdf = LaunchConfiguration('leader_urdf').perform(context)

    rsp = Node(
        package='robot_state_publisher',
        executable='robot_state_publisher',
        name='leader_state_publisher',
        output='screen',
        parameters=[{
            'robot_description': ParameterValue(_leader_description(leader_urdf), value_type=str),
            'frame_prefix': 'leader/',
            'use_sim_time': ParameterValue(use_sim_time, value_type=bool),
        }],
        remappings=[
            ('/joint_states', '/leader/joint_states'),
            ('/robot_description', '/leader/robot_description'),
        ],
    )
    fake_pub = ExecuteProcess(
        cmd=['python3', os.path.join(SCRATCH, 'fake_leader_pub.py')],
        output='screen',
    )
    tf = Node(
        package='tf2_ros',
        executable='static_transform_publisher',
        name='leader_base_static_tf',
        output='screen',
        arguments=[
            '--x', LaunchConfiguration('leader_x'),
            '--y', LaunchConfiguration('leader_y'),
            '--z', LaunchConfiguration('leader_z'),
            '--yaw', LaunchConfiguration('leader_yaw'),
            '--frame-id', 'world',
            '--child-frame-id', 'leader/base_link',
        ],
    )
    rviz_node = Node(
        package='rviz2',
        executable='rviz2',
        name='rviz2',
        output='screen',
        arguments=['-d', rviz_config],
        condition=IfCondition(rviz),
        parameters=[{'use_sim_time': ParameterValue(use_sim_time, value_type=bool)}],
    )
    return [rsp, fake_pub, tf, rviz_node]


def generate_launch_description():
    gazebo = LaunchConfiguration('gazebo')
    args = [
        DeclareLaunchArgument('gazebo', default_value='true'),
        DeclareLaunchArgument('rviz', default_value='true'),
        DeclareLaunchArgument('use_sim_time', default_value=gazebo),
        DeclareLaunchArgument('leader_x', default_value='0.0'),
        DeclareLaunchArgument('leader_y', default_value='-0.40'),
        DeclareLaunchArgument('leader_z', default_value='0.42'),
        DeclareLaunchArgument('leader_yaw', default_value='0.0'),
        DeclareLaunchArgument(
            'leader_urdf',
            default_value=os.path.join(SIM_SHARE, 'robot', 'so101_leader_new_calib.urdf')),
        DeclareLaunchArgument(
            'rviz_config',
            default_value=os.path.join(REAL_SRC, 'config', 'leader.rviz')),
    ]
    sim = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            os.path.join(SIM_SHARE, 'launch', 'bring_up.launch.py')),
        launch_arguments={
            'rviz': 'false',
            'gzclient': 'false',
            'use_sim_time': 'true',
        }.items(),
        condition=IfCondition(gazebo),
    )
    # Humble's IncludeLaunchDescription is not scoped: wrap it in a scoped
    # GroupAction so rviz:='false' (and other forwarded args) do not clobber
    # the parent launch configurations used by the leader nodes / combined RViz.
    return LaunchDescription(args + [
        GroupAction([sim], scoped=True),
        OpaqueFunction(function=_setup),
    ])
