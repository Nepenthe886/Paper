#!/usr/bin/env bash
# Baseline: existing sim launch with RViz under Xvfb (no real_bring_up).
# Validates the headless display + screenshot pipeline the final launch reuses.
set +u
SCRATCH="/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch"
GUI="$SCRATCH/real-gui"
cd "$GUI"
export HOME="$SCRATCH/home"
export DISPLAY=:97
export ROS_DOMAIN_ID=75
export GAZEBO_MASTER_URI=http://127.0.0.1:11375
source /opt/ros/humble/setup.bash
source /home/nepenthe/zmf/Paper/paper_ws/install/setup.bash

"$SCRATCH/xvfb/root/usr/bin/Xvfb" :97 -screen 0 1440x900x24 +extension GLX +render -noreset > logs/baseline_xvfb.log 2>&1 &
XPID=$!
sleep 1.5
xdpyinfo -display :97 > /dev/null 2>&1 || { echo "Xvfb failed"; exit 1; }

ros2 launch bring_up bring_up.launch.py rviz:=true > logs/baseline_launch.log 2>&1 &
LPID=$!

for i in $(seq 1 60); do
  if ros2 topic list 2>/dev/null | grep -q '/wrist_camera/image_raw'; then
    echo "topics ready after ~$((i / 2))s"
    break
  fi
  sleep 0.5
done
sleep 9

xwd -root -silent -out shots/baseline_initial.xwd
python3 xwd2png.py shots/baseline_initial.xwd shots/baseline_initial.png

ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState \
  '{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: [0.3, 0.4, -0.2, 0.1, 0.0, 0.5]}' > /dev/null 2>&1
sleep 5
xwd -root -silent -out shots/baseline_moved.xwd
python3 xwd2png.py shots/baseline_moved.xwd shots/baseline_moved.png

echo "--- windows ---"
xwininfo -root -tree 2>/dev/null | grep -iE 'rviz|Gazebo' | head
echo "--- log errors ---"
grep -nE 'ERROR|Error|died|Failed|failed' logs/baseline_launch.log | grep -v 'kdl_parser' | head

kill -INT "$LPID" 2>/dev/null
sleep 2
kill -9 "$LPID" 2>/dev/null
pkill -9 -x gzserver 2>/dev/null
pkill -9 -x rviz2 2>/dev/null
pkill -9 -x robot_state_publisher 2>/dev/null
pkill -9 -x spawn_robot 2>/dev/null
sleep 0.5
kill -9 "$XPID" 2>/dev/null
echo "baseline done"
