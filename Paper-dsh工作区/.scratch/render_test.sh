#!/usr/bin/env bash
export HOME="/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch/home"
SCR="/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch"
export DISPLAY=:99
XVFB="$SCR/xvfb"
OUT="$SCR/camshots"; rm -rf "$OUT"; mkdir -p "$OUT"
export PATH="$XVFB/root/usr/bin:$PATH"
export LD_LIBRARY_PATH="$XVFB/root/usr/lib/x86_64-linux-gnu:$XVFB/root/usr/lib:$LD_LIBRARY_PATH"
Xvfb :99 -screen 0 1280x1024x24 +extension GLX +render -noreset > "$OUT/xvfb.log" 2>&1 &
XPID=$!
sleep 2
source /opt/ros/humble/setup.bash
source /home/nepenthe/zmf/Paper/paper_ws/install/setup.bash
ros2 launch bring_up bring_up.launch.py rviz:=false > "$OUT/launch.log" 2>&1 &
LPID=$!
for i in $(seq 1 90); do
  ros2 topic list 2>/dev/null | grep -q "/wrist_camera/image_raw" && break
  sleep 1
done
echo "camera topic after ${i}s"
ros2 topic list > "$OUT/topics.log" 2>&1
timeout 60 python3 "$SCR/imgrab.py" "$OUT/initial" 3
ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState '{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: [0.3, 0.4, -0.2, 0.1, 0.0, 0.5]}' > /dev/null 2>&1
sleep 4
timeout 60 python3 "$SCR/imgrab.py" "$OUT/moved" 3
echo "--- camera errors in launch log ---"
sed 's/\x1b\[[0-9;]*m//g' "$OUT/launch.log" | grep -iE "camera|render" | head -8
kill -INT "$LPID" 2>/dev/null
sleep 2
for p in $(pgrep -x gzserver 2>/dev/null); do kill -9 "$p" 2>/dev/null; done
kill -9 "$XPID" 2>/dev/null
ls -la "$OUT"
