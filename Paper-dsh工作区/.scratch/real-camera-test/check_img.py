import rclpy, numpy as np
from rclpy.node import Node
from sensor_msgs.msg import Image
from PIL import Image as PILImage
import io
class N(Node):
    def __init__(self):
        super().__init__('cam_check'); self.got=False
        self.create_subscription(Image, '/real_camera/image_raw', self.cb, 10)
    def cb(self, m):
        if self.got: return
        self.got=True
        arr=np.frombuffer(m.data,dtype=np.uint8).reshape(m.height,m.width,3)
        print('encoding',m.encoding,'shape',arr.shape,'step',m.step,'frame',m.header.frame_id)
        print('quadrants TL,TR,BL,BR mean RGB:', [tuple(np.round(arr[y:y+60,x:x+60].mean(axis=(0,1))).astype(int)) for y,x in [(10,10),(10,500),(400,10),(400,500)]])
        PILImage.fromarray(arr).save('.scratch/real-camera-test/received.png')
rclpy.init(); n=N()
while rclpy.ok() and not n.got: rclpy.spin_once(n, timeout_sec=0.2)
n.destroy_node(); rclpy.shutdown()
