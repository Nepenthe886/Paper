#!/usr/bin/env python3
"""Probe /real_camera/image_raw + /real_camera/camera_info (test helper)."""
import json, sys, time
import rclpy
from rclpy.node import Node
from sensor_msgs.msg import Image, CameraInfo

out_path = sys.argv[1] if len(sys.argv) > 1 else 'cam_probe.json'
duration = float(sys.argv[2]) if len(sys.argv) > 2 else 2.0
res = {'images': 0, 'infos': 0, 'first': None, 'last': None, 'info': None}

class Probe(Node):
    def __init__(self):
        super().__init__('cam_probe')
        self.create_subscription(Image, '/real_camera/image_raw', self.on_img, 10)
        self.create_subscription(CameraInfo, '/real_camera/camera_info', self.on_info, 10)
    def on_img(self, msg):
        res['images'] += 1
        if res['first'] is None:
            res['first'] = (msg.header.stamp.sec, msg.header.stamp.nanosec)
            res['encoding'] = msg.encoding
            res['width'] = msg.width
            res['height'] = msg.height
            res['step'] = msg.step
            res['frame_id'] = msg.header.frame_id
            res['is_bigendian'] = msg.is_bigendian
            # sample quadrant centers + center marker
            w, h = msg.width, msg.height
            data = bytes(msg.data)
            def px(x, y):
                i = y * msg.step + x * 3
                return [data[i], data[i+1], data[i+2]]
            res['samples'] = {
                'TL': px(w//4, h//4), 'TR': px(3*w//4, h//4),
                'BL': px(w//4, 3*h//4), 'BR': px(3*w//4, 3*h//4),
                'center': px(w//2, h//2), 'center_arm': px(w//2, h//4),
            }
            # save frame
            try:
                from PIL import Image as PILImage
                PILImage.frombytes('RGB', (w, h), data).save('mock_recv.png')
                res['saved'] = 'mock_recv.png'
            except Exception as exc:
                res['save_error'] = str(exc)
        res['last'] = (msg.header.stamp.sec, msg.header.stamp.nanosec)
    def on_info(self, msg):
        res['infos'] += 1
        if res['info'] is None:
            res['info'] = {'frame_id': msg.header.frame_id, 'width': msg.width,
                           'height': msg.height, 'distortion_model': msg.distortion_model}

rclpy.init()
node = Probe()
end = time.time() + duration
while time.time() < end:
    rclpy.spin_once(node, timeout_sec=0.05)
node.destroy_node()
rclpy.shutdown()
if res['first'] and res['last']:
    dt = (res['last'][0] - res['first'][0]) + (res['last'][1] - res['first'][1]) * 1e-9
    res['fps'] = (res['images'] - 1) / dt if dt > 0 else None
print(json.dumps(res))
open(out_path, 'w').write(json.dumps(res, indent=1))
