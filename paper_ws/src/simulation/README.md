# SO-101 仿真环境（simulation）

本目录在 **ROS 2 Humble + Gazebo Classic 11** 下为 SO-101 六自由度机械臂搭建了一套基础仿真环境：
机械臂 + 腕部相机 + 关节位置控制 + RViz2 可视化。按项目约定，**只有启动文件使用 Python
launch**；其余代码（Gazebo 系统插件、模型生成器）均为 **C++**，没有 Python 节点，也不依赖
`ros2_control`。描述文件（URDF、SDF、RViz YAML）保留对应格式。

```
┌──────────────────────────────┐
│ bring_up.launch.py          │
│  ├─ gzserver                 │  Gazebo 物理世界（桌面/地面/光照）
│  │   -s gazebo_ros_init      │    /clock、reset 服务
│  │   -s gazebo_ros_factory   │    /spawn_entity、/delete_entity
│  │   -s libso101_control.so  │    本包 C++ 系统插件：关节位置伺服 + /joint_states
│  ├─ spawn_robot（C++ 节点）  │  读 URDF、展开 package:// mesh 路径、调用 /spawn_entity
│  ├─ robot_state_publisher    │  /robot_description + /tf、/tf_static
│  └─ rviz2                    │  Grid + RobotModel + TF + /wrist_camera/image_raw
└──────────────────────────────┘
```

## 目录结构

```
src/simulation/
├── README.md                     # 本文（环境总览）
├── bring_up/                     # 【功能包】仿真启动 + C++ 插件/spawner + RViz 可视化
│   ├── package.xml / CMakeLists.txt
│   ├── src/so101_control.cpp     # Gazebo 系统插件（C++）：6 关节位置伺服、50Hz /joint_states
│   ├── src/spawn_robot.cpp       # C++ spawner：URDF → /spawn_entity（替代 spawn_entity.py）
│   ├── launch/bring_up.launch.py # Python launch（允许的唯一 Python 文件类型）
│   ├── launch/display.launch.py  # 仅 RViz + robot_state_publisher（不用 Gazebo 也能看模型）
│   ├── config/so101.rviz         # 完整仿真可视化（含手腕相机面板）
│   ├── config/display.rviz       # 纯模型/TF 预览
│   └── README.md                 # 使用说明、话题/服务表、已知限制
├── robot/                        # SO-101 URDF / MuJoCo 模型与 STL 网格资源（上游资源）
│   ├── so101_new_calib_camera.urdf   # 仿真使用的 URDF（已加 Gazebo 扩展，见下）
│   ├── so101_new_calib_camera.xml    # MuJoCo 版（含腕部相机）
│   ├── assets/                       # STL 网格
│   └── README.md                     # 上游标定说明
└── world/
    └── so101.world               # Gazebo 世界：地面、阳光、桌面（0.6×0.5×0.42 m）
```

## 快速开始

```bash
cd /home/nepenthe/zmf/Paper/paper_ws        # 或你自己的 colcon 工作区
source /opt/ros/humble/setup.bash
colcon build --symlink-install --packages-select bring_up
source install/setup.bash

# 完整仿真（Gazebo 物理 + 机器人 + RViz）
ros2 launch bring_up bring_up.launch.py

# 无显示/无 GPU 环境：只跑仿真与 ROS 接口
ros2 launch bring_up bring_up.launch.py rviz:=false

# 只检查 URDF/TF（不启动 Gazebo）
ros2 launch bring_up display.launch.py
```

关节控制（目标位置，单位弧度，`name` 与 `position` 按关节名匹配）：

```bash
ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState \
  "{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], \
    position: [0.3, 0.4, -0.2, 0.1, 0.0, 0.5]}"
```

更多参数、话题/服务、手动分部启动与限制见 [bring_up/README.md](bring_up/README.md)。

## 机器人描述的关键修改

`robot/so101_new_calib_camera.urdf` 在原上游文件基础上做了与仿真相关的修改（原始标定/几何未变）：

1. **世界锚定**：增加 `<link name="world"/>` 与 `world -> base_link` 固定关节，使基座在 Gazebo
   中固定（不会被重力/接触推走），同时 RViz 的 TF 树根为 `world`。
2. **网格路径**：`assets/*.stl` → `package://bring_up/robot/assets/*.stl`，RViz 通过 ament 索引解析；
   `spawn_robot` 在生成模型前会把 `package://` 展开成安装目录绝对路径，Gazebo 端也能找到网格。
3. **腕部相机**（`wrist_camera_link`）：640×480 @ 30 Hz、水平视场角 1.396 rad，
   由 `libgazebo_ros_camera.so` 发布 `/wrist_camera/image_raw`、`/wrist_camera/camera_info`
   （话题规则 `<namespace>/<camera_name>/image_raw`，这里只设 `camera_name=wrist_camera`）；
   使用 `<preserveFixedJoint>` 保留相机连杆（URDF→SDF 转换默认会合并固定关节）；
   相机传感器位姿 `<pose>0 0 0.0265 0 -1.5708 3.14159</pose>`：CAD 相机坐标系 +X 朝上、
   +Z 是镜头方向；实际渲染验证 Gazebo Classic 相机沿传感器 **+X** 看、+Z 向上，故该旋转
   让镜头朝 `+Z_link`（夹爪/工作空间方向）、图像正立。沿 +Z 前移 26.5 mm 是为了把传感器
   移到镜片前表面：相机连杆原点在黑色相机模块内部，留在原点会把镜头筒拍成画面中央的大黑圈。
   该位姿可用 launch 参数 `camera_pose` 覆盖（不必改/重编 URDF）。
