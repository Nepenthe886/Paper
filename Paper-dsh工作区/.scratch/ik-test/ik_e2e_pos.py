#!/usr/bin/env python3
"""IK E2E: real Gazebo follower + PTY STS3215 follower + ik_node.
Checks service solve, /ik_target execution (pose mode), failed targets do not move,
and the real follower mirrors the IK motion."""
import json, os, signal, subprocess, sys, time
import rclpy
from rclpy.node import Node
from geometry_msgs.msg import PoseStamped
from sensor_msgs.msg import JointState
from real_bring_up.srv import SolveIK

WS = "/home/nepenthe/zmf/Paper/Paper-dsh工作区"
LOG_DIR = WS + "/.scratch/ik-test"
EMU = "/home/nepenthe/zmf/Paper/paper_ws/src/real/test/sts3215_emulator.py"
MOCK = WS + "/.scratch/real-gui/mock_camera.png"
TARGET_P = (0.389817634, -0.129802769, 0.227006501)
TARGET_Q = (0.073542516, 0.737905223, -0.166404467, 0.649920714)
GOAL = [0.35, 0.25, -0.45, 0.30, 0.20]
ARM = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll"]
ALL6 = ARM + ["gripper"]

def make_pose(frame="base_link", ori=TARGET_Q, p=TARGET_P):
    msg = PoseStamped()
    msg.header.frame_id = frame
    msg.header.stamp.sec = int(time.time())
    msg.pose.position.x, msg.pose.position.y, msg.pose.position.z = p
    msg.pose.orientation.x, msg.pose.orientation.y, msg.pose.orientation.z, msg.pose.orientation.w = ori
    return msg

class Probe(Node):
    def __init__(self):
        super().__init__("ik_e2e_probe")
        self.joints = {}
        self.create_subscription(JointState, "/joint_states", self.on_js, 20)
        self.cli = self.create_client(SolveIK, "/ik/solve")
        self.pub = self.create_publisher(PoseStamped, "/ik_target", 10)
        self.solutions = []
    def on_js(self, msg):
        self.joints = dict(zip(msg.name, msg.position))
    def wait(self, pred, timeout, what):
        end = time.time() + timeout
        while time.time() < end:
            rclpy.spin_once(self, timeout_sec=0.05)
            if pred():
                return True
        raise AssertionError("timeout waiting for " + what)
    def solve(self, pose, mode, seed=None):
        req = SolveIK.Request()
        req.target = pose
        req.seed = list(seed) if seed is not None else []
        req.mode = mode
        assert self.cli.wait_for_service(timeout_sec=10), "/ik/solve unavailable"
        fut = self.cli.call_async(req)
        rclpy.spin_until_future_complete(self, fut, timeout_sec=10)
        assert fut.done(), "service call timed out"
        return fut.result()
    def arm(self):
        return [self.joints.get(n, float("nan")) for n in ARM]
    def near(self, expected, tol):
        vals = self.arm()
        return all(abs(v - e) <= tol for v, e in zip(vals, expected))

