# bring_up — SO-101 Gazebo Classic 仿真启动包

本包提供 SO-101 六自由度机械臂在 **Gazebo Classic 11 + ROS 2 Humble** 下的完整仿真
启动能力，并用 RViz2 做可视化。不依赖 `ros2_control`，关节伺服由本包自研的 C++
Gazebo 系统插件实现。

## 1. 功能概述

- **Gazebo 物理仿真**：加载 `world/so101.world`（桌面场景），生成机器人 URDF 并做物理模拟
  （世界、重力、接触等由 Gazebo/ODE 计算；机械臂本体由下面的 C++ 插件做关节位置伺服）。
- **C++ 系统插件 `libso101_control.so`**：由 `gzserver -s` 加载。订阅 `/joint_commands`
  （`sensor_msgs/msg/JointState`，目标位置，单位弧度），对 6 个关节做**速度限幅位置伺服**
  （每步 `SetPosition`，最大 2.5 rad/s），并关闭机器人连杆重力以模拟理想重力补偿；
  同时发布 `/joint_states`（当前关节位置、伺服速度、effort=0）。
- **C++ spawner `spawn_robot`**：调用 Gazebo 的 `/spawn_entity` 服务把 URDF 生成到世界中
  （替代 `spawn_entity.py`），支持自定义实体名与生成位姿。
- **手腕相机**：URDF 中 `wrist_camera_link` 自带 `gazebo_ros_camera` 插件，发布
  `/wrist_camera/image_raw` 与 `/wrist_camera/camera_info`（640×480 @ 30 Hz，frame
  `wrist_camera_link`）。相机传感器位姿 `<pose>0 0 0.0265 0 -1.5708 3.14159</pose>`：经实际渲染验证，
  Gazebo Classic 相机沿传感器 **+X** 看、+Z 向上（图像右方向 = -Y）；CAD 相机坐标 +X 朝上、
  +Z 为镜头方向，故旋转 `0 -pi/2 pi` 使镜头朝 `+Z_link`（夹爪/工作空间方向）。
  同时把传感器沿 +Z 前移 26.5 mm 到**镜片前表面**：相机连杆原点位于黑色相机模块内部，
  若留在原点会把镜头筒/黑色前盖拍成画面中央的大黑圈。launch 参数 `camera_pose`
  可在启动时覆盖该传感器位姿（`x y z roll pitch yaw`），用于快速调整，无需改/重编 URDF。
- **RViz 与 Gazebo 颜色一致**：URDF 的 `<material><color>` 只对 RViz 生效，Gazebo 需要
  material script；且 Gazebo Classic 的 URDF 导入只支持**按连杆**材质。因此 URDF 把每个
  混合材质的连杆拆成「主体 + `*_motor` 视觉子连杆」（固定关节 + `preserveFixedJoint`），
  URDF 颜色也改成与 Gazebo 材质脚本完全相同的 RGB（`3d_printed = 1 1 0` ↔ `Gazebo/Yellow`，
  `sts3215 = 0.1 0.1 0.1` ↔ `Gazebo/FlatBlack`）。现在 RViz 与 Gazebo 中打印件黄色、
  电机/相机黑色，逐 visual 一致。
- **RViz2 可视化**：`so101.rviz` 包含 Grid、RobotModel、TF 与手腕相机图像面板；
  `display.rviz` 为不启动 Gazebo 的纯 URDF/TF 预览配置。

## 2. 目录结构

```
src/simulation/
├── bring_up/                     # 本包
│   ├── package.xml
│   ├── CMakeLists.txt
│   ├── src/
│   │   ├── so101_control.cpp     # Gazebo 系统插件（关节伺服 + /joint_states）
│   │   └── spawn_robot.cpp       # C++ spawner（/spawn_entity 客户端）
│   ├── launch/                  # Python launch（本项目唯一允许的 Python 文件）
│   │   ├── bring_up.launch.py   # 顶层仿真启动（gzserver + rsp + spawn + rviz2）
│   │   └── display.launch.py    # 纯 RViz 预览（不启动 Gazebo）
│   ├── config/
│   │   ├── so101.rviz            # 仿真可视化（含相机图像）
│   │   └── display.rviz          # 纯模型预览
│   └── README.md                 # 本文
├── robot/                        # SO-101 URDF 与网格资源
│   ├── so101_new_calib_camera.urdf
│   ├── assets/
│   └── README.md                 # 标定方法与模型说明
└── world/
    └── so101.world               # Gazebo 世界文件
```

