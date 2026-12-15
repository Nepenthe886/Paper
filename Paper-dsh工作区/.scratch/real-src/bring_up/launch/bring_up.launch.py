#!/usr/bin/env python3
"""SO-101 real follower + real wrist camera + Gazebo simulation bringup (ROS 2 Humble).

Real-follower / real-camera 集成启动文件 (Top-level launch file).

What it starts / 启动内容
------------------------
1. Gazebo simulation (existing, unmodified ``bring_up`` package): the
   simulation's ``bring_up.launch.py`` is included with ``rviz:=false`` so that
   only gzserver, the URDF spawner and the simulation robot_state_publisher are
   started (the simulation's own RViz is NOT used).  gzserver spawns the
   simulated follower, publishes ``/joint_states`` + TF, and its C++ servo
   plugin follows ``/joint_commands``.
2. Real follower bridge (``follower_bridge``, package ``real_bring_up``):
   subscribes to the simulation's ``/joint_states`` and commands the physical
   follower servos (6x STS3215 on ``/dev/soarm101-follower`` by default) so the
   real follower mirrors the simulated follower shown in RViz2.  Calibration
   comes from the ``follower_bridge`` section of ``follower_calibration.yaml``.
3. Real wrist camera (``real_camera``, package ``real_bring_up``): captures the
   physical USB wrist camera (V4L2, ``/dev/soarm101-camera`` by default) and
   publishes ``/real_camera/image_raw`` (sensor_msgs/Image, rgb8) and
   ``/real_camera/camera_info`` (sensor_msgs/CameraInfo, uncalibrated).  It
   retries if the device is missing, so a disconnected camera never stops the
   rest of the stack.  ``camera_mock_image`` (test-only) loops a still image
   instead of V4L2 capture.
4. One combined RViz2 (``config/so101_real.rviz``): Grid + simulated follower
   RobotModel + TF + "Real Wrist Camera" Image panel fed by
   ``/real_camera/image_raw``.  Only this launch file starts RViz.

Simulated wrist camera disabled / 关闭仿真手腕相机
------------------------------------------------
The simulation URDF ``bring_up/robot/so101_new_calib_camera.urdf`` contains a
Gazebo camera sensor on ``wrist_camera_link`` which would publish
``/wrist_camera/image_raw`` + ``/wrist_camera/camera_info``.  The user wants the
*real* camera feed in RViz instead, so this launch:

  * reads the installed simulation URDF (the simulation package itself is
    never modified),
  * removes ONLY the ``<gazebo reference="wrist_camera_link">`` block that
    contains ``<sensor name="wrist_camera" type="camera">...</sensor>`` plus
    the now-orphaned XML comment block that documents that sensor (so the
    patched URDF no longer mentions ``gazebo_ros_camera`` or the
    ``/wrist_camera/*`` topics).  The separate Gazebo material block for
    ``wrist_camera_link``, the wrist_camera_link / wrist_camera_mount_link
    meshes, their TF joints and the ``preserveFixedJoint`` block for
    ``wrist_camera_joint`` are kept; the launch verifies this,
  * writes a temporary URDF (``<tmp>/so101_no_wrist_camera_<pid>.urdf``) and
    passes it to the simulation include as ``urdf:=<temp>``.  If no such
    camera sensor block is found, launch fails with a clear error.
  * consequently gzserver does not load ``libgazebo_ros_camera.so`` and
    ``/wrist_camera/image_raw`` / ``/wrist_camera/camera_info`` are absent;
    RViz shows the physical camera on the same frame (``wrist_camera_link``)
    via the real camera node.

Data flow / 数据流
------------------
  /joint_commands -> Gazebo follower -> /joint_states -> RViz2 simulated follower
                                              |
                                              +-> follower_bridge -> real follower servos
  physical USB wrist camera -> real_camera -> /real_camera/image_raw -> RViz2 "Real Wrist Camera"
                          (also /real_camera/camera_info)

Launch arguments / 启动参数
---------------------------
  rviz                 (true)   Start the combined RViz2 (real_bring_up config).
  gzclient             (false)  Start the Gazebo GUI client.
  follower_port        (/dev/soarm101-follower)  Real follower serial port
                                 (udev symlink).
  follower_baud        (1000000) Follower serial baud rate.
  follower_rate_hz     (50.0)   Follower bridge control-loop rate [Hz].
  follower_max_speed   (2000.0) Max follower joint speed [counts/s].
  follower_acceleration (2000.0) Max follower joint acceleration [counts/s^2].
  follower_verify_calibration (true) Run the follower calibration/preflight
                                 check at startup.
  follower_telemetry_rate_hz (10.0) Follower telemetry publish rate [Hz].
  calibration_file     (share/real_bring_up/config/follower_calibration.yaml)
                                 ROS 2 parameter file for follower_bridge.
  camera_device        (/dev/soarm101-camera)  Real wrist camera V4L2 device
                                 (udev symlink).
  camera_width         (640)    Requested camera capture width [px].
  camera_height        (480)    Requested camera capture height [px].
  camera_fps           (30.0)   Requested camera frame rate [Hz].
  camera_frame_id      (wrist_camera_link)  camera_info / image frame_id.
  camera_transform     (none)   Optional image rotation/flip:
                                 none | rotate_180 | rotate_90_cw |
                                 rotate_90_ccw | flip_horizontal |
                                 flip_vertical | flip_both.
  camera_mock_image    ("")     Test-only: absolute path to an image file to
                                 loop at camera_fps instead of capturing V4L2
                                 (no camera hardware needed).

Usage / 常用启动方式
--------------------
  # Full stack: Gazebo follower + real follower + real camera + RViz
  ros2 launch real_bring_up bring_up.launch.py

  # Camera on another device / rotated 180 deg, follower on another port
  ros2 launch real_bring_up bring_up.launch.py \\
      camera_device:=/dev/video2 camera_transform:=rotate_180 \\
      follower_port:=/dev/ttyACM1

  # Headless (SSH / no display): simulation + both bridges, no RViz
  ros2 launch real_bring_up bring_up.launch.py rviz:=false

  # Hardware-free verification: PTY follower emulator + synthetic camera image
  ros2 launch real_bring_up bring_up.launch.py \\
      follower_port:=/dev/pts/7 camera_mock_image:=/abs/path/test.png

  # With the Gazebo GUI client as well
  ros2 launch real_bring_up bring_up.launch.py gzclient:=true

Notes / 注意事项
----------------
* ``follower_bridge`` and ``real_camera`` deliberately do NOT receive
  ``use_sim_time``: both run wall-time loops / use system-time stamps and do
  not publish TF, so they keep working even if the Gazebo ``/clock`` stalls.
  The simulation nodes and our RViz2 use sim time (``use_sim_time:=true`` is
  forwarded to the simulation include; RViz gets it explicitly).
* Serial/device binding relies on udev symlinks: ``/dev/soarm101-follower``
  (follower servo bus) and ``/dev/soarm101-camera`` (USB camera).  If your
  adapters enumerate differently, override ``follower_port`` /
  ``camera_device`` (e.g. the udev symlink ``/dev/soarm101-camera`` or a fallback
  ``/dev/video0`` / ``/dev/v4l/by-id/...``).
* Without ``camera_mock_image`` and with no camera attached (or a wrong
  ``camera_device``), ``real_camera`` logs a warning and retries every
  ``reconnect_interval_s``; the simulation, follower bridge and RViz keep
  running (the Image panel simply shows no image until the camera appears).
* The Image panel expects ``/real_camera/image_raw``; if the camera cannot be
  opened this topic is absent and RViz shows "No Image" instead of failing.
* In ROS 2 Humble, launch arguments set by an included launch file share the
  parent launch-configuration context, so the simulation include is wrapped in
  a scoped ``GroupAction``; its internal ``rviz:=false`` / ``urdf:=...`` /
  ``gzclient`` / ``use_sim_time`` assignments cannot leak back here.
* Temporary URDFs are written under the system temp directory and kept for
  the lifetime of the launch (one per launch process, PID-named).
"""

