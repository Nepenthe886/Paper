#!/usr/bin/env python3
"""End-to-end verification for the Intel RealSense D435 on paper_ws.

What it does
------------
1. Runs ``rs-enumerate-devices`` and checks that a RealSense D435 is visible.
2. Starts ``realsense_d435_bringup d435.launch.py`` (unless --no-launch) in an
   isolated ROS domain so it cannot interfere with a running robot stack.
3. Subscribes to the color, depth, aligned-depth and point-cloud topics and
   validates the frames (size / encoding / valid depth pixels / rates).
4. Stops the launch process group cleanly and prints a PASS/FAIL summary.

Run it through ``scripts/verify.sh`` after sourcing ``env.bash``:

    source .../RealSense_D435/env.bash
    bash .../RealSense_D435/scripts/verify.sh

Exit code 0 = all checks passed.
"""

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

COLOR_TOPIC = '/camera/color/image_raw'
DEPTH_TOPIC = '/camera/depth/image_rect_raw'
ALIGNED_TOPIC = '/camera/aligned_depth_to_color/image_raw'
POINTS_TOPIC = '/camera/depth/color/points'

EXPECTED_COLOR = (640, 480)
EXPECTED_DEPTH = (640, 480)
MIN_RATE_HZ = 20.0
MIN_DEPTH_VALID_PCT = 1.0
RATE_WINDOW_S = 6.0


def pause() -> None:
    """Small helper for readable console output."""
    print()


def running_camera_nodes():
    """PIDs of already-running realsense2_camera_node processes (same user)."""
    found = []
    proc = Path('/proc')
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            comm = (entry / 'comm').read_text().strip()
        except OSError:
            continue
        if comm.startswith('realsense2'):
            found.append(int(entry.name))
    return sorted(found)


