#!/usr/bin/env python3
"""IK end-to-end test: Gazebo follower + PTY STS3215 emulator + ik_node.

Runs a complete real_bring_up launch (rviz:=false, camera mock generated on the
fly), exercises /ik/solve and /ik_target, verifies the simulated follower
reaches the IK solution, the real (PTY-emulated) follower mirrors it with torque
enabled and gripper untouched, and failed targets do not move the arm.

Run after sourcing ROS 2 Humble and the workspace install:
    python3 verify_ik_e2e.py [--mode pose|position] [--domain 93]
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import rclpy
from rclpy.node import Node
from geometry_msgs.msg import PoseStamped
from sensor_msgs.msg import JointState
from real_bring_up.srv import SolveIK

TEST_DIR = Path(__file__).resolve().parent
EMU = TEST_DIR / "sts3215_emulator.py"
ARM = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll"]
ALL6 = ARM + ["gripper"]
# Pose of the FK of q = [0.35, 0.25, -0.45, 0.30, 0.20] in base_link.
TARGET_P = (0.389817634, -0.129802769, 0.227006501)
TARGET_Q = (0.073542516, 0.737905223, -0.166404467, 0.649920714)
GOAL = [0.35, 0.25, -0.45, 0.30, 0.20]


def make_pose(frame="base_link", ori=TARGET_Q, p=TARGET_P):
    msg = PoseStamped()
    msg.header.frame_id = frame
    msg.header.stamp.sec = int(time.time())
    msg.pose.position.x, msg.pose.position.y, msg.pose.position.z = [float(v) for v in p]
    msg.pose.orientation.x, msg.pose.orientation.y, msg.pose.orientation.z, msg.pose.orientation.w = [
        float(v) for v in ori]
    return msg


def write_mock_ppm(path):
    """Tiny valid PPM image so real_camera has a test frame (no camera needed)."""
    width, height = 64, 48
    rows = []
    for y in range(height):
        row = bytearray()
        for x in range(width):
            row.extend((200 if x < width // 2 else 30,
                        30 if y < height // 2 else 200,
                        40 if x < width // 2 else 220))
        rows.append(bytes(row))
    path.write_bytes(("P6\n%d %d\n255\n" % (width, height)).encode() + b"".join(rows))


class Probe(Node):
    def __init__(self):
        super().__init__("ik_e2e_probe")
        self.joints = {}
        self.create_subscription(JointState, "/joint_states", self.on_js, 20)
        self.cli = self.create_client(SolveIK, "/ik/solve")
        self.pub = self.create_publisher(PoseStamped, "/ik_target", 10)

    def on_js(self, msg):
        self.joints = dict(zip(msg.name, msg.position))

    def wait(self, pred, timeout, what):
        end = time.time() + timeout
        while time.time() < end:
            rclpy.spin_once(self, timeout_sec=0.05)
            if pred():
                return
        raise AssertionError("timeout waiting for " + what)

    def solve(self, pose, mode, seed=None):
        request = SolveIK.Request()
        request.target = pose
        request.seed = list(seed) if seed is not None else []
        request.mode = mode
        if not self.cli.wait_for_service(timeout_sec=10):
            raise AssertionError("/ik/solve unavailable")
        future = self.cli.call_async(request)
        rclpy.spin_until_future_complete(self, future, timeout_sec=10)
        if not future.done():
            raise AssertionError("service call timed out")
        return future.result()

    def arm(self):
        return [self.joints.get(name, float("nan")) for name in ARM]

    def near(self, expected, tolerance):
        return all(abs(v - e) <= tolerance for v, e in zip(self.arm(), expected))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["pose", "position"], default="pose",
                        help="IK task mode for /ik_target execution")
    parser.add_argument("--domain", type=int, default=93,
                        help="isolated ROS_DOMAIN_ID (default 93)")
    parser.add_argument("--log-dir", default="",
                        help="directory for launch/emulator logs (default: temp dir)")
    args = parser.parse_args()

    domain = str(args.domain)
    master = "http://127.0.0.1:%d" % (11300 + args.domain)
    log_dir = Path(args.log_dir) if args.log_dir else Path(tempfile.mkdtemp(prefix="so101_ik_e2e_"))
    log_dir.mkdir(parents=True, exist_ok=True)
    mock = log_dir / "mock.ppm"
    write_mock_ppm(mock)

    # The probe node in this process and the launched ROS processes must use
    # the same isolated domain/master; set both here before rclpy.init().
    os.environ["ROS_DOMAIN_ID"] = domain
    os.environ["GAZEBO_MASTER_URI"] = master
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": domain, "GAZEBO_MASTER_URI": master})
    env.pop("DISPLAY", None)

    ready = log_dir / "emu_ready.txt"
    if ready.exists():
        ready.unlink()
    emu = subprocess.Popen(
        [sys.executable, str(EMU), "--mode", "ch343", "--ready-file", str(ready),
         "--log", str(log_dir / "emu.jsonl"), "--state-file", str(log_dir / "emu_state.json"),
         "--control-file", str(log_dir / "emu_control.json"), "--run-seconds", "70"],
        stdout=open(log_dir / "emu.log", "w"), stderr=subprocess.STDOUT, env=env,
        start_new_session=True)
    launch = None
    launch_log = None
    node = None
    try:
        pty = None
        end = time.time() + 10
        while time.time() < end:
            if ready.exists():
                for line in ready.read_text().splitlines():
                    if line.startswith("PTY_SLAVE="):
                        pty = line.split("=", 1)[1].strip()
                if pty:
                    break
            time.sleep(0.1)
        assert pty, "emulator PTY not ready"

        launch_log = open(log_dir / "launch.log", "w")
        launch = subprocess.Popen(
            ["ros2", "launch", "real_bring_up", "bring_up.launch.py",
             "rviz:=false", "follower_port:=" + pty,
             "camera_mock_image:=" + str(mock),
             "ik_task_mode:=" + args.mode, "ik_max_joint_speed:=0.4"],
            stdout=launch_log, stderr=subprocess.STDOUT, env=env, start_new_session=True)

        rclpy.init()
        node = Probe()
        node.wait(lambda: all(name in node.joints for name in ALL6) and node.cli.service_is_ready(),
                  45, "joint_states and /ik/solve")
        assert node.near([0.0] * 5, 0.03), "initial arm should be at the zero pose"
        print("initial joints:", {name: round(node.joints[name], 4) for name in ALL6})

        pose_solution = node.solve(make_pose(), "pose")
        print("service pose:", pose_solution.success, pose_solution.message)
        assert pose_solution.success and len(pose_solution.positions) == 5, pose_solution.message
        assert all(abs(v - e) <= 0.01 for v, e in zip(pose_solution.positions, GOAL))
        assert pose_solution.position_error <= 1e-4
        assert pose_solution.orientation_error <= 1e-3

        position_solution = node.solve(make_pose(ori=(0.0, 0.0, 0.0, 0.0)), "position")
        print("service position:", position_solution.success, position_solution.message)
        assert position_solution.success and len(position_solution.positions) == 5
        assert position_solution.position_error <= 1e-4

        unreachable = node.solve(make_pose(p=(2.0, 0.0, 0.0)), "pose")
        print("service unreachable:", unreachable.success, unreachable.message)
        assert not unreachable.success and not unreachable.positions
        assert unreachable.position_error > 1e-3
        world_frame = node.solve(make_pose(frame="world"), "pose")
        print("service world frame:", world_frame.success, world_frame.message)
        assert not world_frame.success and not world_frame.positions

        # Execute through /ik_target with the requested task mode and verify the
        # simulated follower reaches exactly the service solution.
        if args.mode == "pose":
            exec_target = make_pose()
            exec_solution = list(pose_solution.positions)
        else:
            exec_target = make_pose(ori=(0.0, 0.0, 0.0, 0.0))
            exec_solution = list(position_solution.positions)
        node.pub.publish(exec_target)
        node.wait(lambda: node.near(exec_solution, 1e-3), 8.0,
                  "simulated follower to reach the IK solution via /ik_target")
        time.sleep(1.0)
        rclpy.spin_once(node, timeout_sec=0.1)
        print("after /ik_target (%s):" % args.mode, [round(v, 5) for v in node.arm()])

        state = json.load(open(log_dir / "emu_state.json"))
        print("emu present:", state.get("present"), "torque_enable:", state.get("torque_enable"))
        for sid in [str(i) for i in range(1, 7)]:
            assert state.get("torque_enable", {}).get(sid) == 1, "torque must stay enabled"
        present = [float(state["present"][str(i)]) for i in range(1, 7)]
        assert any(abs(count - 2048) > 5 for count in present[:5]), present
        assert abs(present[5] - 2048) <= 1, "gripper must stay untouched"
        assert abs(node.joints["gripper"]) < 0.3, node.joints["gripper"]

        # Rejected targets must not move the arm.
        before = node.arm()
        node.pub.publish(make_pose(p=(2.0, 0.0, 0.0), ori=(0.0, 0.0, 0.0, 0.0)))
        for _ in range(20):
            time.sleep(0.1)
            rclpy.spin_once(node, timeout_sec=0.05)
        after = node.arm()
        assert all(abs(a - b) <= 5e-4 for a, b in zip(before, after)), (before, after)
        node.pub.publish(make_pose(frame="world"))
        for _ in range(20):
            time.sleep(0.1)
            rclpy.spin_once(node, timeout_sec=0.05)
        after2 = node.arm()
        assert all(abs(a - b) <= 5e-4 for a, b in zip(before, after2)), (before, after2)
        final_present = [float(json.load(open(log_dir / "emu_state.json"))["present"][str(i)])
                         for i in range(1, 7)]
        print("final real follower present:", final_present)
        print("failed targets left the arm unchanged: PASS")
        print("log dir:", log_dir)
        print("IK_E2E_RESULT: PASS (%s)" % args.mode)
    finally:
        if node is not None:
            try:
                node.destroy_node()
            except Exception:
                pass
        if rclpy.ok():
            rclpy.shutdown()
        for proc in (launch, emu):
            if proc is not None and proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGINT)
                except ProcessLookupError:
                    pass
        for proc in (launch, emu):
            if proc is None:
                continue
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=3)
        if launch_log is not None:
            launch_log.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - test script prints a concise failure
        print("IK_E2E_RESULT: FAIL:", repr(exc))
        sys.exit(1)
