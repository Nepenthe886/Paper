#!/usr/bin/env python3
"""SO-ARM101 本地控制台相机助手：枚举设备/抓拍/标定/未畸变。"""
import argparse, glob, json, os, struct, sys, time

import cv2
import numpy as np

def list_cameras():
    out = []
    for path in sorted(glob.glob('/dev/video*')):
        entry = {'path': path, 'by_id': None, 'name': None}
        for link in glob.glob('/dev/v4l/by-id/*-video-index0'):
            try:
                target = os.path.realpath(link)
                if os.path.realpath(path) == target:
                    entry['by_id'] = link
            except OSError:
                pass
        cap = cv2.VideoCapture(path, cv2.CAP_V4L2)
        if cap.isOpened():
            entry['name'] = cap.getBackendName()
            entry['width'] = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            entry['height'] = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            entry['fps'] = cap.get(cv2.CAP_PROP_FPS)
        cap.release()
        out.append(entry)
    return out

def resolve_device(explicit=None):
    candidates = []
    if explicit:
        candidates.append(explicit)
    if os.environ.get('SOARM_CAMERA'):
        candidates.append(os.environ['SOARM_CAMERA'])
    candidates.append('/dev/soarm101-camera')
    for link in sorted(glob.glob('/dev/v4l/by-id/*-video-index0')):
        candidates.append(link)
    candidates.append('/dev/video0')
    for cand in candidates:
        try:
            if not os.path.exists(cand):
                continue
            cap = cv2.VideoCapture(cand, cv2.CAP_V4L2)
            ok = cap.isOpened()
            cap.release()
            if ok:
                return cand
        except Exception:
            continue
    return None

def open_capture(device, width=640, height=480):
    cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
    if not cap.isOpened():
        cap.release()
        cap = cv2.VideoCapture(device)
    if not cap.isOpened():
        raise RuntimeError(f'无法打开相机: {device}')
    try:
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
    except Exception:
        pass
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap

def grab_frame(cap, attempts=30):
    for _ in range(attempts):
        ok, frame = cap.read()
        if ok and frame is not None:
            return frame
        time.sleep(0.05)
    raise RuntimeError('读帧超时')

def cmd_info(args):
    device = resolve_device(args.device)
    result = {'device': device, 'cameras': list_cameras()}
    if device:
        cap = open_capture(device)
        result['width'] = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        result['height'] = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        result['fps'] = cap.get(cv2.CAP_PROP_FPS)
        cap.release()
    print(json.dumps(result, ensure_ascii=False))

def cmd_stream(args):
    """stdout: 4 字节小端长度 + JPEG 数据，循环输出。"""
    device = resolve_device(args.device)
    if not device:
        raise RuntimeError('没有可用相机')
    cap = open_capture(device, args.width, args.height)
    calib = load_calibration(args.calibration) if args.undistort else None
    while True:
        frame = grab_frame(cap)
        if calib is not None:
            frame = cv2.undistort(frame, calib['camera_matrix'], calib['dist_coeffs'])
        ok, buf = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        if not ok:
            continue
        data = buf.tobytes()
        sys.stdout.buffer.write(struct.pack('<I', len(data)))
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()

def cmd_snapshot(args):
    device = resolve_device(args.device)
    if not device:
        raise RuntimeError('没有可用相机')
    cap = open_capture(device)
    frame = grab_frame(cap)
    cap.release()
    os.makedirs(args.outdir, exist_ok=True)
    files = sorted(glob.glob(os.path.join(args.outdir, 'frame-*.jpg')))
    name = f'frame-{len(files)+1:03d}.jpg'
    path = os.path.join(args.outdir, name)
    cv2.imwrite(path, frame)
    print(json.dumps({'ok': True, 'file': path, 'name': name, 'count': len(files) + 1,
                      'width': int(frame.shape[1]), 'height': int(frame.shape[0])}, ensure_ascii=False))

def load_calibration(path):
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        return {'camera_matrix': np.array(data['camera_matrix'], dtype=np.float64),
                'dist_coeffs': np.array(data['dist_coeffs'], dtype=np.float64)}
    except Exception:
        return None

def _dict_list(preferred=None):
    import cv2.aruco as aruco
    names = [n for n in dir(aruco) if n.startswith('DICT_')]
    # 去重（新旧命名大小写重复）
    seen, out = set(), []
    for n in names:
        key = n.lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            dic = aruco.getPredefinedDictionary(getattr(aruco, n))
            out.append((n, dic))
        except Exception:
            continue
    preferred = (preferred or '').upper()
    out.sort(key=lambda t: (0 if t[0].upper() == preferred else 1, t[0]))
    return out

def _detect_markers(gray, dic):
    import cv2.aruco as aruco
    params = aruco.DetectorParameters_create()
    params.adaptiveThreshWinSizeMin = 3
    params.adaptiveThreshWinSizeMax = 61
    params.adaptiveThreshWinSizeStep = 2
    params.minMarkerPerimeterRate = 0.01
    params.maxMarkerPerimeterRate = 0.6
    corners, ids, _ = aruco.detectMarkers(gray, dic, parameters=params)
    return corners, ids

