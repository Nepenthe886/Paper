# Source this file to use the RealSense D435 driver in paper_ws:
#
#   source /home/nepenthe/zmf/Paper/paper_ws/src/RealSense_D435/env.bash
#
# It loads ROS 2 Humble and the paper_ws install overlay (which contains
# librealsense2, realsense2_camera, realsense_d435_bringup, ...).
# Source it from bash.

# ROS setup scripts are not nounset-safe; temporarily disable `set -u`.
_rs_d435_had_u=0
case $- in *u*) _rs_d435_had_u=1; set +u;; esac

if [ -f /opt/ros/humble/setup.bash ]; then
  # shellcheck disable=SC1091
  source /opt/ros/humble/setup.bash
fi

_rs_d435_ws="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/../.." && pwd)"
if [ -f "${_rs_d435_ws}/install/setup.bash" ]; then
  # shellcheck disable=SC1091
  source "${_rs_d435_ws}/install/setup.bash"
else
  echo "[RealSense_D435] WARNING: ${_rs_d435_ws}/install/setup.bash not found; run scripts/build.sh first." >&2
fi

unset _rs_d435_ws
if [ "${_rs_d435_had_u}" = "1" ]; then set -u; fi
unset _rs_d435_had_u