构建安装后，`bring_up` 包的 share 目录中会有：

```
share/bring_up/
├── launch/{bring_up,display}.launch.py
├── config/{so101,display}.rviz
├── robot/          # 由 ../robot 安装而来（含 so101_new_calib_camera.urdf 与 assets/）
└── world/          # 由 ../world 安装而来（so101.world）
```

## 3. 依赖

- ROS 2 **Humble**
- **Gazebo Classic 11** 及 `gazebo_ros`
  （`ros-humble-gazebo-ros`、`ros-humble-gazebo-ros-pkgs`、`ros-humble-gazebo-dev`、
  `ros-humble-gazebo-msgs`）
- `robot_state_publisher`、`rviz2`
- 编译依赖：`rclcpp`、`sensor_msgs`、`geometry_msgs`、`gazebo_msgs`、`gazebo_dev`、
  `ament_index_cpp`

> 说明：本包面向 **Gazebo Classic（gzserver/gzclient）**，不适用于新版 Gazebo Sim
> （`gz sim` / Ignition）。

## 4. 构建

在 colcon 工作区根目录执行（示例路径 `<你的工作区>/paper_ws`，例如
`/home/nepenthe/zmf/Paper/paper_ws`）：

```bash
cd <你的工作区>/paper_ws
source /opt/ros/humble/setup.bash
colcon build --symlink-install
source install/setup.bash
```

只编译本包可加 `--packages-select bring_up`。

> 若 `HOME` 不可写（受限沙箱、CI 等），先 `export HOME=<某个可写目录>`；
> Gazebo 启动时会写 `~/.gazebo`。

## 5. 运行仿真

```bash
# 完整仿真：gzserver + spawn + robot_state_publisher + RViz2
ros2 launch bring_up bring_up.launch.py

# 不开 RViz（无图形环境/远程终端时常用）
ros2 launch bring_up bring_up.launch.py rviz:=false

# 打开 Gazebo GUI 窗口（需要可用的 OpenGL/X11 显示）
ros2 launch bring_up bring_up.launch.py gzclient:=true

# 调整生成位置/实体名
ros2 launch bring_up bring_up.launch.py z:=0.45 entity:=so101

# 查看全部参数及说明
ros2 launch bring_up bring_up.launch.py --show-args
```

### 5.1 `bring_up.launch.py` 参数表

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `world` | `share/bring_up/world/so101.world` | Gazebo 世界 SDF |
| `urdf` | `share/bring_up/robot/so101_new_calib_camera.urdf` | 机器人 URDF |
| `camera_pose` | `0 0 0.0265 0 -1.5708 3.14159` | 腕部相机传感器位姿 `x y z roll pitch yaw`（相对 `wrist_camera_link`，launch 时注入 URDF） |
| `entity` | `so101` | Gazebo 实体名 |
| `x` | `0.0` | 生成位置 X（米，世界系） |
| `y` | `0.0` | 生成位置 Y（米，世界系） |
| `z` | `0.42` | 生成位置 Z（米，默认即桌面 + 基座高度） |
| `roll` | `0.0` | 生成姿态 roll（弧度） |
| `pitch` | `0.0` | 生成姿态 pitch（弧度） |
| `yaw` | `0.0` | 生成姿态 yaw（弧度） |
| `rviz` | `true` | 是否启动 RViz2 |
| `gzclient` | `false` | 是否启动 Gazebo GUI 客户端 |
| `use_sim_time` | `true` | ROS 节点是否使用仿真时钟（`/clock`） |

