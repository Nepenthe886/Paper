#!/usr/bin/env bash
# Build / rebuild the RealSense D435 stack into paper_ws/install.
#
#   bash scripts/build.sh            # incremental build
#   bash scripts/build.sh --clean    # remove only the RealSense build/install dirs first
#
# Sources are self-contained under RealSense_D435:
#   librealsense/   Intel RealSense SDK v2.59.2 (offline build, V4L2 backend)
#   realsense-ros/  ROS 2 wrapper v4.59.2 (realsense2_camera, msgs, description)
#   third_party/    diagnostic_updater 4.0.7 + xacro 2.1.1 (missing on this host,
#                   vendored from source because this session has no root/apt)
#   realsense_d435_bringup/  convenience launch package
#
# The SDK is built with:
#   BUILD_EXAMPLES=OFF, BUILD_GRAPHICAL_EXAMPLES=OFF, BUILD_GLSL_EXTENSIONS=OFF,
#   BUILD_ROSBAG2=OFF, CHECK_FOR_UPDATES=OFF, ENABLE_AI_ASSISTANT=OFF, ENABLE_STATS=OFF
# (already patched as defaults in librealsense/CMake/lrs_options.cmake) so no
# OpenGL/GLFW or network downloads are required.  nlohmann/json 3.12.0 is
# bundled under librealsense/third-party/nlohmann_json and preferred offline.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${HERE}/.." && pwd)"        # .../paper_ws/src/RealSense_D435
WORKSPACE="$(cd "${ROOT}/../.." && pwd)"  # .../paper_ws

PACKAGES=(
  librealsense2
  diagnostic_updater
  xacro
  realsense2_camera_msgs
  realsense2_description
  realsense2_camera
  realsense_d435_bringup
)

if [[ "${1:-}" == "--clean" ]]; then
  echo "[RealSense_D435] removing RealSense build/install dirs in ${WORKSPACE}"
  for pkg in "${PACKAGES[@]}"; do
    rm -rf "${WORKSPACE}/build/${pkg}" "${WORKSPACE}/install/${pkg}"
  done
elif [[ $# -gt 0 ]]; then
  echo "usage: bash scripts/build.sh [--clean]" >&2
  exit 2
fi

if [[ ! -f /opt/ros/humble/setup.bash ]]; then
  echo "ROS 2 Humble not found at /opt/ros/humble/setup.bash" >&2
  exit 1
fi
set +u
# shellcheck disable=SC1091
source /opt/ros/humble/setup.bash
set -u

cd "${WORKSPACE}"
export MAKEFLAGS="${MAKEFLAGS:--j8}"

echo "[RealSense_D435] building packages: ${PACKAGES[*]}"
colcon build \
  --packages-up-to realsense_d435_bringup realsense2_description \
  --cmake-args -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=OFF \
  --event-handlers console_direct+

echo
echo "[RealSense_D435] build finished. Load the environment with:"
echo "  source ${ROOT}/env.bash"
