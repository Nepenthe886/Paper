#!/usr/bin/env python3
"""抓取摄像头一帧，调用 qwen3vl_detect.py 做物体识别（抓帧 + 识别一条命令）。

支持两种取图方式：
  1) USB / V4L2 摄像头（默认）：OpenCV 直接读 /dev/videoN（本机 /dev/video0 是 ARC USB 相机）
  2) RealSense D435（ROS 2）：--ros-topic /camera/color/image_raw
     需先启动驱动：ros2 launch realsense_d435_bringup d435.launch.py
     并在已 source ROS/workspace 环境的终端里运行本脚本。

用法（在项目根目录下）:
    python3 scripts/camera_detect.py                    # 默认 /dev/video0
    python3 scripts/camera_detect.py --device 0
    python3 scripts/camera_detect.py --scan             # 扫描哪个 /dev/videoN 能出帧
    python3 scripts/camera_detect.py --out captures/cam.jpg
    python3 scripts/camera_detect.py --ros-topic /camera/color/image_raw
    python3 scripts/camera_detect.py --raw --prompt "图里有什么？"
"""

import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
DETECT = os.path.join(HERE, "qwen3vl_detect.py")
DEFAULT_DEVICE = "0"


def _open(spec):
    import cv2
    dev = f"/dev/video{spec}" if str(spec).isdigit() else str(spec)
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        cap.release()
        return None, dev
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    for _ in range(5):  # 丢弃开头几帧，等自动曝光/白平衡稳定
        cap.read()
    return cap, dev


def _probe_subprocess(dev):
    """在子进程里试抓一帧，超时 6 秒，避免 RealSense 的 V4L2 节点打开时卡住。"""
    code = (
        "import cv2,sys\n"
        "cap=cv2.VideoCapture(sys.argv[1],cv2.CAP_V4L2)\n"
        "ok=cap.isOpened()\n"
        "f=None\n"
        "if ok:\n"
        "    for _ in range(3):\n"
        "        _,f=cap.read()\n"
        "cap.release()\n"
        "print('OK %dx%d'%(f.shape[1],f.shape[0]) if f is not None else ('OPEN_NOFRAME' if ok else 'OPEN_FAIL'))\n"
    )
    try:
        r = subprocess.run([sys.executable, "-c", code, dev],
                           capture_output=True, text=True, timeout=6)
        return (r.stdout.strip() or "OPEN_FAIL")
    except subprocess.TimeoutExpired:
        return "TIMEOUT"


def scan():
    import glob
    found = []
    for dev in sorted(glob.glob("/dev/video*")):
        res = _probe_subprocess(dev)
        if res.startswith("OK"):
            found.append(dev)
            print(f"{dev}: 可用，{res.split()[1]}")
        else:
            print(f"{dev}: {res}")
    if not found:
        print("没有可用的视频设备（检查摄像头连接、/dev/video* 权限）")
    return found


