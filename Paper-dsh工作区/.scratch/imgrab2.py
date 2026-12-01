#!/usr/bin/env python3
"""抓取 /wrist_camera/image_raw 若干帧存为 PNG（调试工具）。"""
import sys
import rclpy
from rclpy.node import Node
from sensor_msgs.msg import Image
import numpy as np
from PIL import Image as PILImage

prefix = sys.argv[1]
max_frames = int(sys.argv[2]) if len(sys.argv) > 2 else 2


class Saver(Node):
    def __init__(self):
        super().__init__('imgrab')
        self.count = 0
        self.create_subscription(Image, '/wrist_camera/image_raw', self.cb, 10)

    def cb(self, msg):
        if self.count >= max_frames:
            return
        arr = np.frombuffer(msg.data, dtype=np.uint8).reshape(msg.height, msg.width, 3)
        PILImage.fromarray(arr).save('%s_%02d.png' % (prefix, self.count))
        print('saved %d %dx%d %s' % (self.count, msg.width, msg.height, msg.encoding), flush=True)
        self.count += 1


rclpy.init()
node = Saver()
while rclpy.ok() and node.count < max_frames:
    rclpy.spin_once(node, timeout_sec=0.5)
node.destroy_node()
try:
    rclpy.shutdown()
except Exception:
    pass