### 5.2 纯 URDF / TF 预览（不启动 Gazebo）

```bash
ros2 launch bring_up display.launch.py
# 或指定其它 URDF / 关闭 RViz
ros2 launch bring_up display.launch.py urdf:=/path/to/robot.urdf
ros2 launch bring_up display.launch.py rviz:=false
```

参数：`urdf`（默认同上）、`rviz`（默认 `true`）、`use_sim_time`（默认 `false`）。
用途：检查 URDF 能否解析、网格是否齐全、`world -> base_link -> ...` TF 树是否正确。

### 5.3 手动分部启动（便于调试）

每个终端都先：

```bash
source /opt/ros/humble/setup.bash
source <你的工作区>/paper_ws/install/setup.bash
```

```bash
# 终端 1：Gazebo 服务器（含 factory 服务与自定义控制插件）
gzserver --verbose \
  -s libgazebo_ros_init.so \
  -s libgazebo_ros_factory.so \
  -s libso101_control.so \
  "$(ros2 pkg prefix --share bring_up)/world/so101.world"

# 终端 2：C++ spawner（把 URDF 生成到世界中）
ros2 run bring_up spawn_robot --ros-args \
  -p urdf:="$(ros2 pkg prefix --share bring_up)/robot/so101_new_calib_camera.urdf" \
  -p entity:=so101 -p x:=0.0 -p y:=0.0 -p z:=0.42 \
  -p roll:=0.0 -p pitch:=0.0 -p yaw:=0.0 \
  -p timeout:=60.0 -p reference_frame:=world

# 终端 3：robot_state_publisher（发布 /robot_description 与 TF）
ros2 run robot_state_publisher robot_state_publisher --ros-args \
  -p robot_description:="$(cat "$(ros2 pkg prefix --share bring_up)/robot/so101_new_calib_camera.urdf")" \
  -p use_sim_time:=true

# 终端 4：RViz2
ros2 run rviz2 rviz2 \
  -d "$(ros2 pkg prefix --share bring_up)/config/so101.rviz" \
  --ros-args -p use_sim_time:=true
```

## 6. 话题与服务

### 6.1 话题（Topics）

| 话题 | 类型 | 方向 | 说明 |
| --- | --- | --- | --- |
| `/joint_commands` | `sensor_msgs/msg/JointState` | 插件订阅 | 关节目标位置（弧度），`name` 与 `position` 按序对应 |
| `/joint_states` | `sensor_msgs/msg/JointState` | 插件发布 | 当前关节位置 / 伺服速度 / effort=0（运动学伺服） |
| `/robot_description` | `std_msgs/msg/String` | rsp 发布（Transient Local） | URDF 文本，RViz RobotModel 订阅 |
| `/tf`、`/tf_static` | `tf2_msgs/msg/TFMessage` | rsp 发布 | 机器人 TF 树 |
| `/wrist_camera/image_raw` | `sensor_msgs/msg/Image` | 相机插件发布 | 手腕相机图像 640×480@30Hz |
| `/wrist_camera/camera_info` | `sensor_msgs/msg/CameraInfo` | 相机插件发布 | 相机内参 |
| `/clock` | `rosgraph_msgs/msg/Clock` | Gazebo 发布 | 仿真时钟 |

受控关节（6 个）：`shoulder_pan`、`shoulder_lift`、`elbow_flex`、`wrist_flex`、
`wrist_roll`、`gripper`。

### 6.2 服务（Services）

| 服务 | 类型 | 提供者 | 说明 |
| --- | --- | --- | --- |
| `/spawn_entity` | `gazebo_msgs/srv/SpawnEntity` | `gazebo_ros_factory` | 生成实体（`spawn_robot` 调用） |
| `/delete_entity` | `gazebo_msgs/srv/DeleteEntity` | `gazebo_ros_factory` | 删除实体 |
| `/get_entity_state` | `gazebo_msgs/srv/GetEntityState` | `gazebo_ros_factory` | 查询实体位姿 |
| `/set_entity_state` | `gazebo_msgs/srv/SetEntityState` | `gazebo_ros_factory` | 设置实体位姿 |
| `/reset_simulation` | `std_srvs/srv/Empty` | `gazebo_ros_init` | 重置整个仿真 |
| `/reset_world` | `std_srvs/srv/Empty` | `gazebo_ros_init` | 重置世界（保留机器人） |
| `/pause_physics`、`/unpause_physics` | `std_srvs/srv/Empty` | `gazebo_ros_init` | 暂停 / 恢复物理 |