4. **RViz/Gazebo 颜色统一**：`<material><color>` 只影响 RViz，Gazebo 需要 material script，
   且 Gazebo Classic 的 URDF 导入只支持按连杆材质。因此把 6 个混合材质连杆拆成
   「主体 + `*_motor` 视觉子连杆」（固定关节 + `preserveFixedJoint`，只拆 visual、不动
   碰撞/惯量），并把 URDF 颜色改成与 Gazebo 材质脚本完全相同的 RGB
   （`3d_printed = 1 1 0` ↔ `Gazebo/Yellow`；`sts3215 = 0.1 0.1 0.1` ↔ `Gazebo/FlatBlack`）。
   这样 RViz（逐 visual 材质）与 Gazebo（逐连杆材质）渲染一致。
5. **关节动力学**：`<dynamics damping="0.01" friction="0.05"/>`、`<limit effort="2.94" velocity="5"/>`
   （对齐 STS3215 的 2.94 N·m 力矩上限）。注意上游 MuJoCo 模型用 `damping=0.6`，该值在这些
   小惯量连杆上会让 ODE 数值发散，因此仿真 URDF 使用小阻尼。
6. **base_link 碰撞网格移除**（与上游 README 的说明一致），避免基座与桌面的初始穿透。

## 设计决策与取舍

- **为什么只有启动文件用 Python**：按项目约定，launch 文件允许使用 Python（ROS 2 官方推荐
  launch 写作方式，替换/组合节点更方便）；其余全部用 C++——Gazebo 系统插件与 URDF 生成器
  都是进程内/高性能代码，`spawn_entity.py` 也被 `bring_up/spawn_robot` 取代，环境里没有
  其它 Python 节点。
- **为什么不用 `ros2_control`**：本机（Ubuntu 22.04 + Humble）未安装 `ros2_control` 且无 sudo，
  因此用自研 C++ 系统插件实现“订阅 `/joint_commands` → 关节伺服 → 发布 `/joint_states`”。
  接口保持与常见 controller 类似的语义，后续若安装 `ros2_control` 可平滑替换。
- **为什么关节用运动学位置伺服**：实测（见 `bring_up/src/so101_control.cpp` 头部注释）
  `Joint::SetVelocity()+fmax` 在 Gazebo Classic/ODE 上不产生力矩；力矩 PID 在腕/夹爪关节
  （~1e-5 kg·m²）上因缺少电机 armature 建模而抖动/发散。故采用每步 `SetPosition()` 的
  速度限幅位置伺服（≤2.5 rad/s），并关闭机器人连杆重力（等价理想重力补偿），
  保证可视化与数据采集所需的精确、平滑、可重复的关节角。
  如需真实抓取力/接触反力/RL 动力学，建议：安装 `ros2_control` + 按 armature 放大连杆惯量，
  或把 `bring_up` 的接口复用到 MuJoCo 后端。
- **为什么有 `world/` 与 `robot/` 两个非包目录**：与用户既定目录一致；`bring_up/CMakeLists.txt`
  在安装时把它们复制到 `share/bring_up/{world,robot}`，launch 用 `$(find-pkg-share bring_up)` 引用。

## 已验证（本机 headless，无 GPU/GLX）

- `colcon build` 通过（`-Wall -Wextra` 无警告）。
- `ros2 launch bring_up bring_up.launch.py rviz:=false`：gzserver 启动、C++ spawner 成功
  生成实体、`/joint_states` ≈48 Hz（仿真时间 50 Hz，RTF≈0.96）、`/clock`、`/tf`、`/tf_static`、
  `/robot_description` 正常，无运行时错误。
- 保持初始位姿无漂移；发布目标后 3 s 六关节位置误差 0（精确收敛）。
- `world -> base_link` TF 正确，`tf2_echo world gripper_link` 可查询；模型位姿固定在 (0,0,0.42)。
- 无显示环境下 Gazebo 渲染被禁用，相机话题不出现（预期）；RViz/gzclient/相机图像需在有
  GPU/可用的 X11 显示的机器上验证（本仓库未能在本机做 GUI 验证）。
- **修改 `robot/` 或 `world/` 后需要重新 `colcon build`**（复制安装，不是符号链接）。
- 相机话题名、画面朝向、Gazebo 颜色等排查步骤见 [bring_up/README.md](bring_up/README.md) 第 8.1 节。

## 后续可扩展方向

- 桌面抓取任务：在世界中加物体 + 在 `bring_up` 中加 C++ 轨迹/抓取示例节点。
- 遥操作/数据采集：加 C++ 键盘或 leader 臂接口，rosbag2 录制相机与 `/joint_states`。
- 策略评估：在 `/joint_commands` 上接入策略输出（弧度），统一走现有话题即可。
- 物理真实性：引入 `ros2_control` 或 MuJoCo 后端（复用同一 URDF/launch 结构）。