import os
import re
import tempfile

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.actions import GroupAction
from launch.actions import IncludeLaunchDescription
from launch.actions import OpaqueFunction
from launch.conditions import IfCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch.substitutions import PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue
from launch_ros.substitutions import FindPackageShare

# ---------------------------------------------------------------------------
# Simulated wrist-camera sensor removal / 移除仿真手腕相机传感器
# ---------------------------------------------------------------------------
# The simulation URDF has TWO <gazebo reference="wrist_camera_link"> blocks:
#   1) a material-only block: <gazebo reference="wrist_camera_link"><material>...
#   2) the camera sensor block containing <sensor name="wrist_camera" ...>
# Only block (2) is removed; block (1) and everything else stay untouched.
_WRIST_CAMERA_GAZEBO_BLOCK_RE = re.compile(
    r'[ \t]*<gazebo\s+reference="wrist_camera_link"\s*>.*?</gazebo>[ \t]*\n?',
    re.DOTALL)
# Matches the camera sensor regardless of attribute order.
_CAMERA_SENSOR_RE = re.compile(
    r'<sensor\b(?=[^>]*\bname="wrist_camera")(?=[^>]*\btype="camera")[^>]*>'
    r'|<sensor\b(?=[^>]*\btype="camera")(?=[^>]*\bname="wrist_camera")[^>]*>')