## 7. 关节指令示例

向 6 个关节发送一组目标位置（弧度）。`name` 与 `position` 一一对应，顺序可自定，
插件按关节名匹配：

```bash
ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState \
  "{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: [0.0, -0.3, 0.5, -0.4, 0.0, 0.6]}"
```

验证状态回传 / 仿真时钟：

```bash
ros2 topic echo /joint_states
ros2 topic hz /clock
ros2 topic hz /wrist_camera/image_raw
```

查看相机图像（本机无显示时）：

```bash
ros2 run rqt_image_view rqt_image_view /wrist_camera/image_raw
```

## 8. 已知限制

- **无 GPU / 无可用 DISPLAY 的机器**：`gzserver` 可以 headless 运行，但 RViz2 与
  `gzclient`、以及 Gazebo 相机传感器的图像渲染都需要可用的 OpenGL（X11/GLX）。
  没有可用显示时请用 `rviz:=false`，并保持 `gzclient:=false`；相机话题可能为空。
- **不使用 `ros2_control`**：因此关节伺服由本包自研的 C++ Gazebo 系统插件
  （`libso101_control.so`）实现，直接订阅 `/joint_commands` 并输出 `/joint_states`，
  不提供 `controller_manager` / `joint_trajectory_controller` 接口。
- **机械臂是运动学位置伺服，不是力矩/动力学控制**：实测本环境（Gazebo Classic 11 + ODE，
  1 ms 步长）下 `Joint::SetVelocity()+SetParam("fmax")` 不产生电机力矩；力矩 PID 在
  shoulder/elbow 稳定，但 wrist/gripper 会高频抖动/发散，因为 Gazebo 不建模 STS3215 的
  电机 armature（MuJoCo 模型中为 `armature=0.028`），这些小惯量连杆（~1e-5 kg·m²）在
  1 ms 显式积分下无法稳定阻尼。因此当前版本用 `SetPosition` 做速度限幅位置伺服，并关闭
  机器人连杆重力（等价于理想重力补偿）。**手臂与物体的接触仍会产生力，但手臂不会被
  重力/接触“压住”**；若后续需要真实抓取力/接触反力/强化学习动力学，建议引入
  `ros2_control` + 在 URDF 中按 armature 放大连杆惯量（或改用 MuJoCo 后端），
  本包的话题与 launch 结构可直接复用。
- **base_link 碰撞网格已移除**（与 `robot/README.md` 中上游说明一致），避免基座与桌面
  的初始穿透：机器人基座锚定在桌面高度 z=0.42 上，桌面静态块顶面即 0.42。
- **gripper 仍使用弧度**（URDF 中为 revolute 关节，范围约 `-0.174533 … 1.74533`），
  尚未映射 LeRobot 的 `0`（闭合）到 `100`（张开）线性刻度。
- **相机**：640×480、30 Hz、水平视场角 1.396 rad，frame 为 `wrist_camera_link`，
  由 `libgazebo_ros_camera.so` 发布（话题 `/wrist_camera/...`）。
- 仅支持 **Gazebo Classic 11**；`gzserver`/`gzclient` 与 `gazebo_ros` 必须与 Humble 配套。
- 使用前必须 `source install/setup.bash`，否则找不到 `libso101_control.so` 与
  `share/bring_up` 下的 world/URDF/RViz 配置。
- **修改 `robot/` 或 `world/` 后必须重新 `colcon build`**：它们是从包外目录复制安装到
  `share/bring_up/`（不是符号链接），launch 读取的是安装后的副本。