def cmd_calibrate(args):
    import cv2.aruco as aruco
    files = sorted(glob.glob(os.path.join(args.dir, 'frame-*.jpg')))
    if len(files) < args.min_frames:
        raise RuntimeError(f'标定帧不足：{len(files)} 张（至少 {args.min_frames} 张）')
    if args.board == 'charuco':
        board_size = (args.cols, args.rows)
        images = []
        for path in files:
            img = cv2.imread(path)
            if img is not None:
                images.append((path, cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)))
        best = None
        for name, dic in _dict_list(args.dict):
            total = 0
            for _, gray in images:
                corners, ids = _detect_markers(gray, dic)
                total += 0 if ids is None else len(ids)
            if total and (best is None or total > best[0]):
                best = (total, name, dic)
            if total >= args.min_frames * 4:
                break
        if best is None:
            raise RuntimeError('所有帧都检测不到 ArUco 标记：请确认棋盘格参数（8×5、35mm）与字典，并正对相机、光线充足')
        marker_total, dict_name, dic = best
        board = aruco.CharucoBoard_create(args.cols, args.rows, args.square, args.marker, dic)
        all_corners, all_ids, used, size = [], [], [], None
        for path, gray in images:
            corners, ids = _detect_markers(gray, dic)
            if ids is None or len(ids) < 4:
                continue
            ret, ch_corners, ch_ids = aruco.interpolateCornersCharuco(corners, ids, gray, board)
            if ch_corners is None or ret is None or ret < 6:
                continue
            all_corners.append(ch_corners)
            all_ids.append(ch_ids)
            used.append(os.path.basename(path))
            size = (gray.shape[1], gray.shape[0])
        if len(used) < args.min_frames:
            raise RuntimeError(f'成功检测 ChArUco 内角点的帧不足：{len(used)} 张（至少 {args.min_frames} 张）')
        rms, matrix, dist, _, _ = aruco.calibrateCameraCharuco(all_corners, all_ids, board, size, None, None)
        result = {
            'ok': True, 'board': 'charuco', 'dictionary': dict_name, 'rms': float(rms),
            'camera_matrix': matrix.tolist(), 'dist_coeffs': dist.ravel().tolist(),
            'image_size': list(size), 'pattern': [args.cols, args.rows],
            'square_size': args.square, 'marker_size': args.marker,
            'used_frames': used, 'total_frames': len(files),
            'createdAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        }
    else:
        pattern = (args.cols, args.rows)
        objp = np.zeros((args.cols * args.rows, 3), np.float32)
        objp[:, :2] = np.mgrid[0:args.cols, 0:args.rows].T.reshape(-1, 2) * args.square
        obj_points, img_points, used, size = [], [], [], None
        criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 40, 0.001)
        for path in files:
            img = cv2.imread(path)
            if img is None:
                continue
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            found, corners = cv2.findChessboardCorners(gray, pattern, None)
            if not found:
                continue
            corners = cv2.cornerSubPix(gray, corners, (11, 11), (-1, -1), criteria)
            obj_points.append(objp)
            img_points.append(corners)
            used.append(os.path.basename(path))
            size = (gray.shape[1], gray.shape[0])
        if len(used) < args.min_frames:
            raise RuntimeError(f'成功检测棋盘的帧不足：{len(used)} 张（至少 {args.min_frames} 张）')
        rms, matrix, dist, _, _ = cv2.calibrateCamera(obj_points, img_points, size, None, None)
        result = {
            'ok': True, 'board': 'chessboard', 'rms': float(rms), 'camera_matrix': matrix.tolist(),
            'dist_coeffs': dist.ravel().tolist(), 'image_size': list(size), 'pattern': [args.cols, args.rows],
            'square_size': args.square, 'used_frames': used, 'total_frames': len(files),
            'createdAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, 'w', encoding='utf-8') as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False))

def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('info'); p.add_argument('--device'); p.set_defaults(func=cmd_info)
    p = sub.add_parser('stream'); p.add_argument('--device'); p.add_argument('--width', type=int, default=640)
    p.add_argument('--height', type=int, default=480); p.add_argument('--undistort', action='store_true')
    p.add_argument('--calibration'); p.set_defaults(func=cmd_stream)
    p = sub.add_parser('snapshot'); p.add_argument('--device'); p.add_argument('--outdir', required=True)
    p.set_defaults(func=cmd_snapshot)
    p = sub.add_parser('calibrate'); p.add_argument('--dir', required=True); p.add_argument('--out', required=True)
    p.add_argument('--board', choices=['charuco', 'chessboard'], default='charuco')
    p.add_argument('--cols', type=int, default=8); p.add_argument('--rows', type=int, default=5)
    p.add_argument('--square', type=float, default=35); p.add_argument('--marker', type=float, default=26)
    p.add_argument('--dict', default='DICT_4X4_50'); p.add_argument('--min-frames', type=int, default=6)
    p.set_defaults(func=cmd_calibrate)
    args = parser.parse_args()
    try:
        args.func(args)
    except Exception as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False))
        sys.exit(1)

if __name__ == '__main__':
    main()
