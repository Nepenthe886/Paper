#!/usr/bin/env bash
# Final GUI verification of `ros2 launch real_bring_up bring_up.launch.py`.
# Xvfb :97 (1920x1080) + Lead's patched follower PTY emulator + full launch
# (sim + follower_bridge + simulation RViz), drive /joint_commands, capture
# screenshots, check topics/readback/log, then clean up only our processes.
#
# Usage: run_gui_e2e.sh [tag]
set +u
TAG="${1:-final}"
SCRATCH="/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch"
GUI="$SCRATCH/real-gui"
EMU="${EMU:-$SCRATCH/e2e-lead/emulator_fixed.py}"
cd "$GUI" || exit 1
export HOME="$SCRATCH/home"
export DISPLAY=:97
export ROS_DOMAIN_ID=75
export GAZEBO_MASTER_URI=http://127.0.0.1:11375
source /opt/ros/humble/setup.bash
source /home/nepenthe/zmf/Paper/paper_ws/install/setup.bash
source "$SCRATCH/real-ws/install/setup.bash"

rm -f "logs/${TAG}_"*

"$SCRATCH/xvfb/root/usr/bin/Xvfb" :97 -screen 0 1920x1080x24 +extension GLX +render -noreset \
  > "logs/${TAG}_xvfb.log" 2>&1 &
XPID=$!
sleep 1.5
xdpyinfo -display :97 > /dev/null 2>&1 || { echo "Xvfb failed"; cat "logs/${TAG}_xvfb.log"; exit 1; }

# --- follower PTY emulator (ch343 quirk like the real CH343 adapter) --------
python3 "$EMU" --mode ch343 --counts 2048,2048,2048,2048,2048,2048 \
  --ready-file "logs/${TAG}_emu.ready" --log "logs/${TAG}_emu.jsonl" \
  --state-file "logs/${TAG}_emu.state.json" \
  > "logs/${TAG}_emu_stdout.log" 2>&1 &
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

# --- launch under test (default rviz:=true, gzclient:=false) ----------------
ros2 launch real_bring_up bring_up.launch.py follower_port:="$PTY" \
  > "logs/${TAG}_launch.log" 2>&1 &
LPID=$!

for i in $(seq 1 100); do
  if ros2 topic list 2>/dev/null | grep -q '/wrist_camera/image_raw' \
     && ros2 topic list 2>/dev/null | grep -q '/real_follower/target_counts'; then
    echo "sim + bridge topics ready after ~$((i / 2))s"
    break
  fi
  sleep 0.5
done
sleep 10

snap() {  # snap <label>
  local label="$1"
  local rviz_id
  rviz_id=$(xwininfo -root -tree 2>/dev/null | awk '/RViz"/ {print $1; exit}')
  xwd -root -silent -out "shots/${TAG}_${label}.xwd"
  python3 xwd2png.py "shots/${TAG}_${label}.xwd" "shots/${TAG}_${label}.png"
  if [ -n "$rviz_id" ]; then
    xwd -id "$rviz_id" -silent -out "shots/${TAG}_${label}_rvizwin.xwd" 2>/dev/null \
      && python3 xwd2png.py "shots/${TAG}_${label}_rvizwin.xwd" \
           "shots/${TAG}_${label}_rvizwin.png"
  fi
}

echo "=== launcher processes / unique RViz windows ==="
xwininfo -root -tree 2>/dev/null | grep -i 'RViz' | sed 's/^ *//' | cut -c1-140
echo "rviz window count: $(xwininfo -root -tree 2>/dev/null | grep -ci 'RViz"')"

snap initial
echo "--- nodes ---"; timeout 8 ros2 node list 2>&1 | sort
echo "--- topics ---"; timeout 8 ros2 topic list 2>&1 | sort

echo "--- initial /joint_states ---"
timeout 5 ros2 topic echo --once /joint_states 2>&1 | sed -n '1,12p'
echo "--- initial /real_follower/target_counts ---"
timeout 5 ros2 topic echo --once /real_follower/target_counts 2>&1 | tail -3

POSE='[0.35, 0.25, -0.45, 0.30, 0.20, 0.50]'
echo "--- publish /joint_commands $POSE ---"
ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState \
  "{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: ${POSE}}" \
  > "logs/${TAG}_joint_cmd.log" 2>&1
sleep 6

snap moved

echo "--- sim /joint_states after move ---"
timeout 6 ros2 topic echo --once /joint_states > "logs/${TAG}_sim_js.txt" 2>&1
grep -A8 '^position:' "logs/${TAG}_sim_js.txt" | head -9
echo "--- real follower readback /real_follower/joint_states after move ---"
timeout 6 ros2 topic echo --once /real_follower/joint_states > "logs/${TAG}_real_js.txt" 2>&1
sed -n '1,25p' "logs/${TAG}_real_js.txt"
echo "--- /real_follower/target_counts after move ---"
timeout 6 ros2 topic echo --once /real_follower/target_counts 2>&1 | grep -A2 '^data:'
echo "--- /real_follower/servo_counts after move ---"
timeout 6 ros2 topic echo --once /real_follower/servo_counts 2>&1 | grep -A2 '^data:'
echo "--- /real_follower/joint_states rate ---"
timeout 8 ros2 topic hz /real_follower/joint_states 2>&1 | head -8
echo "--- /joint_states rate ---"
timeout 8 ros2 topic hz /joint_states 2>&1 | head -4

echo "--- emulator summary ---"
python3 - "$TAG" <<'PYEOF'
import json, sys
tag = sys.argv[1]
s = json.load(open('logs/%s_emu.state.json' % tag))
print('firmware', s.get('firmware'))
print('torque_enable', s.get('torque_enable'))
print('present', s.get('present'))
print('target', s.get('target'))
print('corrections', s.get('corrections'))
print('writes', len(s.get('writes', [])), 'violations', s.get('violations'), 'out_of_range_targets', s.get('out_of_range_targets'))
print('requests', s.get('requests'), 'flushes', s.get('flushes'))
w = s.get('writes', [])
if w:
    kinds = {}
    for e in w:
        k = (e.get('instr'), e.get('addr'), e.get('block_len'))
        kinds[k] = kinds.get(k, 0) + 1
    print('write kinds (instr, addr, len):', kinds)
PYEOF
echo "--- emulator stdout ---"; cat "logs/${TAG}_emu_stdout.log"
echo "--- launch errors/warnings (filtered) ---"
grep -nE 'ERROR|Error|error|died|Failed|failed|WARN|Warn|FATAL' "logs/${TAG}_launch.log" \
  | grep -v 'kdl_parser\|end-of-life\|Deleting a connection\|gazebo_ros_init' | head -25
echo "--- bridge log lines ---"
grep -n 'follower_bridge' "logs/${TAG}_launch.log" | sed 's/^\([0-9]*\):\[follower_bridge-[0-9]*\] /\1: /' | cut -c1-260 | head -30

# --- cleanup ----------------------------------------------------------------
kill -INT "$LPID" 2>/dev/null
sleep 2
kill -9 "$LPID" 2>/dev/null
pkill -9 -x gzserver 2>/dev/null
pkill -9 -x rviz2 2>/dev/null
pkill -9 -x robot_state_publisher 2>/dev/null
pkill -9 -x spawn_robot 2>/dev/null
pkill -9 -x follower_bridge 2>/dev/null
sleep 0.3
kill -INT "$EPID" 2>/dev/null
sleep 0.7
kill -9 "$EPID" 2>/dev/null
kill -9 "$XPID" 2>/dev/null
echo "${TAG} GUI test done"
