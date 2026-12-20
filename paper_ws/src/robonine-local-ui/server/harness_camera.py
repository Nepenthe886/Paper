#!/usr/bin/env python3
"""Harness 相机流/抓拍助手。

支持三类画面（--kind）:
  wrist       腕部 USB 相机（V4L2，默认 /dev/soarm101-camera，回退 /dev/video0）
  d435_rgb    RealSense D435 彩色（ROS 2 话题 /camera/color/image_raw，需 realsense 驱动在运行）
  d435_depth  RealSense D435 深度（/camera/aligned_depth_to_color/image_raw，16UC1 毫米，彩色化显示）

输出模式:
  --stream    以 4 字节小端长度 + JPEG 帧写 stdout（由 server/index.mjs 转成 MJPEG）
  --once      抓一帧，直接把 JPEG 写 stdout 后退出（用于对话附带画面）

依赖: python3 + cv2 + numpy；d435_* 还需 ROS 2 Humble 环境（由 harness_camera.sh 负责 source）。
"""
import argparse
import os
import struct
import sys
import time

import cv2
import numpy as np


def emit_stream(jpeg):
    try:
        sys.stdout.buffer.write(struct.pack("<I", len(jpeg)))
        sys.stdout.buffer.write(jpeg)
        sys.stdout.buffer.flush()
    except (BrokenPipeError, OSError):
        raise SystemExit(0)


def emit_once(jpeg):
    try:
        sys.stdout.buffer.write(jpeg)
        sys.stdout.buffer.flush()
    except (BrokenPipeError, OSError):
        raise SystemExit(0)


def open_wrist(device=None, width=640, height=480):
    cands = []
    if device:
        cands.append(device)
    if os.environ.get("SOARM_HARNESS_WRIST_DEVICE"):
        cands.append(os.environ["SOARM_HARNESS_WRIST_DEVICE"])
    cands += ["/dev/soarm101-camera", "/dev/video0"]
    for dev in cands:
        try:
            if not os.path.exists(dev):
                continue
            cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
            if not cap.isOpened():
                cap.release()
                continue
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            ok, _ = cap.read()
            if ok:
                return cap, dev
            cap.release()
        except Exception:
            continue
    return None, None


def stream_wrist(args):
    cap, dev = open_wrist(args.device, args.width, args.height)
    if cap is None:
        print("[harness_camera] 无法打开腕部相机（/dev/soarm101-camera 或 /dev/video0）", file=sys.stderr)
        return 2
    interval = 1.0 / max(1.0, args.fps)
    try:
        if args.once:
            ok, frame = False, None
            for _ in range(30):
                ok, frame = cap.read()
                if ok and frame is not None:
                    break
                time.sleep(0.05)
            if not ok or frame is None:
                print("[harness_camera] 腕部相机读帧失败", file=sys.stderr)
                return 2
            okj, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, args.quality])
            if not okj:
                return 2
            emit_once(buf.tobytes())
            return 0
        last = 0.0
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                time.sleep(0.05)
                continue
            now = time.time()
            if now - last < interval:
                continue
            last = now
            okj, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, args.quality])
            if okj:
                emit_stream(buf.tobytes())
    finally:
        cap.release()
    return 0


