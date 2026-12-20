#!/usr/bin/env bash
# RealSense D435 抓帧 + 识别（自动 source ROS/workspace 环境，调用 camera_detect.py --ros-topic）。
# 用法: bash scripts/camera_detect_realsense.sh [camera_detect.py 的其他参数]
# 需先启动驱动: bash scripts/start_realsense.sh
set -eo pipefail
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source /opt/ros/humble/setup.bash
source /home/nepenthe/zmf/Paper/paper_ws/install/setup.bash
TOPIC="${ROS_TOPIC:-/camera/color/image_raw}"
exec python3 "$BASE/scripts/camera_detect.py" --ros-topic "$TOPIC" "$@"
