#!/usr/bin/env python3
"""ROS 2 probing helpers for the independent SO-101 real-follower E2E harness.

Test-only code (Python allowed for tests; production code stays C++/launch).
Provides:
  * Probe         - rclpy node recording subscriptions for /clock, descriptions,
                    /joint_states, /real_follower/{joint_states,servo_counts,
                    target_counts}, /tf, /tf_static, plus a tf2_ros Buffer for
                    TF reachability checks and publishers for /joint_commands
                    and (in the no-Gazebo scenario) synthetic /joint_states.
  * LaunchProcess - runs a command (`ros2 launch real_bring_up bring_up.launch.py
                    ...` or `ros2 run real_bring_up follower_bridge ...`) in its
                    own process group, captures stdout/stderr and tears the
                    whole group down cleanly.
  * group_processes - /proc scan for processes in a given process group.
"""

import os
import re
import signal
import subprocess
import time

import rclpy
from rclpy.node import Node
from rclpy.qos import (DurabilityPolicy, HistoryPolicy, QoSProfile,
                       ReliabilityPolicy)
from rclpy.time import Time
from rclpy.duration import Duration

from rosgraph_msgs.msg import Clock
from sensor_msgs.msg import CameraInfo, Image, JointState
from std_msgs.msg import String, Int32MultiArray
from tf2_msgs.msg import TFMessage

import tf2_ros

JOINT_ORDER = [
    "shoulder_pan", "shoulder_lift", "elbow_flex",
    "wrist_flex", "wrist_roll", "gripper",
]


def qos_transient(depth=1):
    return QoSProfile(
        history=HistoryPolicy.KEEP_LAST, depth=depth,
        reliability=ReliabilityPolicy.RELIABLE,
        durability=DurabilityPolicy.TRANSIENT_LOCAL)


def qos_reliable(depth=20):
    return QoSProfile(
        history=HistoryPolicy.KEEP_LAST, depth=depth,
        reliability=ReliabilityPolicy.RELIABLE,
        durability=DurabilityPolicy.VOLATILE)


def qos_best_effort(depth=10):
    return QoSProfile(
        history=HistoryPolicy.KEEP_LAST, depth=depth,
        reliability=ReliabilityPolicy.BEST_EFFORT,
        durability=DurabilityPolicy.VOLATILE)


def stamp_ns(stamp):
    return int(stamp.sec) * 1_000_000_000 + int(stamp.nanosec)


def sec(stamp):
    return stamp_ns(stamp) * 1e-9