### 8.1 相机排查（画面静止 / 话题不对）

1. 确认话题名：应为 `/wrist_camera/image_raw`、`/wrist_camera/camera_info`
   （`gazebo_ros_camera` 的话题规则是 `<ros namespace>/<camera_name>/image_raw`；
   之前配置同时设置了 namespace 与 camera_name，会出现
   `/wrist_camera/wrist_camera/image_raw`，已修正为只设 camera_name）。
   ```bash
   ros2 topic list | grep wrist_camera
   ros2 topic hz /wrist_camera/image_raw      # 应有 ~30 Hz
   ```
2. 如果 `gzserver` 输出 `[Err] [CameraSensor.cc:125] Unable to create CameraSensor.
   Rendering is disabled.`：说明 Gazebo 渲染被禁用（没有可用 DISPLAY/GL），相机不会出图。
   需要在有可用 OpenGL/X11 的环境启动（本仓库的 headless 测试环境就属于这种情况）。
3. 如果画面有更新但朝向不对，用 launch 参数 `camera_pose` 快速试不同传感器位姿
   （格式 `x y z roll pitch yaw`，相对 `wrist_camera_link`；launch 会把该位姿注入 URDF 副本，
   不用改源文件、不用重编）：
   ```bash
   # 当前默认（正确）：传感器在镜片前表面，镜头朝连杆 +Z（夹爪/工作空间方向）
   ros2 launch bring_up bring_up.launch.py camera_pose:='0 0 0.0265 0 -1.5708 3.14159'
   # 反了（看到机器人本体/后方）：之前错误的方向，镜头朝连杆 -Z
   ros2 launch bring_up bring_up.launch.py camera_pose:='0 0 0 0 1.5708 0'
   # 方向对但画面中间有黑圈：传感器仍在相机模块内部（镜头筒被拍进画面）
   ros2 launch bring_up bring_up.launch.py camera_pose:='0 0 0 0 -1.5708 3.14159'
   # 方向对但画面上下颠倒：同一镜头方向，图像旋转 180°
   ros2 launch bring_up bring_up.launch.py camera_pose:='3.14159 -1.5708 3.14159'
   ```
   确定正确的位姿后，可把 `src/simulation/bring_up/launch/bring_up.launch.py` 里
   `camera_pose` 的默认值改成它（也可同步改 URDF 里的 `<pose>`，二选一即可）。
4. RViz 的 Image 面板话题请填 `/wrist_camera/image_raw`（`config/so101.rviz` 已配好）。

## 9. 验收结果（本机无 GPU/GLX，headless 实测）

- `source install/setup.bash && ros2 launch bring_up bring_up.launch.py rviz:=false`：
  gzserver 启动、C++ spawner 成功生成实体、`/joint_states` 约 48 Hz（仿真时间 50 Hz，
  RTF≈0.96）、`/clock`、`/tf`、`/tf_static`、`/robot_description` 均正常。
- 静止保持：连续采样关节位置恒为 0（无漂移/抖动）；发布目标
  `[0.3, 0.4, -0.2, 0.1, 0, 0.5]` 后 3 s，6 关节位置误差为 0（速度限幅伺服收敛精确）。
- `world -> base_link` 静态 TF 存在，`tf2_echo world gripper_link` 可查询；
  模型位姿保持 `(0,0,0.42)`（基座锚定）。
- 相机话题在无显示环境不出现（Gazebo 渲染被禁用，属预期）；在有 GPU/X11 的机器上
  应出现 `/wrist_camera/image_raw` 与 `/wrist_camera/camera_info`。

## 10. 标定说明

URDF 采用 `robot/README.md` 中描述的 **new calibration** 约定：每个关节的虚拟零位
设在其关节行程的**中点**（另一种 old calibration 以“机械臂水平完全伸展”为零位）。
切换标定方式请参考 `robot/README.md`；`robot/README.md` 还说明了网格来源、
STS3215 电机参数与 gripper 的 LeRobot 映射注意事项。