# XML comment block(s) directly in front of a block (used to drop the orphaned
# "Wrist camera (...)" description comment once its sensor block is removed).
_LEADING_COMMENTS_RE = re.compile(
    r'((?:[ \t]*<!--(?:(?!-->).)*?-->[ \t]*\r?\n?[ \t]*)+)\Z', re.DOTALL)
# Strings that must not survive in the patched URDF once the sensor is gone.
_FORBIDDEN_AFTER_PATCH = ('gazebo_ros_camera', '/wrist_camera/image_raw',
                          '/wrist_camera/camera_info')


def _patched_urdf_without_wrist_camera(urdf_path):
    """Write a temp copy of @urdf_path without the simulated wrist camera.

    Removes only the ``<gazebo reference="wrist_camera_link">`` block that
    contains ``<sensor name="wrist_camera" type="camera">``.  Everything else
    (visuals/meshes of wrist_camera_link + wrist_camera_mount_link, their TF
    joints, the preserveFixedJoint block, the Gazebo material block, all other
    links/joints/materials) is copied verbatim.  Returns the temp URDF path.

    Raises RuntimeError (=> launch fails with a clear message) when the camera
    sensor block cannot be found unambiguously, or when a camera sensor would
    remain after the edit.
    """
    try:
        with open(urdf_path, 'r', encoding='utf-8') as stream:
            urdf_text = stream.read()
    except OSError as exc:
        raise RuntimeError(
            'Cannot read simulation URDF "{}": {}'.format(urdf_path, exc))

    blocks = list(_WRIST_CAMERA_GAZEBO_BLOCK_RE.finditer(urdf_text))
    camera_blocks = [block for block in blocks
                     if _CAMERA_SENSOR_RE.search(block.group(0))]
    if len(camera_blocks) != 1:
        raise RuntimeError(
            'Expected exactly one <gazebo reference="wrist_camera_link"> block '
            'with <sensor name="wrist_camera" type="camera"> in "{}", found {}. '
            'Refusing to launch: the simulated wrist camera could not be '
            'disabled unambiguously.'.format(urdf_path, len(camera_blocks)))

    target = camera_blocks[0]
    # Also drop the XML comment block that directly documents this sensor (it
    # mentions gazebo_ros_camera and /wrist_camera/* topics and would be left
    # orphaned; the comment is not part of the wrist_camera_link visuals/TF).
    remove_start = target.start()
    leading = _LEADING_COMMENTS_RE.search(urdf_text[:target.start()])
    if leading is not None:
        comment_text = leading.group(1)
        if ('wrist_camera' in comment_text
                and ('gazebo_ros_camera' in comment_text
                     or 'sensor' in comment_text)):
            remove_start = leading.start(1)
    patched = urdf_text[:remove_start] + urdf_text[target.end():]
    if _CAMERA_SENSOR_RE.search(patched) or '<sensor' in patched:
        raise RuntimeError(
            'A wrist camera sensor still remains in the patched URDF "{}"'
            .format(urdf_path))
    for forbidden in _FORBIDDEN_AFTER_PATCH:
        if forbidden in patched:
            raise RuntimeError(
                'Patched URDF "{}" still contains "{}" after removing the '
                'simulated wrist camera; refusing to launch.'
                .format(urdf_path, forbidden))
    # Everything except the camera sensor block must be preserved verbatim.
    for required in ('<link name="wrist_camera_link"',
                     '<link name="wrist_camera_mount_link"',
                     'reference="wrist_camera_joint"',
                     'reference="wrist_camera_link"><material>'):
        if required not in patched:
            raise RuntimeError(
                'Patched URDF "{}" lost a required wrist-camera item "{}"; '
                'refusing to launch.'.format(urdf_path, required))

    temp_path = os.path.join(
        tempfile.gettempdir(),
        'so101_no_wrist_camera_{}.urdf'.format(os.getpid()))
    try:
        with open(temp_path, 'w', encoding='utf-8') as stream:
            stream.write(patched)
    except OSError as exc:
        raise RuntimeError(
            'Cannot write temporary patched URDF "{}": {}'.format(
                temp_path, exc))
    return temp_path