class Probe:
    """Recording subscriber node + tf2 buffer for one verification scenario."""

    def __init__(self, name="so101_verify_probe"):
        self.node = Node(name)
        self.start_mono = time.monotonic()
        self.start_wall = time.time()
        n = self.node

        # --- /clock (best effort is compatible with reliable publishers) ----
        self.clock = None
        self.clock_mono = None
        self.clock_count = 0
        self.clock_history = []  # (mono, sim_seconds)
        n.create_subscription(Clock, "/clock", self._on_clock, qos_best_effort(10))

        # --- description (transient local latched) ---------------------------
        self.robot_description = None
        self.robot_description_count = 0
        n.create_subscription(String, "/robot_description",
                              self._on_robot_description, qos_transient(1))

        # --- simulation follower /joint_states -------------------------------
        self.joint_states = None
        self.joint_states_mono = None
        self.joint_states_count = 0
        self.joint_states_history = []  # (mono, names, positions, stamp_ns)
        n.create_subscription(JointState, "/joint_states",
                              self._on_joint_states, qos_reliable(50))

        # --- real follower bridge outputs ------------------------------------
        self.real_joint_states = None
        self.real_joint_states_mono = None
        self.real_joint_states_count = 0
        self.real_joint_states_history = []  # (mono, names, positions, stamp_ns)
        n.create_subscription(JointState, "/real_follower/joint_states",
                              self._on_real_joint_states, qos_reliable(50))

        self.servo_counts = None
        self.servo_counts_mono = None
        self.servo_counts_count = 0
        self.servo_counts_history = []  # (mono, list[int])
        n.create_subscription(Int32MultiArray, "/real_follower/servo_counts",
                              self._on_servo_counts, qos_reliable(20))

        self.target_counts = None
        self.target_counts_mono = None
        self.target_counts_count = 0
        self.target_counts_history = []  # (mono, list[int])
        n.create_subscription(Int32MultiArray, "/real_follower/target_counts",
                              self._on_target_counts, qos_reliable(50))

        # --- real camera (task-7) --------------------------------------------
        self.camera_image = None
        self.camera_image_mono = None
        self.camera_image_count = 0
        self.camera_image_history = []  # (mono, stamp_ns, width, height, encoding)
        n.create_subscription(Image, "/real_camera/image_raw",
                              self._on_camera_image, qos_reliable(5))
        self.camera_info = None
        self.camera_info_mono = None
        self.camera_info_count = 0
        self.camera_info_history = []  # (mono, stamp_ns, width, height, frame_id)
        n.create_subscription(CameraInfo, "/real_camera/camera_info",
                              self._on_camera_info, qos_reliable(10))
        # NOTE: do NOT subscribe to /wrist_camera/* here: a subscription would
        # itself create those topics in `ros2 topic list` and defeat the
        # "simulated wrist camera topics are absent" check.  Absence is checked
        # with `ros2 topic list` (no publisher => not listed), the patched-URDF
        # /robot_description and the gzserver log instead.

        # --- raw TF messages (timestamps / tree audit) -----------------------
        self.tf_count = 0
        self.tf_history = []  # (mono, TFMessage)
        self.tf_static_count = 0
        self.tf_static_history = []  # (mono, TFMessage)
        self.latest_tf = {}      # child -> rec
        self.latest_static = {}  # child -> rec
        n.create_subscription(TFMessage, "/tf", self._on_tf, qos_reliable(100))
        n.create_subscription(TFMessage, "/tf_static", self._on_tf_static,
                              qos_transient(100))

        # --- tf2 listener + buffer -------------------------------------------
        self.tf_buffer = tf2_ros.Buffer(cache_time=Duration(seconds=30.0))
        self.tf_listener = tf2_ros.TransformListener(self.tf_buffer, n,
                                                     spin_thread=False)

        # --- publishers -------------------------------------------------------
        self.joint_commands_pub = n.create_publisher(JointState, "/joint_commands", 10)
        self.sim_joint_states_pub = n.create_publisher(JointState, "/joint_states", 20)

    # ---- callbacks ---------------------------------------------------------
    def _on_clock(self, msg):
        now = time.monotonic()
        self.clock = msg
        self.clock_mono = now
        self.clock_count += 1
        self.clock_history.append((now, sec(msg.clock)))
        if len(self.clock_history) > 500:
            del self.clock_history[:250]

    def _on_robot_description(self, msg):
        self.robot_description = msg.data
        self.robot_description_count += 1

    def _on_joint_states(self, msg):
        now = time.monotonic()
        self.joint_states = msg
        self.joint_states_mono = now
        self.joint_states_count += 1
        self.joint_states_history.append(
            (now, list(msg.name), list(msg.position), stamp_ns(msg.header.stamp)))
        if len(self.joint_states_history) > 1000:
            del self.joint_states_history[:500]

    def _on_real_joint_states(self, msg):
        now = time.monotonic()
        self.real_joint_states = msg
        self.real_joint_states_mono = now
        self.real_joint_states_count += 1
        self.real_joint_states_history.append(
            (now, list(msg.name), list(msg.position), stamp_ns(msg.header.stamp)))
        if len(self.real_joint_states_history) > 500:
            del self.real_joint_states_history[:250]

    def _on_servo_counts(self, msg):
        now = time.monotonic()
        self.servo_counts = msg
        self.servo_counts_mono = now
        self.servo_counts_count += 1
        self.servo_counts_history.append((now, list(msg.data)))
        if len(self.servo_counts_history) > 500:
            del self.servo_counts_history[:250]

    def _on_target_counts(self, msg):
        now = time.monotonic()
        self.target_counts = msg
        self.target_counts_mono = now
        self.target_counts_count += 1
        self.target_counts_history.append((now, list(msg.data)))
        if len(self.target_counts_history) > 1000:
            del self.target_counts_history[:500]

    def _on_camera_image(self, msg):
        now = time.monotonic()
        self.camera_image = msg
        self.camera_image_mono = now
        self.camera_image_count += 1
        self.camera_image_history.append(
            (now, stamp_ns(msg.header.stamp), int(msg.width), int(msg.height),
             msg.encoding))
        if len(self.camera_image_history) > 300:
            del self.camera_image_history[:150]

    def _on_camera_info(self, msg):
        now = time.monotonic()
        self.camera_info = msg
        self.camera_info_mono = now
        self.camera_info_count += 1
        self.camera_info_history.append(
            (now, stamp_ns(msg.header.stamp), int(msg.width), int(msg.height),
             msg.header.frame_id))
        if len(self.camera_info_history) > 300:
            del self.camera_info_history[:150]

    def _store_tf(self, msg, target, mono):
        for tr in msg.transforms:
            target[tr.child_frame_id] = {
                "parent": tr.header.frame_id,
                "child": tr.child_frame_id,
                "stamp_ns": stamp_ns(tr.header.stamp),
                "mono": mono,
                "transform": tr.transform,
            }

    def _on_tf(self, msg):
        now = time.monotonic()
        self.tf_count += 1
        self.tf_history.append((now, msg))
        if len(self.tf_history) > 400:
            del self.tf_history[:200]
        self._store_tf(msg, self.latest_tf, now)

    def _on_tf_static(self, msg):
        now = time.monotonic()
        self.tf_static_count += 1
        self.tf_static_history.append((now, msg))
        self._store_tf(msg, self.latest_static, now)

    # ---- spinning / waiting -------------------------------------------------
    def spin(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            rclpy.spin_once(self.node, timeout_sec=min(
                0.05, max(0.0, end - time.monotonic())))

    def wait_for(self, predicate, timeout, poll=0.05):
        """Spin until predicate() is truthy.  Returns (ok, elapsed_s)."""
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            rclpy.spin_once(self.node, timeout_sec=poll)
            try:
                if predicate():
                    return True, time.monotonic() - start
            except Exception:
                pass
        return False, time.monotonic() - start

    # ---- derived helpers -----------------------------------------------------
    def sim_now(self):
        if self.clock is None:
            return None
        return sec(self.clock.clock)

    def latest_sim_js(self):
        if not self.joint_states_history:
            return None
        return self.joint_states_history[-1]

    def latest_real_js(self):
        if not self.real_joint_states_history:
            return None
        return self.real_joint_states_history[-1]

    def rate_hz(self, history, window_s=2.0):
        if len(history) < 2:
            return 0.0
        newest = history[-1][0]
        cutoff = newest - window_s
        samples = [h for h in history if h[0] >= cutoff]
        if len(samples) < 2:
            return 0.0
        span = samples[-1][0] - samples[0][0]
        if span <= 0:
            return 0.0
        return (len(samples) - 1) / span

    def tf_edges(self):
        """dict child -> list of (parent, stamp_ns, source)."""
        out = {}
        for rec in self.latest_tf.values():
            out.setdefault(rec["child"], []).append(
                (rec["parent"], rec["stamp_ns"], "tf"))
        for rec in self.latest_static.values():
            out.setdefault(rec["child"], []).append(
                (rec["parent"], rec["stamp_ns"], "tf_static"))
        return out

    def lookup(self, parent, child, at_ns=None, timeout=0.5):
        t = Time() if at_ns is None else Time(nanoseconds=int(at_ns))
        return self.tf_buffer.lookup_transform(parent, child, t,
                                               timeout=Duration(seconds=float(timeout)))

    # ---- publishing -----------------------------------------------------------
    def publish_joint_commands(self, positions):
        msg = JointState()
        msg.header.stamp = self.node.get_clock().now().to_msg()
        msg.name = list(JOINT_ORDER)
        msg.position = [float(p) for p in positions]
        self.joint_commands_pub.publish(msg)

    def publish_sim_joint_states(self, positions, stamp_s=None):
        """Synthetic simulation /joint_states (used only in bridge-only mode)."""
        msg = JointState()
        if stamp_s is None:
            stamp_s = time.time()
        sec_i = int(stamp_s)
        msg.header.stamp.sec = sec_i
        msg.header.stamp.nanosec = int((stamp_s - sec_i) * 1e9)
        msg.name = list(JOINT_ORDER)
        msg.position = [float(p) for p in positions]
        self.sim_joint_states_pub.publish(msg)

    def publish_sim_for(self, positions, duration_s, rate_hz=50.0):
        """Publish synthetic /joint_states continuously while spinning."""
        period = 1.0 / rate_hz
        end = time.monotonic() + duration_s
        while time.monotonic() < end:
            self.publish_sim_joint_states(positions)
            rclpy.spin_once(self.node, timeout_sec=0.0)
            time.sleep(period)

    def close(self):
        try:
            self.tf_listener = None
            self.node.destroy_node()
        except Exception:
            pass


class LaunchProcess:
    """Run a ROS command in its own process group, log output, clean shutdown.

    cmd=None  -> ["ros2", "launch", "real_bring_up", "bring_up.launch.py"] + args
    cmd=[...] -> explicit command (e.g. `ros2 run real_bring_up follower_bridge ...`)
    """

    def __init__(self, launch_args=None, log_path=None, cmd=None, cwd=None, env=None):
        self.log_path = log_path
        self.launch_args = list(launch_args or [])
        if log_path:
            os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
            self._fh = open(log_path, "w", encoding="utf-8")
        else:
            self._fh = None
        if cmd is None:
            cmd = ["ros2", "launch", "real_bring_up", "bring_up.launch.py"] + self.launch_args
        self.cmd = list(cmd)
        if self._fh is not None:
            self._fh.write("# CMD: " + " ".join(self.cmd) + "\n")
            self._fh.flush()
        self.proc = subprocess.Popen(
            self.cmd, stdout=self._fh, stderr=subprocess.STDOUT,
            start_new_session=True, cwd=cwd, env=env)
        try:
            self.pgid = os.getpgid(self.proc.pid)
        except ProcessLookupError:
            self.pgid = self.proc.pid
        self.stopped = False

    def log_text(self):
        if not self.log_path:
            return ""
        try:
            with open(self.log_path, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except OSError:
            return ""

    def alive(self):
        return self.proc.poll() is None

    def wait_exit(self, timeout):
        try:
            self.proc.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            return False

    def stop(self, timeout=10.0):
        """SIGINT the group (ROS launch/node handle graceful shutdown), then
        escalate if anything in the group survives."""
        if self.stopped:
            return
        self.stopped = True
        try:
            if self.proc.poll() is None:
                self._signal_group(signal.SIGINT)
                self.wait_exit(timeout)
        finally:
            for sig, grace in ((signal.SIGINT, 2.0), (signal.SIGTERM, 2.0),
                               (signal.SIGKILL, 1.0)):
                if not self._group_alive():
                    break
                self._signal_group(sig)
                time.sleep(grace)
            try:
                if self.proc.poll() is None:
                    self.proc.kill()
                    self.proc.wait(timeout=2.0)
            except Exception:
                pass
            if self._fh is not None:
                try:
                    self._fh.close()
                except Exception:
                    pass

    def _signal_group(self, sig):
        try:
            os.killpg(self.pgid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    def _group_alive(self):
        try:
            os.killpg(self.pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return False


def group_processes(pgid):
    """List (pid, cmdline) of all live processes in process group `pgid`."""
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % pid, "r", encoding="utf-8",
                      errors="replace") as fh:
                stat = fh.read()
            rest = stat.rsplit(")", 1)[1].split()
            pgrp = int(rest[2])  # state, ppid, pgrp
            if pgrp != pgid:
                continue
            with open("/proc/%s/cmdline" % pid, "rb") as fh:
                cmd = fh.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
            out.append((int(pid), cmd))
        except (OSError, IndexError, ValueError):
            continue
    return out
