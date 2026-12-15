#!/usr/bin/env bash
# SO-101 real-follower E2E verification launcher.
#
# Sources ROS 2 Humble + the simulation workspace (`bring_up`) + the
# `real_bring_up` build (normal install space, or a development overlay such as
# .scratch/real-ws/install) and runs verify_e2e.py.
#
#   ./run_all.sh                          # build, fixture, bridge-only, gazebo
#   ./run_all.sh --with-gui               # ... plus RViz2 screenshot (Xvfb)
#   ./run_all.sh --scenario bridge-only   # one scenario
#   ./run_all.sh --scenario gazebo
#
# Environment knobs (all optional):
#   PAPER_WS          workspace containing src/simulation and src/real (auto)
#   REAL_OVERLAY      overlay install prefix for real_bring_up (auto-detected
#                     at ../Paper-dsh工作区/.scratch/real-ws/install)
#   VERIFY_LOG_DIR    log/screenshot/report directory
#   ROS_DOMAIN_ID     default 76 (isolated from other ROS sessions)
#   GAZEBO_MASTER_URI default http://127.0.0.1:11376 (isolated Gazebo)
#   DISPLAY           X display for --with-gui (otherwise Xvfb is started)
#
# For hardware smoke tests see README.md (this script never touches the real
# serial port unless you pass the real follower_port explicitly; default
# scenarios use a PTY emulator).
# NOTE: no `set -u` here: ROS 2's setup.bash references unset variables.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -d "$SCRIPT_DIR/../../simulation" ]; then
  PAPER_WS="$(cd "$SCRIPT_DIR/../../.." && pwd)"
else
  PAPER_WS="${PAPER_WS:-/home/nepenthe/zmf/Paper/paper_ws}"
fi
export PAPER_WS

# ROS/Gazebo need a writable HOME (for ~/.ros, ~/.gazebo, logs).
if [ -z "${HOME:-}" ] || [ ! -w "$HOME" ]; then
  if [ -w "$PAPER_WS/../Paper-dsh工作区/.scratch/home" ]; then
    export HOME="$PAPER_WS/../Paper-dsh工作区/.scratch/home"
  else
    export HOME="${TMPDIR:-/tmp}/so101-verify-home-$(id -u)"
    mkdir -p "$HOME"
  fi
fi
# Keep this harness' ROS graph and Gazebo master separate from any other
# session.  Override explicitly if you want to attach to an existing graph.
export ROS_DOMAIN_ID="${ROS_DOMAIN_ID:-76}"
export GAZEBO_MASTER_URI="${GAZEBO_MASTER_URI:-http://127.0.0.1:11376}"
if [ -z "${VERIFY_LOG_DIR:-}" ] && [ -d "$PAPER_WS/../Paper-dsh工作区/.scratch" ]; then
  export VERIFY_LOG_DIR="$PAPER_WS/../Paper-dsh工作区/.scratch/real-verify/logs"
fi

if [ -f /opt/ros/humble/setup.bash ]; then
  # shellcheck disable=SC1091
  source /opt/ros/humble/setup.bash
else
  echo "ERROR: /opt/ros/humble/setup.bash not found (ROS 2 Humble required)" >&2
  exit 1
fi
if [ -f "$PAPER_WS/install/setup.bash" ]; then
  # shellcheck disable=SC1091
  source "$PAPER_WS/install/setup.bash"
fi

# Development overlay for real_bring_up (optional; chains the prefixes above).
OVERLAY="${REAL_OVERLAY:-$PAPER_WS/../Paper-dsh工作区/.scratch/real-ws/install}"
if [ -f "$OVERLAY/setup.bash" ]; then
  # shellcheck disable=SC1091
  source "$OVERLAY/setup.bash"
fi

exec python3 "$SCRIPT_DIR/verify_e2e.py" "$@"