def _set_up_nodes(context, *args, **kwargs):
    """Resolve launch-time values, patch the URDF and create all actions."""
    rviz = LaunchConfiguration('rviz')
    gzclient = LaunchConfiguration('gzclient')
    calibration_file = LaunchConfiguration('calibration_file')
    ik = LaunchConfiguration('ik')

    # --- Patched simulation URDF (sim wrist camera sensor removed) ----------
    sim_urdf = LaunchConfiguration('sim_urdf').perform(context)
    patched_urdf = _patched_urdf_without_wrist_camera(sim_urdf)
    rviz_config = PathJoinSubstitution(
        [FindPackageShare('real_bring_up'), 'config', 'so101_real.rviz']
    ).perform(context)

    # --- Existing simulation: bring_up/bring_up.launch.py -------------------
    # rviz is forced off (this launch file owns the only RViz2 window) and our
    # patched URDF is passed in so gzserver spawns the follower without the
    # wrist camera sensor.  use_sim_time is always true so Gazebo, the
    # simulation RSP and our RViz all share /clock.
    simulation = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            PathJoinSubstitution(
                [FindPackageShare('bring_up'), 'launch',
                 'bring_up.launch.py'])),
        launch_arguments={
            'rviz': 'false',
            'gzclient': gzclient,
            'use_sim_time': 'true',
            'urdf': patched_urdf,
        }.items(),
    )
    # Humble's IncludeLaunchDescription writes its launch_arguments into the
    # current launch-configuration context (no per-include scope), so the
    # simulation include runs inside a scoped GroupAction; its internal
    # rviz/gzclient/urdf/use_sim_time assignments cannot leak back here.
    simulation_group = GroupAction([simulation], scoped=True)

    # --- Real wrist camera (system time; no use_sim_time) -------------------
    real_camera = Node(
        package='real_bring_up',
        executable='real_camera',
        name='real_camera',
        output='screen',
        parameters=[{
            'device': ParameterValue(
                LaunchConfiguration('camera_device'), value_type=str),
            'width': ParameterValue(
                LaunchConfiguration('camera_width'), value_type=int),
            'height': ParameterValue(
                LaunchConfiguration('camera_height'), value_type=int),
            'fps': ParameterValue(
                LaunchConfiguration('camera_fps'), value_type=float),
            'frame_id': ParameterValue(
                LaunchConfiguration('camera_frame_id'), value_type=str),
            'image_transform': ParameterValue(
                LaunchConfiguration('camera_transform'), value_type=str),
            'mock_image': ParameterValue(
                LaunchConfiguration('camera_mock_image'), value_type=str),
        }],
    )

    # --- Real follower bridge ------------------------------------------------
    # Parameter file first (calibration arrays + defaults), then explicit
    # launch-argument overrides so command-line choices always win.  No
    # use_sim_time is passed: the bridge uses wall-time timers and publishes
    # no TF; it only listens to the simulation's /joint_states.
    follower_bridge = Node(
        package='real_bring_up',
        executable='follower_bridge',
        name='follower_bridge',
        output='screen',
        parameters=[
            calibration_file,
            {
                'port': ParameterValue(
                    LaunchConfiguration('follower_port'), value_type=str),
                'baud_rate': ParameterValue(
                    LaunchConfiguration('follower_baud'), value_type=int),
                'rate_hz': ParameterValue(
                    LaunchConfiguration('follower_rate_hz'), value_type=float),
                'max_speed_counts_per_s': ParameterValue(
                    LaunchConfiguration('follower_max_speed'),
                    value_type=float),
                'acceleration_counts_per_s2': ParameterValue(
                    LaunchConfiguration('follower_acceleration'),
                    value_type=float),
                'verify_calibration': ParameterValue(
                    LaunchConfiguration('follower_verify_calibration'),
                    value_type=bool),
                'telemetry_rate_hz': ParameterValue(
                    LaunchConfiguration('follower_telemetry_rate_hz'),
                    value_type=float),
            },
        ],
    )

    # --- Inverse kinematics node ---------------------------------------------
    # Passive until a /ik_target pose or /ik/solve request arrives.  It uses
    # the original simulation URDF kinematics (base_link -> gripper_frame_link),
    # commands only the five arm joints on /joint_commands, and leaves the
    # gripper untouched.  It does not use sim time.
    ik_node = Node(
        package='real_bring_up',
        executable='ik_node',
        name='ik_node',
        output='screen',
        condition=IfCondition(ik),
        parameters=[{
            'urdf_file': ParameterValue(
                PathJoinSubstitution([
                    FindPackageShare('bring_up'), 'robot',
                    'so101_new_calib_camera.urdf']),
                value_type=str),
            'task_mode': ParameterValue(
                LaunchConfiguration('ik_task_mode'), value_type=str),
            'max_joint_speed': ParameterValue(
                LaunchConfiguration('ik_max_joint_speed'), value_type=float),
            'command_rate_hz': ParameterValue(
                LaunchConfiguration('ik_command_rate_hz'), value_type=float),
        }],
    )

    # --- Combined RViz2: simulated follower + real wrist camera -------------
    rviz_node = Node(
        package='rviz2',
        executable='rviz2',
        name='rviz2',
        output='screen',
        arguments=['-d', rviz_config],
        condition=IfCondition(rviz),
        parameters=[{'use_sim_time': True}],
    )

    return [simulation_group, real_camera, follower_bridge, ik_node, rviz_node]


