#!/usr/bin/env bash
# Task-6 GUI verification: real camera mock feed + follower PTY emulator +
# simulation without wrist camera + real_bring_up RViz config.
# Usage: run_cam_gui.sh [tag] [extra launch args...]
set +u
TAG="${1:-camgui}"
shift || true
EXTRA_ARGS=("$@")
SCRATCH="/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch"
GUI="$SCRATCH/real-gui"
EMU="$SCRATCH/real-src/test/sts3215_emulator.py"
MOCK="$GUI/mock_camera.png"
cd "$GUI" || exit 1
export HOME="$SCRATCH/home"
export DISPLAY=:91
export ROS_DOMAIN_ID=77
export GAZEBO_MASTER_URI=http://127.0.0.1:11377
source /opt/ros/humble/setup.bash
source /home/nepenthe/zmf/Paper/paper_ws/install/setup.bash
source "$SCRATCH/real-ws/install/setup.bash"

rm -f "logs/${TAG}_"*

# Fresh private display (fail loudly instead of silently reusing another
# agent's Xvfb on the same display number).
if xdpyinfo -display :91 > /dev/null 2>&1; then
  echo "ERROR: display :91 is already in use by another server"; exit 1
fi
"$SCRATCH/xvfb/root/usr/bin/Xvfb" :91 -screen 0 1920x1080x24 +extension GLX +render -noreset \
  > "logs/${TAG}_xvfb.log" 2>&1 &
XPID=$!
sleep 1.5
xdpyinfo -display :91 > /dev/null 2>&1 || { echo "Xvfb failed"; cat "logs/${TAG}_xvfb.log"; exit 1; }
echo "display :91: $(xdpyinfo -display :91 | grep dimensions)"

python3 "$EMU" --mode ch343 --counts 2048,2048,2048,2048,2048,2048 \
  --ready-file "logs/${TAG}_emu.ready" \
  > "logs/${TAG}_emu.log" 2>&1 &
EPID=$!
for i in $(seq 1 50); do [ -s "logs/${TAG}_emu.ready" ] && break; sleep 0.2; done
PTY=$(sed -n 's/^PTY_SLAVE=//p' "logs/${TAG}_emu.ready" 2>/dev/null)
echo "emulator PTY=$PTY"
[ -n "$PTY" ] || { echo "emulator failed"; kill -9 "$XPID"; exit 1; }

# shellcheck disable=SC2086
ros2 launch real_bring_up bring_up.launch.py follower_port:="$PTY" "${EXTRA_ARGS[@]}" \
  > "logs/${TAG}_launch.log" 2>&1 &
LPID=$!

for i in $(seq 1 100); do
  if ros2 topic list 2>/dev/null | grep -q '/real_follower/target_counts' \
     && ros2 topic list 2>/dev/null | grep -q '/real_camera/image_raw'; then
    echo "topics ready after ~$((i / 2))s"; break
  fi
  sleep 0.5
done
sleep 9

echo "=== processes ==="
grep -E 'process started|process has died' "logs/${TAG}_launch.log"
echo "=== rviz windows ==="
xwininfo -root -tree 2>/dev/null | grep -i 'RViz' | sed 's/^ *//' | cut -c1-140
echo "rviz window count: $(xwininfo -root -tree 2>/dev/null | grep -ci 'RViz"')"
echo "=== topic list ==="
timeout 8 ros2 topic list 2>&1 | sort
echo "=== /wrist_camera topics (expect 0) ==="
timeout 8 ros2 topic list 2>&1 | grep -c 'wrist_camera' || true

# temp patched URDF used by spawn_robot / RSP
TMP_URDF=$(grep -oE "read URDF '[^']+'" "logs/${TAG}_launch.log" | head -1 | sed "s/read URDF '//;s/'$//")
echo "=== temp URDF: $TMP_URDF ==="
if [ -n "$TMP_URDF" ] && [ -f "$TMP_URDF" ]; then
  echo "sensor blocks: $(grep -c '<sensor' "$TMP_URDF" || true) | camera sensor: $(grep -c 'wrist_camera.*type=\"camera\"\|type=\"camera\"' "$TMP_URDF" || true) | gazebo_ros_camera: $(grep -c 'gazebo_ros_camera' "$TMP_URDF" || true)"
  echo "wrist_camera_link link: $(grep -c '<link name=\"wrist_camera_link\"' "$TMP_URDF" || true) | mount link: $(grep -c '<link name=\"wrist_camera_mount_link\"' "$TMP_URDF" || true) | preserveFixedJoint wrist_camera_joint: $(grep -c 'reference=\"wrist_camera_joint\"' "$TMP_URDF" || true) | material wrist_camera_link: $(grep -c 'reference=\"wrist_camera_link\"' "$TMP_URDF" || true)"