def colorize_depth(d16, near_mm=200.0, far_mm=1500.0):
    d = d16.astype(np.float32)
    valid = d > 0
    norm = np.clip((d - near_mm) / max(1.0, far_mm - near_mm), 0.0, 1.0)
    norm8 = (norm * 255.0).astype(np.uint8)
    color = cv2.applyColorMap(norm8, cv2.COLORMAP_JET)
    color[~valid] = 0
    # 底部刻度条 + 文字（ASCII，避免 OpenCV 中文字体问题）
    h, w = color.shape[:2]
    bar_w, bar_h = 160, 10
    x0, y0 = w - bar_w - 10, h - 20
    grad = np.linspace(0, 255, bar_w, dtype=np.uint8).reshape(1, bar_w)
    grad = cv2.applyColorMap(np.repeat(grad, bar_h, axis=0), cv2.COLORMAP_JET)
    color[y0:y0 + bar_h, x0:x0 + bar_w] = grad
    cv2.putText(color, "0.2m", (x0, y0 - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.putText(color, "1.5m", (x0 + bar_w - 36, y0 - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
    return color


def stream_ros(args):
    try:
        import rclpy
        from rclpy.node import Node
        from rclpy.qos import qos_profile_sensor_data
        from sensor_msgs.msg import Image
    except Exception as exc:  # noqa: BLE001
        print(f"[harness_camera] ROS 2 Python 环境不可用: {exc}", file=sys.stderr)
        return 2
    if args.kind == "d435_rgb":
        topic = args.topic or os.environ.get("SOARM_HARNESS_D435_RGB_TOPIC", "/camera/color/image_raw")
    else:
        topic = args.topic or os.environ.get("SOARM_HARNESS_D435_DEPTH_TOPIC", "/camera/aligned_depth_to_color/image_raw")

    rclpy.init()
    node = rclpy.create_node("harness_camera_viewer")
    state = {"msg": None}

    def cb(msg):
        state["msg"] = msg

    node.create_subscription(Image, topic, cb, qos_profile_sensor_data)
    interval = 1.0 / max(1.0, args.fps)
    last_emit = 0.0
    started = time.time()
    printed_wait = False
    try:
        while rclpy.ok():
            rclpy.spin_once(node, timeout_sec=0.05)
            msg = state["msg"]
            if msg is None:
                if not printed_wait:
                    print(f"[harness_camera] 等待话题 {topic} 的画面…", file=sys.stderr)
                    printed_wait = True
                if time.time() - started > args.start_timeout:
                    print(f"[harness_camera] {args.start_timeout:.0f}s 内未收到 {topic} 的画面", file=sys.stderr)
                    return 2
                continue
            now = time.time()
            if not args.once and now - last_emit < interval:
                continue
            last_emit = now
            frame = None
            if args.kind == "d435_rgb":
                enc = (msg.encoding or "").lower()
                if enc not in ("rgb8", "bgr8"):
                    print(f"[harness_camera] 不支持的彩色编码 {msg.encoding}", file=sys.stderr)
                    return 2
                arr = np.frombuffer(msg.data, dtype=np.uint8)
                arr = arr.reshape(msg.height, msg.step)[:, :msg.width * 3].reshape(msg.height, msg.width, 3)
                frame = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR) if enc == "rgb8" else arr.copy()
            else:
                enc = (msg.encoding or "").lower()
                if enc not in ("16uc1", "mono16"):
                    print(f"[harness_camera] 不支持的深度编码 {msg.encoding}", file=sys.stderr)
                    return 2
                arr = np.frombuffer(msg.data, dtype=np.uint16)
                arr = arr.reshape(msg.height, msg.step // 2)[:, :msg.width].copy()
                frame = colorize_depth(arr)
            okj, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, args.quality])
            if not okj:
                continue
            if args.once:
                emit_once(buf.tobytes())
                return 0
            emit_stream(buf.tobytes())
    finally:
        try:
            node.destroy_node()
        except Exception:
            pass
        try:
            rclpy.shutdown()
        except Exception:
            pass
    return 0


def main():
    ap = argparse.ArgumentParser(description="Harness 相机流/抓拍助手")
    ap.add_argument("--kind", required=True, choices=["wrist", "d435_rgb", "d435_depth"])
    ap.add_argument("--stream", action="store_true", help="长度前缀 JPEG 流（默认）")
    ap.add_argument("--once", action="store_true", help="抓一帧 JPEG 到 stdout 后退出")
    ap.add_argument("--device", default=None, help="腕部相机设备（默认自动）")
    ap.add_argument("--topic", default=None, help="覆盖 ROS 话题")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--fps", type=float, default=12.0)
    ap.add_argument("--quality", type=int, default=82)
    ap.add_argument("--start-timeout", type=float, default=10.0)
    args = ap.parse_args()
    if args.kind == "wrist":
        return stream_wrist(args)
    return stream_ros(args)


if __name__ == "__main__":
    sys.exit(main())
