#!/usr/bin/env bash

WS=/home/nepenthe/zmf/Paper/Paper-dsh工作区
RUN="$WS/.scratch/e2e-lead/run2"
rm -rf "$RUN"; mkdir -p "$RUN"
export HOME="$WS/.scratch/home"
source /opt/ros/humble/setup.bash
source /home/nepenthe/zmf/Paper/paper_ws/install/setup.bash
source "$WS/.scratch/real-ws/install/setup.bash"
export ROS_DOMAIN_ID=75
export GAZEBO_MASTER_URI=http://127.0.0.1:11356
unset DISPLAY
python3 "$WS/.scratch/e2e-lead/emulator_fixed.py" --mode ch343 --counts 2048,2048,2048,2048,2048,2048 --ready-file "$RUN/ready.txt" --state-file "$RUN/state.json" --log "$RUN/emulator.log" --run-seconds 90 > "$RUN/emulator.out" 2>&1 &
EPID=$!
for i in $(seq 1 50); do [ -f "$RUN/ready.txt" ] && break; sleep 0.2; done
SLAVE=$(sed -n 's/^PTY_SLAVE=//p' "$RUN/ready.txt")
echo "SLAVE=$SLAVE"
ros2 launch real_bring_up bring_up.launch.py rviz:=false follower_port:="$SLAVE" > "$RUN/launch.log" 2>&1 &
LPID=$!
for i in $(seq 1 60); do
  if ros2 topic list 2>/dev/null | grep -q '/real_follower/joint_states'; then break; fi
  sleep 0.5
done
for i in $(seq 1 40); do
  if python3 -c "import json,sys; d=json.load(open('$RUN/state.json')); sys.exit(0 if all(v==1 for v in d.get('torque_enable',{}).values()) and len(d.get('torque_enable',{}))==6 else 1)" 2>/dev/null; then break; fi
  sleep 0.25
done
sleep 1
echo '=== preflight/tracking logs ==='
grep -E 'preflight:|servo ID|positionCorrection|follower ready|received first|tracking simulation|WARN|ERROR|FATAL' "$RUN/launch.log" | head -30
echo '=== state after preflight ==='
python3 - <<PY
import json
d=json.load(open('$RUN/state.json'))
print({k:d.get(k) for k in ['torque_enable','present','target','violations']})
print('writes:', [(w.get('instr'), w.get('servo_id'), w.get('addr'), w.get('targets')) for w in d.get('writes',[])][:12])
PY
echo '=== publish /joint_commands pose1 ==='
ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState "{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: [0.35, 0.25, -0.45, 0.30, 0.20, 0.50]}" > "$RUN/pub1.log" 2>&1
sleep 3
echo '--- sim /joint_states ---'
timeout 3 ros2 topic echo --once /joint_states sensor_msgs/msg/JointState 2>/dev/null | sed -n '/^position:/,/^---/p' | head -9
echo '--- /real_follower/target_counts ---'
timeout 3 ros2 topic echo --once /real_follower/target_counts std_msgs/msg/Int32MultiArray 2>/dev/null | sed -n '/^data:/,/^---/p' | head -8
echo '--- /real_follower/joint_states ---'
timeout 3 ros2 topic echo --once /real_follower/joint_states sensor_msgs/msg/JointState 2>/dev/null | sed -n '/^position:/,/^---/p' | head -9
echo '--- /real_follower/servo_counts ---'
timeout 3 ros2 topic echo --once /real_follower/servo_counts std_msgs/msg/Int32MultiArray 2>/dev/null | sed -n '/^data:/,/^---/p' | head -8
echo '--- emulator state ---'
python3 - <<PY
import json
d=json.load(open('$RUN/state.json'))
print({k:d.get(k) for k in ['torque_enable','present','target','violations']})
print('writes:', [(w.get('instr'), w.get('servo_id'), w.get('addr'), w.get('targets')) for w in d.get('writes',[])][:20])
PY
echo '=== publish pose2 ==='
ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState "{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: [0.30, 0.40, -0.20, 0.10, 0.00, 0.50]}" > "$RUN/pub2.log" 2>&1
sleep 3
echo '--- sim /joint_states ---'
timeout 3 ros2 topic echo --once /joint_states sensor_msgs/msg/JointState 2>/dev/null | sed -n '/^position:/,/^---/p' | head -9
echo '--- target_counts ---'
timeout 3 ros2 topic echo --once /real_follower/target_counts std_msgs/msg/Int32MultiArray 2>/dev/null | sed -n '/^data:/,/^---/p' | head -8
echo '--- readback ---'
timeout 3 ros2 topic echo --once /real_follower/joint_states sensor_msgs/msg/JointState 2>/dev/null | sed -n '/^position:/,/^---/p' | head -9
echo '--- emulator summary ---'
python3 - <<PY
import json
d=json.load(open('$RUN/state.json'))
print({k:d.get(k) for k in ['torque_enable','present','target','violations']})
print('num writes', len(d.get('writes',[])), 'last:', [(w.get('instr'), w.get('addr'), w.get('targets')) for w in d.get('writes',[])][-4:])
PY
echo '=== cleanup ==='
kill -INT $LPID 2>/dev/null
for i in $(seq 1 20); do kill -0 $LPID 2>/dev/null || break; sleep 0.25; done
sleep 1
echo '--- shutdown log tail ---'
tail -8 "$RUN/launch.log"
echo '--- emulator state after shutdown ---'
python3 - <<PY
import json
d=json.load(open('$RUN/state.json'))
print({k:d.get(k) for k in ['torque_enable','present','target']})
PY
kill -INT $EPID 2>/dev/null
wait $EPID 2>/dev/null
for p in $(pgrep -f 'gzserver.*so101' 2>/dev/null); do kill -INT $p 2>/dev/null; done
sleep 1
for p in $(pgrep -f 'gzserver.*so101' 2>/dev/null); do kill -9 $p 2>/dev/null; done
