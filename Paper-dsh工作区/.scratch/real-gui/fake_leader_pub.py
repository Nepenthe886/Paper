#!/usr/bin/env python3
"""TEMPORARY fake leader publisher for RViz display-architecture tests.

Publishes /leader/joint_states and /leader/servo_counts at a fixed rate.  The
joint angles are read from a plain text file (six whitespace/comma separated
floats) every cycle when the file exists, otherwise the default pose below is
used; this makes it easy to move the leader twin between screenshots.  Only
used from .scratch/real-gui, never installed with the package.
"""
import os
import re

import rclpy
from rclpy.node import Node
from rclpy.parameter import Parameter
from sensor_msgs.msg import JointState
from std_msgs.msg import Int32MultiArray

POSE_FILE = os.environ.get(
    'FAKE_POSE_FILE',
    '/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch/real-gui/pose.txt')
DEFAULT_POSE = [0.35, 0.25, -0.45, 0.30, 0.20, 0.50]
JOINT_NAMES = ['shoulder_pan', 'shoulder_lift', 'elbow_flex',
               'wrist_flex', 'wrist_roll', 'gripper']


def read_pose():
    try:
        with open(POSE_FILE) as stream:
            text = stream.read().strip()
        values = [float(v) for v in re.split(r'[\s,]+', text) if v]
        if len(values) == 6:
            return values
    except (OSError, ValueError):
        pass
    return DEFAULT_POSE


class FakeLeader(Node):
    def __init__(self):
        super().__init__(
            'fake_leader_pub',
            parameter_overrides=[Parameter('use_sim_time', value=True)])
        self.pub_js = self.create_publisher(JointState, '/leader/joint_states', 10)
        self.pub_cnt = self.create_publisher(
            Int32MultiArray, '/leader/servo_counts', 10)
        self.timer = self.create_timer(0.02, self.tick)
        self.get_logger().info('fake leader publisher started')

    def tick(self):
        pose = read_pose()
        stamp = self.get_clock().now().to_msg()
        msg = JointState()
        msg.header.stamp = stamp
        msg.header.frame_id = 'leader/base_link'
        msg.name = JOINT_NAMES
        msg.position = [float(v) for v in pose]
        msg.velocity = [0.0] * 6
        msg.effort = [0.0] * 6
        self.pub_js.publish(msg)
        counts = Int32MultiArray()
        counts.data = [2048] * 6
        self.pub_cnt.publish(counts)


def main():
    rclpy.init()
    node = FakeLeader()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        try:
            rclpy.shutdown()
        except Exception:
            pass


if __name__ == '__main__':
    main()