def main():
    os.makedirs(LOG_DIR, exist_ok=True)
    ready = LOG_DIR + "/emu_ready.txt"
    for f in (ready,):
        if os.path.exists(f): os.remove(f)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "89", "GAZEBO_MASTER_URI": "http://127.0.0.1:11389",
                "HOME": WS + "/.scratch/home"})
    env.pop("DISPLAY", None)
    emu = subprocess.Popen([sys.executable, EMU, "--mode", "ch343", "--ready-file", ready,
                            "--log", LOG_DIR + "/emu.jsonl", "--state-file", LOG_DIR + "/emu_state.json",
                            "--control-file", LOG_DIR + "/emu_control.json", "--run-seconds", "70"],
                           stdout=open(LOG_DIR + "/emu.log", "w"), stderr=subprocess.STDOUT, env=env,
                           start_new_session=True)
    end = time.time() + 10
    pty = None
    while time.time() < end:
        if os.path.exists(ready):
            for line in open(ready):
                if line.startswith("PTY_SLAVE="):
                    pty = line.strip().split("=", 1)[1]
            if pty: break
        time.sleep(0.1)
    assert pty, "emulator PTY not ready"
    print("PTY:", pty)
    launch_log = open(LOG_DIR + "/launch.log", "w")
    launch = subprocess.Popen(["ros2", "launch", "real_bring_up", "bring_up.launch.py",
                               "rviz:=false", "follower_port:=" + pty,
                               "camera_mock_image:=" + MOCK,
                               "ik_task_mode:=position", "ik_max_joint_speed:=0.4"],
                              stdout=launch_log, stderr=subprocess.STDOUT, env=env,
                              start_new_session=True)
    rclpy.init()
    node = Probe()
    try:
        node.wait(lambda: all(n in node.joints for n in ALL6) and node.cli.service_is_ready(),
                  45, "joint_states and /ik/solve")
        print("initial joints:", {n: round(node.joints[n], 4) for n in ALL6})
        assert node.near([0.0]*5, 0.03), "initial arm should be at zero pose"

        r = node.solve(make_pose(), "pose")
        print("service pose:", r.success, r.message, "positions=", [round(x, 5) for x in r.positions])
        assert r.success and len(r.positions) == 5, r.message
        assert all(abs(v - e) <= 0.01 for v, e in zip(r.positions, GOAL)), r.positions
        assert r.position_error <= 1e-4 and r.orientation_error <= 1e-3

        rpos = node.solve(make_pose(ori=(0.0, 0.0, 0.0, 0.0)), "position")
        print("service position:", rpos.success, rpos.message)
        assert rpos.success and len(rpos.positions) == 5
        assert rpos.position_error <= 1e-4

        rbad = node.solve(make_pose(p=(2.0, 0.0, 0.0)), "pose")
        print("service unreachable:", rbad.success, rbad.message)
        assert not rbad.success and len(rbad.positions) == 0 and rbad.position_error > 1e-3
        rframe = node.solve(make_pose(frame="world"), "pose")
        print("service world frame:", rframe.success, rframe.message)
        assert not rframe.success and len(rframe.positions) == 0

        # Execute a position target through /ik_target (default task_mode=position).
        node.pub.publish(make_pose(ori=(0.0, 0.0, 0.0, 0.0)))
        solution = list(rpos.positions)
        node.wait(lambda: node.near(solution, 1e-3), 8.0,
                  "arm to reach position solution via /ik_target (default position mode)")
        time.sleep(1.0)
        rclpy.spin_once(node, timeout_sec=0.1)
        print("after /ik_target position:", [round(x, 5) for x in node.arm()])
        state = json.load(open(LOG_DIR + "/emu_state.json"))
        print("emu servo present:", state.get("present"), "torque_enable:", state.get("torque_enable"))
        for sid in [str(i) for i in range(1, 7)]:
            assert state.get("torque_enable", {}).get(sid) == 1, "torque should stay enabled"
        # Keep gripper untouched and ensure real follower moved with sim.
        assert abs(node.joints["gripper"]) < 0.3, node.joints["gripper"]
        moved = [float(state["present"][str(i)]) for i in range(1, 7)]
        assert any(abs(c - 2048) > 5 for c in moved[:5]), moved
        print("real follower present counts:", moved)

        # Failed targets must not move the arm.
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
        state = json.load(open(LOG_DIR + "/emu_state.json"))
        final_present = [float(state["present"][str(i)]) for i in range(1, 7)]
        print("final real follower present:", final_present)
        assert any(abs(p - 2048) > 5 for p in final_present[:5]), final_present
        print("failed targets left the arm unchanged: PASS")
        print("IK_E2E_RESULT: PASS")
    finally:
        try:
            node.destroy_node()
        except Exception:
            pass
        rclpy.shutdown()
        for proc in (launch, emu):
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGINT)
                except ProcessLookupError:
                    pass
        for proc in (launch, emu):
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                try: os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError: pass
                proc.wait(timeout=3)
        launch_log.close()

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("IK_E2E_RESULT: FAIL:", repr(e))
        sys.exit(1)
