#!/usr/bin/env bash
# 启动 RealSense D435 的 ROS 2 驱动（若已在运行则跳过）。后台运行，日志写入 logs/realsense_driver.log。
set -eo pipefail
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if pgrep -f 'realsense2_camera_node' >/dev/null 2>&1; then
  echo "[信息] RealSense 驱动已在运行（realsense2_camera_node 存在），跳过启动"
  exit 0
fi
source /opt/ros/humble/setup.bash
source /home/nepenthe/zmf/Paper/paper_ws/install/setup.bash
mkdir -p "$BASE/logs"
nohup setsid ros2 launch realsense_d435_bringup d435.launch.py \
  > "$BASE/logs/realsense_driver.log" 2>&1 < /dev/null &
echo "[信息] 已后台启动 RealSense D435 驱动（日志: $BASE/logs/realsense_driver.log）"
sleep 8
if pgrep -f 'realsense2_camera_node' >/dev/null 2>&1; then
  echo "[信息] 驱动进程已启动；等待话题就绪后可用: bash scripts/camera_detect_realsense.sh"
else
  echo "[错误] 驱动未启动，查看日志: tail -30 $BASE/logs/realsense_driver.log" >&2
  exit 1
fi