else
  echo "TEMP URDF NOT FOUND"
fi

# screenshot while camera feed is live
RVIZ_ID=$(xwininfo -root -tree 2>/dev/null | awk '/RViz"/ {print $1; exit}')
xwd -root -silent -out "shots/${TAG}_initial.xwd"
python3 xwd2png.py "shots/${TAG}_initial.xwd" "shots/${TAG}_initial.png"
if [ -n "$RVIZ_ID" ]; then
  xwd -id "$RVIZ_ID" -silent -out "shots/${TAG}_initial_rvizwin.xwd" 2>/dev/null \
    && python3 xwd2png.py "shots/${TAG}_initial_rvizwin.xwd" "shots/${TAG}_initial_rvizwin.png"
fi

echo "=== camera probe ==="
timeout 12 python3 cam_probe.py "logs/${TAG}_probe.json" 1.5 2>&1 | tail -1 | cut -c1-800
echo "=== camera hz ==="
timeout 6 ros2 topic hz /real_camera/image_raw 2>&1 | head -3

echo "=== follower move ==="
ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState \
  '{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: [0.35, 0.25, -0.45, 0.30, 0.20, 0.50]}' > /dev/null 2>&1
sleep 5
echo "target_counts:"; timeout 6 ros2 topic echo --once /real_follower/target_counts 2>&1 | tr '\n' ' ' | sed 's/.*data:/data:/'; echo
echo "readback:"; timeout 6 ros2 topic echo --once /real_follower/joint_states 2>&1 | grep -A7 '^position:' | tr '\n' ' '; echo
echo "sim joint_states:"; timeout 6 ros2 topic echo --once /joint_states 2>&1 | grep -A7 '^position:' | tr '\n' ' '; echo

# moved screenshot (arm moved + camera still live)
RVIZ_ID=$(xwininfo -root -tree 2>/dev/null | awk '/RViz"/ {print $1; exit}')
xwd -root -silent -out "shots/${TAG}_moved.xwd"
python3 xwd2png.py "shots/${TAG}_moved.xwd" "shots/${TAG}_moved.png"
if [ -n "$RVIZ_ID" ]; then
  xwd -id "$RVIZ_ID" -silent -out "shots/${TAG}_moved_rvizwin.xwd" 2>/dev/null \
    && python3 xwd2png.py "shots/${TAG}_moved_rvizwin.xwd" "shots/${TAG}_moved_rvizwin.png"
fi

echo "=== launch errors/warnings (filtered) ==="
grep -nE 'ERROR|Error|error|died|Failed|failed|WARN|Warn|FATAL' "logs/${TAG}_launch.log" \
  | grep -v 'kdl_parser\|end-of-life\|Deleting a connection\|gazebo_ros_init' | head -20
echo "=== camera/wrist camera log lines ==="
grep -nE 'real_camera|wrist_camera|camera' "logs/${TAG}_launch.log" | grep -v 'kdl_parser' | cut -c1-200 | head -20
echo "=== still alive before cleanup ==="
echo "rviz2 processes: $(pgrep -x rviz2 | wc -l) | gzserver: $(pgrep -x gzserver | wc -l) | real_camera: $(pgrep -x real_camera | wc -l) | follower_bridge: $(pgrep -x follower_bridge | wc -l)"
echo "rviz died lines: $(grep -c 'process has died' "logs/${TAG}_launch.log" || true)"

kill -INT "$LPID" 2>/dev/null
sleep 2
kill -9 "$LPID" 2>/dev/null
pkill -9 -x gzserver 2>/dev/null
pkill -9 -x rviz2 2>/dev/null
pkill -9 -x robot_state_publisher 2>/dev/null
pkill -9 -x spawn_robot 2>/dev/null
pkill -9 -x follower_bridge 2>/dev/null
pkill -9 -x real_camera 2>/dev/null
sleep 0.3
kill -9 "$EPID" 2>/dev/null
kill -9 "$XPID" 2>/dev/null
echo "${TAG} done"
