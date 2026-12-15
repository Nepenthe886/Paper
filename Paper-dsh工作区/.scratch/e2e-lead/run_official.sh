#!/usr/bin/env bash
WS=/home/nepenthe/zmf/Paper/Paper-dsh工作区
RUN="$WS/.scratch/e2e-lead/run4"
rm -rf "$RUN"; mkdir -p "$RUN"
export HOME="$WS/.scratch/home"
source /opt/ros/humble/setup.bash
source /home/nepenthe/zmf/Paper/paper_ws/install/setup.bash
source "$WS/.scratch/real-ws/install/setup.bash"
export ROS_DOMAIN_ID=79
export GAZEBO_MASTER_URI=http://127.0.0.1:11360
unset DISPLAY
python3 "$WS/.scratch/real-src/test/sts3215_emulator.py" --mode ch343 --counts 1059,886,2345,2017,3979,1942 --ready-file "$RUN/ready.txt" --state-file "$RUN/state.json" --log "$RUN/emulator.log" --run-seconds 120 > "$RUN/emulator.out" 2>&1 &
EPID=$!
for i in $(seq 1 50); do [ -f "$RUN/ready.txt" ] && break; sleep 0.2; done
SLAVE=$(sed -n 's/^PTY_SLAVE=//p' "$RUN/ready.txt")
echo "SLAVE=$SLAVE"
ros2 launch real_bring_up bring_up.launch.py rviz:=false follower_port:="$SLAVE" > "$RUN/launch.log" 2>&1 &
LPID=$!
for i in $(seq 1 100); do ros2 topic list 2>/dev/null | grep -qx '/joint_states' && break; sleep 0.5; done
sleep 1
for i in $(seq 1 80); do
  python3 - <<PY 2>/dev/null && break
import json,sys
d=json.load(open('$RUN/state.json'))
t=d.get('target',{})
sys.exit(0 if len(t)==6 and all(int(t[k])==2048 for k in t) and all(v==1 for v in d.get('torque_enable',{}).values()) else 1)
PY
  sleep 0.25
done
sleep 1
echo '=== preflight/tracking ==='
grep -E 'preflight:|servo ID|positionCorrection|follower ready|received first|tracking simulation' "$RUN/launch.log" | head -15
echo '=== writes sequence (first 12) ==='
python3 - <<PY
import json
d=json.load(open('$RUN/state.json'))
for w in d.get('writes',[])[:12]:
    print(w.get('instr'), 'addr', w.get('addr'), 'servo', w.get('servo_id'), 'targets', w.get('targets'), 'value', w.get('value'))
print('violations', d.get('violations'))
print('torque', d.get('torque_enable'), 'present', d.get('present'), 'target', d.get('target'))
PY
echo '=== publish pose1 ==='
ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState "{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: [0.35, 0.25, -0.45, 0.30, 0.20, 0.50]}" >/dev/null 2>&1
sleep 3
echo 'sim js:'; timeout 3 ros2 topic echo --once /joint_states sensor_msgs/msg/JointState 2>/dev/null | sed -n '/^position:/,/^velocity:/p' | head -8
echo 'targets:'; timeout 3 ros2 topic echo --once /real_follower/target_counts std_msgs/msg/Int32MultiArray 2>/dev/null | sed -n '/^data:/,/^---/p' | head -8
echo 'readback:'; timeout 3 ros2 topic echo --once /real_follower/joint_states sensor_msgs/msg/JointState 2>/dev/null | sed -n '/^position:/,/^velocity:/p' | head -8
echo '=== publish near-extreme pose ==='
ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState "{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: [1.837983618, -1.670793708, 1.644241877, -1.597504765, -2.607618250, 1.490351871]}" >/dev/null 2>&1
sleep 3
echo 'targets:'; timeout 3 ros2 topic echo --once /real_follower/target_counts std_msgs/msg/Int32MultiArray 2>/dev/null | sed -n '/^data:/,/^---/p' | head -8
echo '=== publish over-limit pose (clamp test) ==='
ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState "{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: [3.0, 3.0, 3.0, 3.0, 3.0, 3.0]}" >/dev/null 2>&1
sleep 3
echo 'targets:'; timeout 3 ros2 topic echo --once /real_follower/target_counts std_msgs/msg/Int32MultiArray 2>/dev/null | sed -n '/^data:/,/^---/p' | head -8
echo '=== warnings before cleanup ==='
grep -cE 'WARN|ERROR|FATAL' "$RUN/launch.log"
grep -nE 'WARN|ERROR|FATAL' "$RUN/launch.log" | head -5
echo '=== cleanup ==='
kill -INT $LPID 2>/dev/null
for i in $(seq 1 40); do
  if ! pgrep -f 'follower_bridge|gzserver.*so101' >/dev/null 2>&1; then break; fi
  sleep 0.25
done
sleep 1
for p in $(pgrep -f 'gzserver.*so101' 2>/dev/null); do kill -INT $p 2>/dev/null; done
kill -INT $EPID 2>/dev/null; wait $EPID 2>/dev/null
echo 'final emulator state:'; python3 - <<PY
import json
d=json.load(open('$RUN/state.json'))
print('torque', d.get('torque_enable'), 'present', d.get('present'), 'target', d.get('target'), 'violations', d.get('violations'))
print('writes', len(d.get('writes',[])))
PY