def _save(frame, out=None, label=""):
    import cv2
    if out is None:
        out = os.path.join(BASE, "captures",
                           f"cam_{time.strftime('%Y%m%d-%H%M%S')}.jpg")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    cv2.imwrite(out, frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
    print(f"[信息] {label} 抓帧: {out} ({frame.shape[1]}x{frame.shape[0]})",
          file=sys.stderr)
    return out


def capture(spec, out=None):
    import cv2
    cap, dev = _open(spec)
    if cap is None:
        print(f"[错误] 打不开摄像头 {dev}；可先运行 --scan", file=sys.stderr)
        return None
    ok, frame = False, None
    for _ in range(10):
        ok, frame = cap.read()
        if ok and frame is not None:
            break
        time.sleep(0.2)
    cap.release()
    if not ok or frame is None:
        print(f"[错误] 摄像头 {dev} 读不到画面", file=sys.stderr)
        return None
    return _save(frame, out, f"摄像头 {dev}")


def capture_ros(topic, out=None, timeout=20.0):
    """从 ROS 2 sensor_msgs/Image 话题抓一帧（需已 source ROS 环境）。"""
    try:
        import numpy as np
        import rclpy
        from rclpy.node import Node
        from sensor_msgs.msg import Image
        import cv2
    except Exception as e:  # noqa: BLE001
        print(f"[错误] ROS 2 Python 环境不可用（请先 source /opt/ros/humble/setup.bash "
              f"与 workspace/install/setup.bash）: {e}", file=sys.stderr)
        return None
    from rclpy.qos import QoSProfile, ReliabilityPolicy
    rclpy.init()
    node = rclpy.create_node("camera_detect_capture")
    state = {"msg": None}

    def cb(msg):
        if state["msg"] is None:
            state["msg"] = msg

    qos = QoSProfile(depth=5)
    qos.reliability = ReliabilityPolicy.BEST_EFFORT
    node.create_subscription(Image, topic, cb, qos)
    t0 = time.time()
    try:
        while state["msg"] is None and time.time() - t0 < timeout and rclpy.ok():
            rclpy.spin_once(node, timeout_sec=0.2)
    finally:
        msg = state["msg"]
        node.destroy_node()
        rclpy.shutdown()
    if msg is None:
        print(f"[错误] {timeout:.0f}s 内未收到 ROS 图像话题 {topic} 的消息；"
              f"确认已启动 RealSense 驱动（ros2 launch realsense_d435_bringup "
              f"d435.launch.py）且话题名正确（ros2 topic list | grep image）",
              file=sys.stderr)
        return None
    enc = msg.encoding.lower()
    arr = np.frombuffer(msg.data, dtype=np.uint8)
    img = None
    if enc in ("rgb8", "bgr8"):
        arr = arr.reshape(msg.height, msg.step)[:, :msg.width * 3]
        img = arr.reshape(msg.height, msg.width, 3)
        if enc == "rgb8":
            img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
    elif enc in ("mono8",):
        arr = arr.reshape(msg.height, msg.step)[:, :msg.width]
        img = cv2.cvtColor(arr.reshape(msg.height, msg.width), cv2.COLOR_GRAY2BGR)
    if img is None:
        print(f"[错误] 暂不支持的图像编码 {msg.encoding}（用彩色 rgb8 话题，如 "
              f"/camera/color/image_raw）", file=sys.stderr)
        return None
    return _save(img, out, f"ROS 话题 {topic}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="抓摄像头一帧并用 Qwen3-VL-8B 识别物体")
    ap.add_argument("--device", default=DEFAULT_DEVICE,
                    help="V4L2 摄像头编号（0）或设备路径（/dev/video0），默认 0")
    ap.add_argument("--ros-topic", default=None,
                    help="改用 ROS 2 图像话题抓帧，如 /camera/color/image_raw（RealSense D435）")
    ap.add_argument("--scan", action="store_true", help="扫描可出帧的 /dev/videoN")
    ap.add_argument("--out", default=None, help="抓帧保存路径（默认 captures/cam_<时间>.jpg）")
    ap.add_argument("--model", default="qwen3-vl:8b")
    ap.add_argument("--host", default="http://127.0.0.1:11434")
    ap.add_argument("--num-ctx", type=int, default=8192)
    ap.add_argument("--prompt", default=None, help="自定义提问（默认物体识别 JSON 提示词）")
    ap.add_argument("--raw", action="store_true", help="自由回答（不强制 JSON）")
    ap.add_argument("--save-json", default=None, help="把识别结果 JSON 另存到文件")
    args, extra = ap.parse_known_args(argv)

    if args.scan:
        scan()
        return 0

    if args.ros_topic:
        img = capture_ros(args.ros_topic, args.out)
    else:
        img = capture(args.device, args.out)
    if not img:
        return 1

    cmd = [sys.executable, DETECT, img, "--model", args.model,
           "--host", args.host, "--num-ctx", str(args.num_ctx)]
    if args.prompt is not None:
        cmd += ["--prompt", args.prompt]
    if args.raw:
        cmd += ["--raw"]
    if args.save_json:
        cmd += ["--save-json", args.save_json]
    cmd += extra
    print(f"[信息] 调用识别: {' '.join(cmd)}", file=sys.stderr)
    return subprocess.call(cmd)


if __name__ == "__main__":
    sys.exit(main())
