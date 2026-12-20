#!/usr/bin/env bash
# SO-ARM101 本地控制台启动脚本
#   ./start.sh            真实硬件 · 只读模式（默认）；在页面右上角点「解锁运动」即可校准/遥操作
#   ./start.sh --mock     模拟模式（无硬件安全演示）
# 进阶（一般不需要）：--port 8231 --host 0.0.0.0 --allow-motion（启动即解锁）
#
# 新增「机械臂 Harness」标签页依赖：
#   - RealSense D435 RGB/深度：需要 ROS 2 的 realsense 驱动（本脚本会自动在后台启动，已运行则复用；
#     设 SOARM_NO_D435=1 可跳过）。
#   - 腕部相机：直接 V4L2（/dev/soarm101-camera 或 /dev/video0），不需要 ROS。
#   - URDF/IK/真机控制：通过本服务直接复用 STS32XX 串口驱动，不需要启动 Gazebo / real_bring_up。
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"
# 若本机已安装并运行用户级 systemd 服务（推荐，崩溃自动重启、不随终端退出），
# 手动执行 ./start.sh 时改为重启该服务；带参数（如 --mock）时请先停服务。
if [ -z "${INVOCATION_ID:-}" ] && command -v systemctl >/dev/null 2>&1 && systemctl --user is-active --quiet robonine-local-ui.service 2>/dev/null; then
  if [ "$#" -eq 0 ]; then
    echo "检测到用户级服务 robonine-local-ui 正在运行，正在重启该服务…"
    systemctl --user restart robonine-local-ui.service
    exit 0
  fi
  echo "检测到用户级服务 robonine-local-ui 正在运行；带参数启动请先执行: systemctl --user stop robonine-local-ui" >&2
  exit 1
fi
# 结束本应用之前的实例，避免旧版本占着端口/浏览器连到旧页面
if pkill -f 'server/index[.]mjs' 2>/dev/null; then
  echo "已停止旧的本地控制台实例"
  sleep 0.4
fi
pkill -f 'harness_camera[.]py' 2>/dev/null || true

# 让 Node 及其子进程（Harness 相机助手）继承 ROS 2 环境
if [ -f /opt/ros/humble/setup.bash ]; then
  set +u
  # shellcheck disable=SC1091
  source /opt/ros/humble/setup.bash
  WS_SETUP="${SOARM_WS:-/home/nepenthe/zmf/Paper/paper_ws}/install/setup.bash"
  if [ -f "$WS_SETUP" ]; then
    # shellcheck disable=SC1090
    source "$WS_SETUP"
  fi
  set -u
fi

# 确保 RealSense D435 ROS 驱动在运行（Harness 的 D435 RGB/深度画面依赖它）
if [ "${SOARM_NO_D435:-0}" != "1" ] && command -v ros2 >/dev/null 2>&1; then
  if ! pgrep -f 'realsense2_camera_node' >/dev/null 2>&1; then
    mkdir -p "$APP_DIR/logs"
    echo "启动 RealSense D435 驱动（后台，日志 logs/realsense_driver.log）…"
    nohup setsid ros2 launch realsense_d435_bringup d435.launch.py \
      > "$APP_DIR/logs/realsense_driver.log" 2>&1 < /dev/null &
    sleep 1
  fi
fi

exec node "$APP_DIR/server/index.mjs" "$@"
