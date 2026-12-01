#!/usr/bin/env bash
export HOME="/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch/home"
SCR="/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch"
OUT="$SCR/poses2"; rm -rf "$OUT"; mkdir -p "$OUT"
XVFB="$SCR/xvfb"
export PATH="$XVFB/root/usr/bin:$PATH"
export LD_LIBRARY_PATH="$XVFB/root/usr/lib/x86_64-linux-gnu:$XVFB/root/usr/lib:$LD_LIBRARY_PATH"
export DISPLAY=:99
Xvfb :99 -screen 0 1280x1024x24 +extension GLX +render -noreset > "$OUT/xvfb.log" 2>&1 &
XPID=$!
sleep 2
source /opt/ros/humble/setup.bash
source /home/nepenthe/zmf/Paper/paper_ws/install/setup.bash
for p in $(pgrep -x gzserver 2>/dev/null); do kill -9 "$p" 2>/dev/null; done
sleep 1

run_pose() {
  local name="$1"; local pose="$2"
  echo "===== $name pose='$pose' ====="
  ros2 launch bring_up bring_up.launch.py rviz:=false camera_pose:="$pose" > "$OUT/$name.log" 2>&1 &
  local pid=$!
  local ok=0
  for i in $(seq 1 90); do
    if ros2 topic list 2>/dev/null | grep -q "/wrist_camera/image_raw"; then ok=1; break; fi
    sleep 1
  done
  echo "topic ready after ${i}s"
  timeout 60 python3 "$SCR/imgrab2.py" "$OUT/${name}_spawn" 2
  ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState '{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: [0.3, 0.4, -0.2, 0.1, 0.0, 0.5]}' > /dev/null 2>&1
  sleep 4
  timeout 60 python3 "$SCR/imgrab2.py" "$OUT/${name}_moved" 2
  kill -INT "$pid" 2>/dev/null
  sleep 2
  for p in $(pgrep -x gzserver 2>/dev/null); do kill -9 "$p" 2>/dev/null; done
  for p in $(pgrep -f "ros2 [l]aunch bring_up" 2>/dev/null); do kill -9 "$p" 2>/dev/null; done
  sleep 1
}

run_pose z0265 "0 0 0.0265 0 -1.5708 3.14159"
run_pose z0300 "0 0 0.030 0 -1.5708 3.14159"
kill -9 "$XPID" 2>/dev/null
ls -la "$OUT"