def enumerate_device():
    """Run rs-enumerate-devices and return (ok, summary, error_text)."""
    exe = shutil.which('rs-enumerate-devices')
    if not exe:
        return False, '', (
            'rs-enumerate-devices 不在 PATH 中。请先 source env.bash，'
            '或重新运行 scripts/build.sh。')

    try:
        result = subprocess.run([exe], capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return False, '', 'rs-enumerate-devices 超时（30 秒）。'
    output = (result.stdout or '') + (result.stderr or '')
    if result.returncode != 0:
        return False, '', f'rs-enumerate-devices 退出码 {result.returncode}\n{output[-1500:]}'
    if 'RealSense D435' not in output:
        return False, '', '未发现 RealSense D435 设备（lsusb -d 8086:0b07 检查连接）:\n' + output[-1500:]

    serial = re.search(r'Serial Number\s*:\s*(\S+)', output)
    firmware = re.search(r'Firmware Version\s*:\s*(\S+)', output)
    usb_type = re.search(r'Usb Type Descriptor\s*:\s*(\S+)', output)
    parts = ['RealSense D435']
    if serial:
        parts.append(f'serial={serial.group(1)}')
    if firmware:
        parts.append(f'firmware={firmware.group(1)}')
    if usb_type:
        parts.append(f'USB={usb_type.group(1)}')
    return True, ', '.join(parts), output


def image_stats(msg):
    """Validate a sensor_msgs/Image and return (info dict, error string|None)."""
    data = bytes(msg.data)
    info = {
        'frame_id': msg.header.frame_id,
        'encoding': msg.encoding,
        'width': int(msg.width),
        'height': int(msg.height),
        'step': int(msg.step),
        'bytes': len(data),
    }
    if msg.encoding in ('rgb8', 'bgr8'):
        if int(msg.step) < int(msg.width) * 3 or len(data) < int(msg.step) * int(msg.height):
            return info, '彩色图像数据长度/step 与分辨率不匹配'
        rows = np.frombuffer(data, dtype=np.uint8, count=msg.height * msg.step).reshape(msg.height, msg.step)
        rgb = rows[:, :msg.width * 3].reshape(msg.height, msg.width, 3)
        info['mean_rgb'] = [round(float(rgb[..., i].mean()), 2) for i in range(3)]
        info['std_rgb'] = [round(float(rgb[..., i].std()), 2) for i in range(3)]
        info['nonzero_pct'] = round(float((rgb > 0).mean() * 100.0), 2)
        if info['nonzero_pct'] < 50.0:
            return info, f'彩色图像几乎全黑（非零 {info["nonzero_pct"]}%）'
        return info, None

    if msg.encoding in ('16UC1', 'mono16'):
        if int(msg.step) < int(msg.width) * 2 or len(data) < int(msg.step) * int(msg.height):
            return info, '深度图像数据长度/step 与分辨率不匹配'
        rows = np.frombuffer(data, dtype=np.uint16, count=msg.height * msg.step // 2).reshape(
            msg.height, msg.step // 2)
        depth = rows[:, :msg.width]
        valid = depth[(depth > 0) & (depth < 10000)]
        info['valid_pct'] = round(float(valid.size) / float(depth.size) * 100.0, 2)
        info['valid_pixels'] = int(valid.size)
        info['min_mm'] = int(depth.min())
        info['max_mm'] = int(depth.max())
        if valid.size:
            info['median_mm'] = round(float(np.median(valid)), 1)
            info['p10_mm'] = round(float(np.percentile(valid, 10)), 1)
            info['p90_mm'] = round(float(np.percentile(valid, 90)), 1)
        else:
            info['median_mm'] = None
        if info['valid_pct'] < MIN_DEPTH_VALID_PCT:
            return info, (
                f'深度图像有效像素仅 {info["valid_pct"]}%（阈值 {MIN_DEPTH_VALID_PCT}%），'
                '请检查镜头遮挡/标定/取流状态')
        return info, None

    return info, f'未预期的图像编码 {msg.encoding}'


def main() -> int:
    parser = argparse.ArgumentParser(description='Verify the RealSense D435 on paper_ws')
    parser.add_argument('--domain-id', type=int, default=77,
                        help='Isolated ROS_DOMAIN_ID used for the verification launch (default: 77)')
    parser.add_argument('--timeout', type=float, default=45.0,
                        help='Seconds to wait for all frames (default: 45)')
    parser.add_argument('--no-launch', action='store_true',
                        help='Do not start d435.launch.py; verify an already-running /camera node '
                             '(use together with --domain-id of that node)')
    parser.add_argument('--log-file', default='',
                        help='Path for the realsense2_camera launch log (default: temporary file)')
    args = parser.parse_args()

    overall_ok = True
    checks = []

    def record(name, ok, detail=''):
        nonlocal overall_ok
        checks.append((name, bool(ok), detail))
        if not ok:
            overall_ok = False
        mark = 'PASS' if ok else 'FAIL'
        print(f'[{mark}] {name}' + (f': {detail}' if detail else ''))

    print('=== RealSense D435 端到端校验 ===')
    print(f'ROS_DISTRO={os.environ.get("ROS_DISTRO", "?")}, '
          f'ROS_DOMAIN_ID={args.domain_id}, workspace={Path(__file__).resolve().parents[3]}')
    pause()

    # ---- 1. SDK enumeration -------------------------------------------------
    print('-- 1) SDK 设备枚举 (rs-enumerate-devices) --')
    ok, summary, raw = enumerate_device()
    record('SDK 识别 RealSense D435', ok, summary if ok else raw)
    if not ok:
        print('\n结果: FAIL - 设备枚举失败，无法继续。')
        return 1
    pause()

    # ---- 2. make sure no other camera node is taking the device ------------
    if not args.no_launch:
        others = running_camera_nodes()
        if others:
            record('没有其他 realsense2_camera_node 占用相机', False,
                   f'发现进程 {others}；请先停止它们，或对已运行的节点使用 --no-launch')
            print('\n结果: FAIL - 相机可能被占用。')
            return 1

    # ---- 3. launch the driver ----------------------------------------------
    os.environ['ROS_DOMAIN_ID'] = str(args.domain_id)
    os.environ['ROS_LOCALHOST_ONLY'] = '1'
    child_env = os.environ.copy()
    child_env['PYTHONUNBUFFERED'] = '1'

    stamp = time.strftime('%Y%m%d-%H%M%S')
    if args.log_file:
        log_path = Path(args.log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fh = open(log_path, 'w')
    else:
        tmp = tempfile.NamedTemporaryFile(
            prefix='realsense_d435_verify_', suffix='.log', delete=False, mode='w')
        log_fh = tmp
        log_path = Path(tmp.name)

    launch_proc = None
    launch_ok = True
    try:
        if not args.no_launch:
            print('-- 2) 启动 realsense_d435_bringup d435.launch.py --')
            cmd = ['ros2', 'launch', 'realsense_d435_bringup', 'd435.launch.py']
            print(f'   {stamp}: {" ".join(cmd)} (log: {log_path})')
            launch_proc = subprocess.Popen(
                cmd, stdout=log_fh, stderr=subprocess.STDOUT,
                start_new_session=True, env=child_env)
        else:
            print('-- 2) 跳过启动（--no-launch），校验已运行的 /camera 话题 --')
        pause()

        # ---- 4. subscribe and validate -------------------------------------
        import rclpy
        from rclpy.node import Node
        from rclpy.qos import QoSProfile, ReliabilityPolicy, HistoryPolicy
        from sensor_msgs.msg import Image, PointCloud2

        class Verifier(Node):
            def __init__(self):
                super().__init__('d435_verify')
                qos = QoSProfile(
                    depth=20,
                    reliability=ReliabilityPolicy.BEST_EFFORT,
                    history=HistoryPolicy.KEEP_LAST)
                self.msgs = {}
                self.counts = {'color': 0, 'depth': 0}
                self.first_rx = None
                self.rate_start = None
                self.rate_base = None
                self.create_subscription(Image, COLOR_TOPIC, lambda m: self.on_image('color', m), qos)
                self.create_subscription(Image, DEPTH_TOPIC, lambda m: self.on_image('depth', m), qos)
                self.create_subscription(Image, ALIGNED_TOPIC, lambda m: self.on_image('aligned', m), qos)
                self.create_subscription(PointCloud2, POINTS_TOPIC, self.on_points, qos)

            def on_image(self, key, msg):
                if key in self.counts:
                    self.counts[key] += 1
                if self.first_rx is None:
                    self.first_rx = time.monotonic()
                # Keep the latest frame: validation runs after the 6 s rate
                # window, when auto exposure has settled.
                self.msgs[key] = msg

            def on_points(self, msg):
                self.msgs['points'] = msg

            def all_received(self):
                return all(k in self.msgs for k in ('color', 'depth', 'aligned', 'points'))

        rclpy.init()
        node = Verifier()
        deadline = time.monotonic() + args.timeout
        try:
            while time.monotonic() < deadline:
                if launch_proc is not None and launch_proc.poll() is not None:
                    launch_ok = False
                    break
                rclpy.spin_once(node, timeout_sec=0.2)
                if node.all_received():
                    if node.rate_start is None:
                        node.rate_start = time.monotonic()
                        node.rate_base = dict(node.counts)
                    if time.monotonic() - node.rate_start >= RATE_WINDOW_S:
                        break
                if time.monotonic() > deadline:
                    break
            elapsed = time.monotonic() - node.rate_start if node.rate_start else 0.0
            counts = dict(node.counts)
            base = node.rate_base or {'color': 0, 'depth': 0}
            msgs = node.msgs

            rate_ok = launch_ok and elapsed > 0.5
            color_hz = (counts['color'] - base['color']) / elapsed if elapsed > 0.5 else 0.0
            depth_hz = (counts['depth'] - base['depth']) / elapsed if elapsed > 0.5 else 0.0
        finally:
            try:
                node.destroy_node()
            except Exception:
                pass
            try:
                rclpy.shutdown()
            except Exception:
                pass

        print('-- 3) 话题与帧校验 --')
        if not launch_ok and launch_proc is not None:
            record('realsense2_camera 启动存活', False,
                   f'启动进程提前退出（exit={launch_proc.poll()}）')
        else:
            record('realsense2_camera 启动存活', True)

        expected = {
            'color': (COLOR_TOPIC, 'color'),
            'depth': (DEPTH_TOPIC, 'depth'),
            'aligned': (ALIGNED_TOPIC, 'aligned'),
            'points': (POINTS_TOPIC, 'points'),
        }
        for key, (topic, _) in expected.items():
            if key not in msgs:
                record(f'{topic} 收到数据', False, f'{args.timeout:.0f}s 内未收到')
            elif key == 'points':
                pc = msgs[key]
                data_len = len(bytes(pc.data))
                fields = {f.name for f in pc.fields}
                expected_len = int(pc.width) * int(pc.height) * int(pc.point_step)
                ok = (
                    int(pc.width) > 0 and int(pc.point_step) > 0 and
                    {'x', 'y', 'z', 'rgb'}.issubset(fields) and data_len == expected_len
                )
                detail = (f'frame={pc.header.frame_id}, points={pc.width}x{pc.height}, '
                          f'point_step={pc.point_step}, bytes={data_len}, fields={sorted(fields)}')
                record(f'{topic} 收到带 RGB 的有效点云', ok, detail)
            else:
                info, err = image_stats(msgs[key])
                label = {
                    'color': '彩色图像',
                    'depth': '深度图像',
                    'aligned': '对齐到彩色的深度图像',
                }[key]
                ok = err is None
                if key == 'color':
                    ok = ok and (info['width'], info['height']) == EXPECTED_COLOR and info['encoding'] == 'rgb8'
                elif key == 'depth':
                    ok = ok and (info['width'], info['height']) == EXPECTED_DEPTH and info['encoding'] == '16UC1'
                elif key == 'aligned':
                    ok = ok and (info['width'], info['height']) == EXPECTED_COLOR and info['encoding'] == '16UC1'
                detail = (f'{info["width"]}x{info["height"]} {info["encoding"]}, frame={info["frame_id"]}, '
                          + (f'RGB mean={info["mean_rgb"]}, std={info["std_rgb"]}'
                             if key == 'color' else
                             f'valid={info["valid_pct"]}%, median={info["median_mm"]}mm, '
                             f'p10={info["p10_mm"]}mm, p90={info["p90_mm"]}mm')
                          + (f' ({err})' if err else ''))
                record(f'{label}内容有效', ok, detail)

        record('彩色帧率 >= %.0f Hz' % MIN_RATE_HZ, rate_ok and color_hz >= MIN_RATE_HZ,
               f'{color_hz:.2f} Hz（{RATE_WINDOW_S:.0f}s 窗口）')
        record('深度帧率 >= %.0f Hz' % MIN_RATE_HZ, rate_ok and depth_hz >= MIN_RATE_HZ,
               f'{depth_hz:.2f} Hz（{RATE_WINDOW_S:.0f}s 窗口）')
        pause()

        # ---- 5. report launch warnings -------------------------------------
        if log_fh is not None:
            log_fh.flush()
        log_text = log_path.read_text(errors='replace') if log_path.exists() else ''
        warnings = [
            line.strip() for line in log_text.splitlines()
            if ('Hardware Notification' in line or 'ERROR' in line)
        ]
        if warnings:
            print('-- 4) 启动日志中的告警/错误（供参考） --')
            for line in warnings[-6:]:
                print('   ' + re.sub(r'\x1b\[[0-9;]*m', '', line)[:220])
            pause()
        if 'Device or resource busy' in log_text:
            if overall_ok:
                print('注: 启动日志里出现过一次 Device or resource busy（启动瞬间的瞬态错误）；'
                      '本次彩色/深度帧率与数据均正常。')
            else:
                print('提示: 日志中出现 Device or resource busy —— 通常表示有另一个进程占用 D435，'
                      '请关闭其他相机节点/预览后重试。')
            pause()
        if not overall_ok and (
                'Failed to start device' in log_text or
                'The device has been disconnected' in log_text):
            print('提示: 日志中出现启动失败/设备断开；请检查 USB 3 口、线缆与供电后重试 '
                  '（详见 README 的故障排查）。')
            pause()

    finally:
        if launch_proc is not None:
            try:
                os.killpg(launch_proc.pid, signal.SIGINT)
            except ProcessLookupError:
                pass
            try:
                launch_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(launch_proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    launch_proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(launch_proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        launch_proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        pass
        try:
            log_fh.close()
        except Exception:
            pass

    print('=== 结果 ===')
    for name, ok, detail in checks:
        print(f'  [{"PASS" if ok else "FAIL"}] {name}' + (f': {detail}' if detail else ''))
    if launch_proc is not None:
        print(f'启动日志: {log_path}')
    if overall_ok:
        print('PASS: D435 驱动与 ROS 2 话题验证通过。')
        return 0
    print('FAIL: 存在未通过的校验项，请查看上面的输出和启动日志。')
    return 1


if __name__ == '__main__':
    sys.exit(main())
