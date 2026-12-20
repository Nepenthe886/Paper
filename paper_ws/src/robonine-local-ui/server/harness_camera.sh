#!/usr/bin/env bash
# Harness 相机助手包装：自动 source ROS 2 + paper_ws 环境后运行 harness_camera.py。
# 由 server/index.mjs 调用；也可手动测试：
#   bash server/harness_camera.sh --kind d435_rgb --once > /tmp/rgb.jpg
set -eo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f /opt/ros/humble/setup.bash ]; then
  source /opt/ros/humble/setup.bash
fi
WS_SETUP="${SOARM_WS:-/home/nepenthe/zmf/Paper/paper_ws}/install/setup.bash"
if [ -f "$WS_SETUP" ]; then
  source "$WS_SETUP"
fi
exec python3 "$HERE/harness_camera.py" "$@"
