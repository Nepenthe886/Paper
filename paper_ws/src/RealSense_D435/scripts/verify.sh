#!/usr/bin/env bash
# End-to-end verification of the D435 driver (SDK enumeration + real ROS 2 frames).
#
#   bash scripts/verify.sh
#   bash scripts/verify.sh --domain-id 78 --timeout 60
#
# Needs access to the camera (run in your normal desktop terminal, not in a
# restricted sandbox).  The script starts its own camera node in an isolated
# ROS domain and stops it again afterwards.  Do not run it while another
# realsense2_camera_node is using the camera.

set -eo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${HERE}/../env.bash"
exec python3 "${HERE}/verify_d435.py" "$@"