def generate_launch_description():
    """Build the simulation + real-follower + real-camera launch description."""
    bring_up_share = FindPackageShare('bring_up')
    real_bring_up_share = FindPackageShare('real_bring_up')

    declared_arguments = [
        # --- Simulation / display options ------------------------------------
        DeclareLaunchArgument(
            'rviz', default_value='true',
            description=(
                'Start the combined RViz2 (real_bring_up config/so101_real.rviz: '
                'simulated follower + real wrist camera feed).')),
        DeclareLaunchArgument(
            'gzclient', default_value='false',
            description=(
                'Start the Gazebo GUI client (forwarded to bring_up; needs a '
                'working OpenGL/X11 display).')),
        DeclareLaunchArgument(
            'sim_urdf',
            default_value=PathJoinSubstitution(
                [bring_up_share, 'robot', 'so101_new_calib_camera.urdf']),
            description=(
                'Installed simulation URDF used as the source for the follower. '
                'Its simulated wrist camera sensor block is removed at launch '
                'time (the simulation package itself is never modified).')),
        # --- Real follower bridge (unchanged defaults) -----------------------
        DeclareLaunchArgument(
            'follower_port', default_value='/dev/soarm101-follower',
            description=(
                'Serial port of the real follower servo bus (6x STS3215; udev '
                'symlink created for the follower adapter).')),
        DeclareLaunchArgument(
            'follower_baud', default_value='1000000',
            description='Serial baud rate of the real follower bus.'),
        DeclareLaunchArgument(
            'follower_rate_hz', default_value='50.0',
            description='Follower bridge control-loop rate [Hz].'),
        DeclareLaunchArgument(
            'follower_max_speed', default_value='2000.0',
            description=(
                'Maximum follower joint speed sent to the servos, in STS3215 '
                'position counts per second (rate limiting).')),
        DeclareLaunchArgument(
            'follower_acceleration', default_value='2000.0',
            description=(
                'Maximum follower joint acceleration, in STS3215 position '
                'counts per second squared (smoothing of speed changes).')),
        DeclareLaunchArgument(
            'follower_verify_calibration', default_value='true',
            description=(
                'Verify the follower calibration/preflight at startup before '
                'commanding the servos (set false only for debugging).')),
        DeclareLaunchArgument(
            'follower_telemetry_rate_hz', default_value='10.0',
            description='Follower telemetry publish rate [Hz].'),
        DeclareLaunchArgument(
            'calibration_file',
            default_value=PathJoinSubstitution(
                [real_bring_up_share, 'config',
                 'follower_calibration.yaml']),
            description=(
                'ROS 2 parameter file (node follower_bridge) holding the '
                'follower calibration mapping and limits.')),
        # --- Inverse kinematics -----------------------------------------------
        DeclareLaunchArgument(
            'ik', default_value='true',
            description=(
                'Start ik_node: /ik/solve service and /ik_target execution '
                'node (idle until a target is received).')),
        DeclareLaunchArgument(
            'ik_task_mode', default_value='position',
            description=(
                'IK task mode for /ik_target execution: position (XYZ only, '
                'recommended for the 5-DOF arm) or pose (weighted 6D target; '
                'only succeeds for reachable orientations).')),
        DeclareLaunchArgument(
            'ik_max_joint_speed', default_value='0.4',
            description=(
                'Maximum joint speed of IK execution trajectories [rad/s].')),
        DeclareLaunchArgument(
            'ik_command_rate_hz', default_value='50.0',
            description='IK trajectory command publish rate [Hz].'),
        # --- Real wrist camera ------------------------------------------------
        DeclareLaunchArgument(
            'camera_device', default_value='/dev/soarm101-camera',
            description=(
                'V4L2 device of the real USB wrist camera (udev symlink '
                'created for the camera adapter).')),
        DeclareLaunchArgument(
            'camera_width', default_value='640',
            description='Requested camera capture width [px].'),
        DeclareLaunchArgument(
            'camera_height', default_value='480',
            description='Requested camera capture height [px].'),
        DeclareLaunchArgument(
            'camera_fps', default_value='30.0',
            description='Requested camera capture / publish rate [Hz].'),
        DeclareLaunchArgument(
            'camera_frame_id', default_value='wrist_camera_link',
            description=(
                'frame_id used in /real_camera/image_raw and '
                '/real_camera/camera_info (same frame as the simulated wrist '
                'camera; the real camera is mounted on the wrist).')),
        DeclareLaunchArgument(
            'camera_transform', default_value='none',
            description=(
                'Image transform applied to the real camera frames: none, '
                'rotate_180, rotate_90_cw, rotate_90_ccw, flip_horizontal, '
                'flip_vertical, flip_both.')),
        DeclareLaunchArgument(
            'camera_mock_image', default_value='',
            description=(
                'Test-only: absolute path to an image file; real_camera loops '
                'it at camera_fps instead of capturing camera_device (no '
                'camera hardware needed). Empty = use the real camera.')),
    ]

    return LaunchDescription(
        declared_arguments + [
            OpaqueFunction(function=_set_up_nodes),
        ])
