#!/usr/bin/env bash
# Full-stack verification of `ros2 launch real_bring_up bring_up.launch.py`
# with a PTY STS3215 follower emulator and RViz under Xvfb.
# Starts: Xvfb :97 (1920x1080), follower emulator (ch343 mode), the launch file
# (sim + follower_bridge + RViz), drives /joint_commands, captures screenshots
# and topic/emulator state, then cleans up everything it started.
#
# Usage: run_follower_launch_test.sh [tag] [extra launch args...]
set +u
TAG="${1:-final}"
shift || true
EXTRA_ARGS=("$@")

SCRATCH="/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch"
GUI="$SCRATCH/real-gui"
EMU="$SCRATCH/real-src/test/sts3215_emulator.py"
cd "$GUI" || exit 1
export HOME="$SCRATCH/home"
export DISPLAY=:97
export ROS_DOMAIN_ID=75
export GAZEBO_MASTER_URI=http://127.0.0.1:11375
source /opt/ros/humble/setup.bash
source /home/nepenthe/zmf/Paper/paper_ws/install/setup.bash
source "$SCRATCH/real-ws/install/setup.bash"

rm -f "logs/${TAG}_emu.ready" "logs/${TAG}_emu.jsonl" "logs/${TAG}_emu.state.json"

"$SCRATCH/xvfb/root/usr/bin/Xvfb" :97 -screen 0 1920x1080x24 +extension GLX +render -noreset > "logs/${TAG}_xvfb.log" 2>&1 &
XPID=$!
sleep 1.5
xdpyinfo -display :97 > /dev/null 2>&1 || { echo "Xvfb failed"; cat "logs/${TAG}_xvfb.log"; exit 1; }

# --- follower emulator on a PTY (ch343 quirk like the real USB adapter) ------
python3 "$EMU" --mode ch343 --counts 2048,2048,2048,2048,2048,2048 \
  --ready-file "logs/${TAG}_emu.ready" --log "logs/${TAG}_emu.jsonl" \
  --state-file "logs/${TAG}_emu.state.json" > "logs/${TAG}_emu_stdout.log" 2>&1 &
EPID=$!
for i in $(seq 1 50); do
  [ -s "logs/${TAG}_emu.ready" ] && break
  sleep 0.2
done
PTY=$(sed -n 's/^PTY_SLAVE=//p' "logs/${TAG}_emu.ready" 2>/dev/null)
echo "emulator PTY=$PTY"
if [ -z "$PTY" ]; then
  echo "emulator failed to start:"; cat "logs/${TAG}_emu_stdout.log"; kill -9 "$XPID" 2>/dev/null; exit 1
fi

# --- launch under test -------------------------------------------------------
ros2 launch real_bring_up bring_up.launch.py follower_port:="$PTY" "${EXTRA_ARGS[@]}" \
  > "logs/${TAG}_launch.log" 2>&1 &
LPID=$!

for i in $(seq 1 100); do
  if ros2 topic list 2>/dev/null | grep -q '/wrist_camera/image_raw'; then
    echo "sim topics ready after ~$((i / 2))s"
    break
  fi
  sleep 0.5
done
sleep 10

RVIZ_ID=$(xwininfo -root -tree 2>/dev/null | awk '/RViz"/ {print $1; exit}')
echo "rviz window id: $RVIZ_ID"
xwd -root -silent -out "shots/${TAG}_initial.xwd"
python3 xwd2png.py "shots/${TAG}_initial.xwd" "shots/${TAG}_initial.png"
if [ -n "$RVIZ_ID" ]; then
  xwd -id "$RVIZ_ID" -silent -out "shots/${TAG}_initial_rvizwin.xwd" 2>/dev/null \
    && python3 xwd2png.py "shots/${TAG}_initial_rvizwin.xwd" "shots/${TAG}_initial_rvizwin.png"
fi

echo "--- node list ---"
timeout 8 ros2 node list 2>&1 | sort
echo "--- topic list ---"
timeout 8 ros2 topic list 2>&1 | sort
echo "--- /joint_states initial ---"
timeout 6 ros2 topic echo --once /joint_states 2>&1 | head -14
echo "--- /real_follower/joint_states initial ---"
timeout 6 ros2 topic echo --once /real_follower/joint_states 2>&1 | head -20

# Move the simulated follower by commanding /joint_commands.
POSE='[0.35, 0.25, -0.45, 0.30, 0.20, 0.50]'
echo "--- publish /joint_commands $POSE ---"
ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState \
  "{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: ${POSE}}" \
  > "logs/${TAG}_joint_cmd.log" 2>&1
sleep 6

RVIZ_ID=$(xwininfo -root -tree 2>/dev/null | awk '/RViz"/ {print $1; exit}')
xwd -root -silent -out "shots/${TAG}_moved.xwd"
python3 xwd2png.py "shots/${TAG}_moved.xwd" "shots/${TAG}_moved.png"
if [ -n "$RVIZ_ID" ]; then
  xwd -id "$RVIZ_ID" -silent -out "shots/${TAG}_moved_rvizwin.xwd" 2>/dev/null \
    && python3 xwd2png.py "shots/${TAG}_moved_rvizwin.xwd" "shots/${TAG}_moved_rvizwin.png"
fi

echo "--- /joint_states after move ---"
timeout 6 ros2 topic echo --once /joint_states 2>&1 | head -14
echo "--- /real_follower/joint_states after move ---"
timeout 6 ros2 topic echo --once /real_follower/joint_states 2>&1 | head -20
echo "--- /real_follower/joint_states rate ---"
timeout 5 ros2 topic hz /real_follower/joint_states 2>&1 | head -5
echo "--- /real_follower topics ---"
timeout 8 ros2 topic list 2>&1 | grep -i 'real_follower\|follower\|telemetry' || true
echo "--- emulator state (truncated) ---"
head -c 2200 "logs/${TAG}_emu.state.json" 2>/dev/null; echo
echo "--- launch log: errors/warnings (filtered) ---"
grep -nE 'ERROR|Error|error|died|Failed|failed|WARN|Warn' "logs/${TAG}_launch.log" \
  | grep -v 'kdl_parser\|end-of-life\|Deleting a connection\|gazebo_ros_init' | head -30
echo "--- launch log tail ---"
tail -25 "logs/${TAG}_launch.log"

# --- cleanup (only processes started in this invocation / PID namespace) ----
kill -INT "$LPID" 2>/dev/null
sleep 2
kill -9 "$LPID" 2>/dev/null
pkill -9 -x gzserver 2>/dev/null
pkill -9 -x rviz2 2>/dev/null
pkill -9 -x robot_state_publisher 2>/dev/null
pkill -9 -x spawn_robot 2>/dev/null
pkill -9 -x follower_bridge 2>/dev/null
sleep 0.5
kill -9 "$EPID" 2>/dev/null
kill -9 "$XPID" 2>/dev/null
echo "${TAG} test done"
