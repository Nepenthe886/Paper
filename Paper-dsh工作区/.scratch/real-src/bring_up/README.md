# real_bring_up — 真机 SO-101 follower 跟随 Gazebo / RViz2

本包把**真实世界的 SO-101 follower** 接入现有 Gazebo Classic 仿真：启动仿真后，
`follower_bridge`（C++ 节点）订阅仿真里被 RViz2 显示的 follower 位姿
（`/joint_states`），用 follower 的端点标定把 URDF 关节角换算成舵机目标位置
（`targetPosition`），再通过串口实时驱动真机 follower。于是**真机 follower 与
RViz2 中的 follower 保持同一姿态**，方向是“真机跟随 RViz2/Gazebo”。

同时，本包把**已接入的真机腕部 USB 相机**替换进 RViz2：启动时关闭仿真机械臂
手腕相机的传感器/画面（不再发布 `/wrist_camera/*`），由 C++ 节点 `real_camera`
采集真机相机并发布 `/real_camera/image_raw`，RViz2 的相机面板改为显示真机画面。
相机设备用 udev 绑定为稳定名 `/dev/soarm101-camera`（见第 4.2 节与
[`docs/CAMERA.md`](docs/CAMERA.md)）。

> 目录位置：`paper_ws/src/real/bring_up`。仿真包已经占用了 `bring_up` 这个包名，
> 所以本包命名为 **`real_bring_up`**（launch 文件仍叫 `bring_up.launch.py`）。

```
 Gazebo /joint_commands
        │
        ▼
 libso101_control.so (仿真包 bring_up，不改动；腕部相机 sensor 在启动时移除)
        │  /joint_states（仿真 follower 当前位姿）
        ├──────────────► robot_state_publisher ──► RViz2（固定坐标系 world）
        │                                             ▲
        ▼                                             │ Real Wrist Camera 面板
 follower_bridge (本包 C++)          ← /real_follower/*    │ /real_camera/image_raw
   · 预检（固件/模式/限幅/positionCorrection）            │
   · URDF 角 → 目标计数（follower 端点标定）              │
   · 限幅到 EEPROM 限位                                   │
   · SYNC_WRITE 0x29..0x2F（每周期 7 字节 × 6 舵机）      │
        │                                                 │
        ▼                                                 │
 真机 follower 6× STS3215                         real_camera (本包 C++)
 （/dev/soarm101-follower，1 Mbaud，原厂 3.10）   真机 USB 腕部相机
                                                   （/dev/soarm101-camera，udev 绑定）
```

## 1. 目录结构

```
src/real/
├── README.md                       # 总览（很短）
├── bring_up/                       # ROS 2 包 real_bring_up
│   ├── package.xml / CMakeLists.txt
│   ├── launch/bring_up.launch.py   # 唯一 Python 启动文件（仿真[无相机]+真机 follower+相机+RViz）
│   ├── config/follower_calibration.yaml  # follower 标定（来自 2026-12-15 端点标定）
│   ├── config/so101_real.rviz      # RViz 配置：仿真 follower + Real Wrist Camera(/real_camera)
│   ├── docs/CALIBRATION.md         # follower 标定推导、验证/重标定步骤、风险
│   ├── docs/CAMERA.md              # 真机相机替换仿真腕部相机：udev、节点、RViz、验证
│   ├── docs/IK.md                  # 逆运动学：base_link、5DOF、/ik/solve、/ik_target、参数与验证
│   ├── udev/99-soarm101-camera.rules # 相机 udev 规则：/dev/soarm101-camera
│   ├── udev/README-camera-binding.md # 相机绑定/验证/排查详细说明
│   ├── scripts/setup_camera_udev.sh  # 相机 udev 规则安装脚本（sudo，幂等，--dry-run）
│   ├── src/
│   │   ├── follower_bridge.cpp     # follower 控制节点（C++）
│   │   ├── follower_bus.cpp        # STS3215 串口读写（C++，写白名单）
│   │   ├── follower_calibration.cpp# follower 角度↔计数换算（C++）
│   │   ├── real_camera.cpp         # 真机 USB 相机节点（C++/OpenCV V4L2）
│   │   ├── ik_solver.cpp           # KDL + Eigen 阻尼最小二乘 IK（C++）
│   │   └── ik_node.cpp             # IK 节点：/ik/solve + /ik_target -> /joint_commands
│   ├── srv/SolveIK.srv             # IK 求解服务接口
│   ├── include/real_bring_up/*.hpp
│   └── test/
│       ├── test_follower_bus.cpp        # GTest + PTY 模拟总线
│       ├── test_follower_calibration.cpp# GTest 标定映射
│       ├── test_ik_solver.cpp           # GTest IK（FK/位置/pose/限位/失败/非法输入）
│       └── fixtures/                    # 期望目标计数 fixture + schema（供测试）
└── test/                           # 独立 E2E 验证（Python 测试脚本 + PTY 舵机模拟器）
    ├── README.md
    ├── verify_e2e.py / sts3215_emulator.py / ...
```

除 Python 启动文件外，生产代码全部为 C++（`follower_bridge`、`follower_bus`、
`follower_calibration`、`real_camera`、`ik_solver`/`ik_node`）；`src/real/test/` 是
硬件无关的测试工具（Python 仅用于独立 PTY 模拟器、相机 mock 图和 E2E 驱动，不属于运行时节点）。

## 2. 依赖与前提

- ROS 2 Humble + Gazebo Classic 11 + `gazebo_ros`（与 `src/simulation` 相同）。
- 先构建/安装仿真包 `bring_up`（本包 launch 通过 `IncludeLaunchDescription`
  复用它，不修改它）。
- 真机 follower：6 个 STS3215，ID 1–6，**原厂 3.x 固件**（本机为 3.10），
  1,000,000 baud，CH343 适配器，udev 稳定名 `/dev/soarm101-follower`
  （当前 udev 规则按芯片序列号绑定；不要写死 `/dev/ttyACM*`，插拔后编号会变）。
- follower 必须已完成与 `config/follower_calibration.yaml` 对应的端点标定：
  零位 2048、EEPROM `positionCorrection` 与 `expected_position_corrections` 一致、
  限位有效、无保护报警。`follower_bridge` 启动预检会检查并**拒绝在标定不匹配时运动**。
- 真机 follower 与仿真 follower 的 URDF 使用同一套 “new calibration” 零位/行程
  （`simulation/robot/so101_new_calib_camera.urdf`）。
- 真机腕部相机：USB UVC 相机（本机为 Sonix `USB2.0_CAM1`，`05a3:9230`），
  udev 稳定名 `/dev/soarm101-camera`（安装方法见第 4.2 节；不装也可用
  `camera_device:=/dev/video0` 临时指定）。相机只能被一个进程占用：启动前关闭
  本地 UI 的相机预览/标定。
- 本包的 C++ 节点需要 `rclcpp`、`sensor_msgs`、`std_msgs`、OpenCV 4（`libopencv-dev`，
  相机节点使用其 V4L2 采集/解码）；测试需要 `ament_cmake_gtest`；运行需要
  `bring_up`（仿真）提供 Gazebo/机器人描述，`rviz2` 由本包 launch 启动。

## 3. 构建

在 `paper_ws` 根目录：

```bash
source /opt/ros/humble/setup.bash
colcon build --symlink-install --packages-select bring_up real_bring_up
source install/setup.bash
```

若 `bring_up` 已安装，只需 `colcon build --symlink-install --packages-select real_bring_up`。
修改 `config/`、`launch/` 或 `src/` 后重新构建（`--symlink-install` 下源文件改动
通常立即生效，但新增/删除文件或改 CMake 必须重编）。

## 4. 运行

首次使用真机相机前，先在宿主机安装一次 udev 规则（本开发会话无法写 `/etc`，
必须由你在主机执行；不装规则也可用 `camera_device:=/dev/video0` 临时指定）：

```bash
cd /home/nepenthe/zmf/Paper/paper_ws/src/real/bring_up
sudo bash scripts/setup_camera_udev.sh     # 安装 99-soarm101-camera.rules + 验证
ls -l /dev/soarm101-camera                 # 应指向 /dev/video0 等采集节点
```

```bash
# 默认：Gazebo + 仿真 follower + 真机 follower 跟随 + 真机腕部相机画面（RViz2）
ros2 launch real_bring_up bring_up.launch.py

# 无相机硬件时验证相机/ RViz 画面链路（测试模式：循环发布一张图片，不打开相机）
ros2 launch real_bring_up bring_up.launch.py camera_mock_image:=/abs/path/mock.jpg

# 相机临时用实际设备节点（未装 udev 规则时）
ros2 launch real_bring_up bring_up.launch.py camera_device:=/dev/video0

# 打开 Gazebo GUI（默认关闭 gzclient；rviz 默认打开）
ros2 launch real_bring_up bring_up.launch.py gzclient:=true

# 无显示环境（只跑仿真+真机桥接，不启 RViz）
ros2 launch real_bring_up bring_up.launch.py rviz:=false

# 指定串口 / 降低速度（首次上真机建议先低速）
ros2 launch real_bring_up bring_up.launch.py \
    follower_port:=/dev/soarm101-follower follower_max_speed:=600

# 只检查启动参数（不启动进程）
ros2 launch real_bring_up bring_up.launch.py --show-args
```

启动后会发生什么：

1. 现有仿真包启动 `gzserver`、生成仿真 follower、启动 `robot_state_publisher`
   （不再启动仿真自己的 RViz）。传给仿真包的 URDF 已由本 launch 去掉
   `wrist_camera` 传感器块（临时文件 `/tmp/so101_no_wrist_camera_<pid>.urdf`），
   因此不会出现 `/wrist_camera/image_raw`、`/wrist_camera/camera_info`；
   仿真手腕相机安装座/外壳网格与 TF 仍在模型中。仿真包本身未修改。
2. 本包启动自己的 RViz2（`config/so101_real.rviz`，固定帧 `world`，显示仿真
   follower 和 “Real Wrist Camera” 面板）。
3. `real_camera` 打开 `/dev/soarm101-camera`（或 `camera_device` 指定的设备），
   发布 `/real_camera/image_raw`（rgb8）与 `/real_camera/camera_info`。设备缺失/
   被占用时每 `reconnect_interval_s` 秒重试并打印原因，不阻塞仿真/follower。
4. `follower_bridge` 打开 `/dev/soarm101-follower`，做只读预检（固件、模式、缩放、
   限位、`positionCorrection`、保护状态等）。预检失败时**不使能力矩、不运动**，
   每 `reconnect_interval_s` 秒重试，并在日志里给出原因。
5. 预检通过后，桥接节点把 6 个舵机的 `targetPosition` **先设为各自当前读数**，
   再使能（或保持）力矩，让手臂先稳定在原位。**若舵机原本无力矩（手臂会下垂），
   上电使能瞬间手臂可能下坠/抖动——启动前请托住或固定手臂，并确认运动范围内
   无障碍物。**
6. 仿真 follower 第一帧 `/joint_states` 到达后，`follower_bridge` 开始把仿真位姿
   换算成目标计数并写入真机；真机按 `follower_max_speed` / `follower_acceleration`
   平滑追到 RViz2 中的姿态，之后持续跟随。

用 `/joint_commands` 驱动仿真 follower（RViz2 与真机会一起动）：

```bash
ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState \
  "{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], \
    position: [0.35, 0.25, -0.45, 0.30, 0.20, 0.50]}"
```

> `follower_bridge` 跟随的是 `/joint_states`（RViz2 实际渲染的仿真位姿），不是
> `/joint_commands` 目标。仿真插件按速度限幅平滑运动，因此真机跟随的是仿真
> 已经到达的位姿；仿真停下后，真机也稳定到同一姿态。若 `/joint_states` 超过
> `command_timeout_s`（默认 0.5 s）未更新（如 Gazebo 暂停/退出），桥接节点保持
> 最后一个目标不动，并在日志中提示；恢复后继续跟随。

停止：`Ctrl+C` 结束 launch。**桥接节点退出时不会切断力矩**，舵机继续保持在最后
目标；需要释放请断开舵机电源（或使用本地 UI 的急停/断力矩）。急停 = 断电源。

### 4.1 launch 参数

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `rviz` | `true` | 是否启动本包自己的 RViz2（`config/so101_real.rviz`：仿真 follower + Real Wrist Camera）；仿真 include 始终 `rviz:=false` |
| `gzclient` | `false` | 是否启动 Gazebo GUI 客户端（需要可用 OpenGL/X11） |
| `follower_port` | `/dev/soarm101-follower` | 真机 follower 串口（udev 稳定名） |
| `follower_baud` | `1000000` | 串口波特率 |
| `follower_rate_hz` | `50.0` | 控制循环频率（1–100 Hz；受串口总线耗时影响实际约 35–40 Hz） |
| `follower_max_speed` | `2000.0` | 真机关节最大速度（counts/s，换算后写入 `goalVelocity`） |
| `follower_acceleration` | `2000.0` | 最大加速度（counts/s²，换算为 `acceleration` 寄存器） |
| `follower_verify_calibration` | `true` | 预检时是否强制核对 EEPROM `positionCorrection` 与 YAML 一致；不一致直接拒绝运动 |
| `follower_telemetry_rate_hz` | `10.0` | 回读/诊断发布频率（0 关闭） |
| `calibration_file` | `share/real_bring_up/config/follower_calibration.yaml` | follower 标定参数文件 |
| `camera_device` | `/dev/soarm101-camera` | 真机腕部相机 V4L2 设备（udev 稳定名；也可 `/dev/video0` 等） |
| `camera_width` | `640` | 请求相机采集宽度（px） |
| `camera_height` | `480` | 请求相机采集高度（px） |
| `camera_fps` | `30.0` | 请求相机采集/发布帧率（Hz） |
| `camera_frame_id` | `wrist_camera_link` | 相机图像/CameraInfo 的 `frame_id` |
| `camera_transform` | `none` | 画面旋转/镜像：`none`、`rotate_180`、`rotate_90_cw`、`rotate_90_ccw`、`flip_horizontal`、`flip_vertical`、`flip_both` |
| `camera_mock_image` | `""` | **仅测试用**：图片绝对路径，循环发布该图代替真实相机采集 |
| `sim_urdf` | 安装的 `bring_up/robot/so101_new_calib_camera.urdf` | 生成“去手腕相机 sensor”临时 URDF 的源文件（一般不用改） |

说明：`follower_bridge` 与 `real_camera` 都不接收 `use_sim_time`：桥接用 wall-clock
定时器做硬件 I/O，回读 `/real_follower/*` 与相机 `/real_camera/*` 用系统时间戳；
它们都只读取仿真 `/joint_states` 或发布自己的话题。仿真包各节点与我们的 RViz2 仍使用
仿真时间，因此 RViz2 时间轴不受影响。

### 4.2 真机相机：关闭仿真腕部相机并替换 RViz 画面

完整说明见 [`docs/CAMERA.md`](docs/CAMERA.md)，udev 细节见
[`udev/README-camera-binding.md`](udev/README-camera-binding.md)。要点：

- **udev 绑定**：相机是 USB `05a3:9230`（Sonix `USB2.0_CAM1`，序列号
  `USB2.0_CAM1`），采集节点为 `/dev/video0`（`index=0`），metadata 节点 `/dev/video1`
  不绑定。规则 `udev/99-soarm101-camera.rules` 把它固定为
  `/dev/soarm101-camera`（`MODE=0666`、`GROUP=video`）；脚本
  `scripts/setup_camera_udev.sh` 负责安装（需 `sudo`，本会话未执行；规则匹配已用
  `udevadm test` 验证）。现有串口规则 `/etc/udev/rules.d/99-soarm101.rules` 不动。
  序列号 `USB2.0_CAM1` 是通用串号：同机接第二台同型号相机时改用规则里注释的
  USB 端口备选规则；只接一台时主规则最方便。
- **关闭仿真相机**：launch 从安装的仿真 URDF 中删除唯一包含
  `<sensor name="wrist_camera" type="camera">` 的 `<gazebo reference="wrist_camera_link">`
  块（保留材质、`preserveFixedJoint`、相机安装座与相机外壳网格/TF），生成临时 URDF
  传给仿真 include。找不到唯一块时 launch 报错退出。仿真包自身 launch 不受影响。
- **真机画面**：C++ `real_camera` 用 OpenCV V4L2 采集（请求 MJPG 640×480@30fps，
  不支持时自动回退），发布 `/real_camera/image_raw`（`rgb8`）和
  `/real_camera/camera_info`（未标定，K/D=0），`frame_id` 默认 `wrist_camera_link`。
  画面倒置/镜像可用 `camera_transform` 调整。节点不发布 TF、不使用仿真时间；
  设备缺失/读帧失败时自动重试。
- **RViz 替换**：`config/so101_real.rviz` 中左下角面板改名为 “Real Wrist Camera”，
  Image 话题为 `/real_camera/image_raw`；`/wrist_camera/*` 不再存在。
- **只关闭相机传感器/画面**：仿真手腕相机的安装座/外壳网格仍在 URDF 与 RViz 模型中
  （`wrist_camera_link`、`wrist_camera_mount_link`）；如希望连网格也隐藏，可在
  `config/so101_real.rviz` 的 RobotModel Links 里把这两个 link 的 `Value` 设为 `false`。

## 5. 话题与服务

| 话题 | 类型 | 方向 | 说明 |
| --- | --- | --- | --- |
| `/joint_commands` | `sensor_msgs/msg/JointState` | 仿真插件订阅 | 仿真 follower 目标角（弧度） |
| `/joint_states` | `sensor_msgs/msg/JointState` | 仿真插件发布（50 Hz） | 仿真 follower 当前位姿，RViz2 显示；**本节点订阅它** |
| `/real_follower/joint_states` | `sensor_msgs/msg/JointState` | 本节点发布（默认 10 Hz） | 真机回读位置换算的 URDF 关节角（系统时间戳） |
| `/real_follower/servo_counts` | `std_msgs/msg/Int32MultiArray` | 本节点发布（10 Hz） | 真机 `presentPosition` 原始计数（顺序 ID 1–6） |
| `/real_follower/target_counts` | `std_msgs/msg/Int32MultiArray` | 本节点发布（每次成功写入） | 下发给真机的目标计数（已限幅/取整） |
| `/real_camera/image_raw` | `sensor_msgs/msg/Image` | `real_camera` 发布（约 30 Hz） | 真机腕部相机画面（`rgb8`，默认 640×480；RViz “Real Wrist Camera” 显示） |
| `/real_camera/camera_info` | `sensor_msgs/msg/CameraInfo` | `real_camera` 发布 | 相机信息（未标定 K/D=0；`frame_id=wrist_camera_link`） |

IK 相关接口（`ik_node`，详见 `docs/IK.md`）：

| 接口 | 类型 | 说明 |
| --- | --- | --- |
| `/ik/solve` | `real_bring_up/srv/SolveIK` | 纯 IK 求解（目标 `base_link` 下，可带 seed / mode），不运动 |
| `/ik_target` | `geometry_msgs/msg/PoseStamped` | 求解并平滑执行；默认 `task_mode=position`（XYZ） |

服务沿用仿真包：`/spawn_entity`、`/reset_simulation`、`/pause_physics` 等。
`follower_bridge` 与 `real_camera` 不发布 `/joint_states`、`/tf`、`/robot_description`，
不会干扰仿真的 TF/机器人描述。通过本包 launch 启动时，仿真腕部相机被禁用，
`/wrist_camera/image_raw`、`/wrist_camera/camera_info` **不会出现**；直接运行仿真包
自身 launch 时仍存在。

## 5.1 逆运动学（IK）快速说明

`ik_node` 默认随本 launch 启动，使用 KDL + Eigen 阻尼最小二乘，KDL 链固定为
**`base_link` → `gripper_frame_link`**（5 个臂关节；`gripper` 不参与），目标位姿统一在
**`base_link`** 下，不接受 `world` / Gazebo 摆放偏移。节点空闲等待目标，不会自行运动。

**5DOF 限制**：SO-101 只有 5 个臂关节，任意 6D 位姿一般不可达。默认 `ik_task_mode:=position`
只解 XYZ（姿态忽略但仍报告残差）；`ik_task_mode:=pose`（或服务 `mode: 'pose'`）按位置+姿态
加权 6D 求解，只有位置/姿态都达到容差才成功，否则返回失败且**不发送关节目标**。

最常用命令（目标点/四元数来自一组已知关节角 `[0.35, 0.25, -0.45, 0.30, 0.20]` 的 FK）：

```bash
# 只求解，不运动
ros2 service call /ik/solve real_bring_up/srv/SolveIK "{target: {header: {frame_id: 'base_link'}, pose: {position: {x: 0.389817634, y: -0.129802769, z: 0.227006501}, orientation: {x: 0.073542516, y: 0.737905223, z: -0.166404467, w: 0.649920714}}}, seed: [], mode: 'pose'}"

# 让机械臂运动到该位置（默认 position 模式；要同时匹配姿态请用 ik_task_mode:=pose 启动）
ros2 topic pub --once /ik_target geometry_msgs/msg/PoseStamped "{header: {frame_id: 'base_link'}, pose: {position: {x: 0.389817634, y: -0.129802769, z: 0.227006501}, orientation: {x: 0.073542516, y: 0.737905223, z: -0.166404467, w: 0.649920714}}}"
```

- 执行：以当前 `/joint_states` 为初值求解，五次多项式从当前臂关节插值到解，按
  `ik_max_joint_speed`（默认 0.4 rad/s）限速发布到 `/joint_commands`；只写 5 个臂关节，
  不改夹爪；真机仍由 `follower_bridge` 跟随仿真 `/joint_states`。
- 失败/非法目标（不可达、frame 不是 `base_link`、四元数无效）只打印原因，不改 `/joint_commands`。
- 轨迹发布不会做碰撞检查/避障/笛卡尔直线规划（当前仅单目标点到点）；这些属后续规划层。
- launch 参数：`ik`（true）、`ik_task_mode`（position）、`ik_max_joint_speed`（0.4）、
  `ik_command_rate_hz`（50.0）。节点参数、接口字段、示例与验证见 `docs/IK.md`。

---

## 6. 标定与“位姿一模一样”

`config/follower_calibration.yaml` 来自 **2026-12-15 真机 follower 端点标定**
（`so-arm101-control/calibrations/endpoint-follower-2026-12-15T05-50-39.318Z.json`）：

```
target_count_i = 2048 + sign_i * angle_i * counts_per_radian_i
```

- `signs = [1.0, 1.0, 1.0, 1.0, 1.0, 1.0]`（**2026-12-15 22:18 实机方向检查：M2 肩抬升、M3 肘弯曲此前用 `-1` 时与 RViz 反向，已改为 +1；端点标定推导的符号不可靠**）
- `counts_per_radian = [708.384986405, 677.522302373, 655.621301775, 693.581655670, 689.518107236, 772.971821427]`
  来自各关节实测端点行程/URDF 行程（不用 JSON 里四舍五入的 `scale`）
- EEPROM `positionCorrection = [-1563, -1285, 943, -1965, -434, -2027]`
  （桥接读取 0x1F 时按固件 factory position-offset 编码解码后核对）
- 仿真/真机限位一致：实际下发时再按舵机 EEPROM `minAngleLimit/maxAngleLimit` 限幅；
  在行程最两端，真机会比仿真最多差约 10 counts（≤0.9°），这是安全余量。

**重要风险（必须在真机上确认方向）**：2026-12-15 22:18 的实机单关节检查发现
**M2/M3 在原 `-1` 符号下与 RViz 转向相反**，已修正为 `+1`（现六关节全部 `+1`，
与上游 SO-101 默认映射“计数增大→URDF 角度增大”一致）。M1/M4/M5 仍为默认 `+1`，
未逐关节重新核对；首次上真机请用低速、小角度分别动每个关节，确认真机与 RViz2
运动方向一致；若某关节反向，只把 `signs` 对应项改为 `-1.0`（详见
[`docs/CALIBRATION.md`](docs/CALIBRATION.md)）。端点标定推导出的方向符号（M2/M3 为 −）
已被实机证明不可靠，不要从 endpoint JSON 复制 `sign`。

**零位/比例仍需核实**：端点标定的零位来自“机械端点中点”，比例来自“端点跨度/URDF 行程”；
当前 `counts_per_radian`（655.6–773.0）与舵机标称 `4096/(2π)=651.8986` 有 0.6%–18.6% 偏差。
若修正方向后真机仍存在零位偏移、幅度按比例偏大或在大角度时明显超转，应按
`docs/CALIBRATION.md` 用标准参考姿态（= 仿真全零）重新确认零位，并用标称 4096 counts/rev
（或独立实测值）替换比例；EEPROM 限位另作安全夹紧。若重新做过端点标定
（`positionCorrection`/限位改变），必须同步更新 YAML 的 `expected_position_corrections`，
否则预检会拒绝运动。

详细推导、端点表、方向检查步骤、重标定流程见 [`docs/CALIBRATION.md`](docs/CALIBRATION.md)。

## 7. 安全设计（请先读）

- **只写 RAM 控制寄存器**：`follower_bus` 的写操作硬编码白名单：
  - `torqueEnable`（0x28，单字节，单独 WRITE 并要求状态应答）；
  - `0x29..0x2F` 7 字节运动块（`acceleration, targetPosition, goalPWM=0, goalVelocity`，SYNC_WRITE）。
  - **任何 EEPROM/设置寄存器（限位、`positionCorrection`、PID、ID、波特率、
    lock 等）都不能通过本包写入**；`sync_write`/`write_u8` 对白名单外地址直接拒绝，
    不发送任何字节（GTest 覆盖）。
- **启动预检**：固件必须为原厂 3.x；`responseStatusLevel=1`、`operationMode=0`、
  `positionScalingDivisor` 为 0/1、`servoStatus=0`、限位有效、`maximumVelocity≠0`；
  `verify_calibration=true` 时 `positionCorrection` 必须与 YAML 一致；不通过则
  不使能力矩、不运动，循环重试并打印原因。
- **不主动断开已有保持力矩**：若舵机原本已使能，启动/重连都不会先断力矩；先把
  `targetPosition` 设为当前读数，再使能无力矩的舵机，避免上电跳变。
- **退出保持**：正常退出/ `Ctrl+C` 不断力矩，舵机保持最后目标；真正急停请断电源。
  通信失败/报警时也是“保持最后目标”，并尝试重连。
- **不要同时运行其它串口程序**：本地 UI（`robonine-local-ui`）遥操作、官方 CLI、
  串口助手等会与 `follower_bridge` 抢占同一条 follower 总线；启动本 launch 前先关闭
  它们。
- **首次运行**：托住/固定手臂，清空运动范围，先 `follower_max_speed:=600` 或更低，
  先让仿真处于零位，再逐步用 `/joint_commands` 小幅运动。
- 本包不读取 leader 臂，也不占用 leader 串口。
- 相机只能由一个进程打开：启动前关闭本地 UI 的相机预览/标定/拍照（以及其它相机程序），
  否则 `real_camera` 会报设备忙并重试；相机节点只读采集，不控制机械臂或舵机。

## 8. 上真机快速验证步骤

0. 相机：关闭本地 UI 相机；安装一次 udev 规则（`sudo bash scripts/setup_camera_udev.sh`），
   确认 `/dev/soarm101-camera` 存在；首次运行建议先用 `camera_mock_image` 验证 RViz
   画面，再切到真机相机。
1. 关闭本地 UI/其它串口程序；确认 follower 供电、USB 已接、`/dev/soarm101-follower`
   存在且可读写；托住手臂。
2. 构建并 `source install/setup.bash`；运行 `ros2 launch real_bring_up bring_up.launch.py follower_max_speed:=600`。
3. 看日志应依次出现：`[real_camera] opened /dev/soarm101-camera ...`（或 mock/重试提示）、
   `PING discovery OK`、`preflight:`（固件 3.10、limits、corr、`goalVelReg` 等）、
   `EEPROM positionCorrection matches`、`follower ready`、`received first sim /joint_states`、
   `tracking simulation follower`。`ros2 topic list` 中应只有 `/real_camera/*`，没有
   `/wrist_camera/*`。
4. 真机应平滑移动到零位（与 RViz2 仿真 follower 相同）；RViz 的 “Real Wrist Camera”
   应显示真机画面；确认模型显示正常、相机画面方向正确（倒置则加 `camera_transform:=rotate_180`）。
5. 用 `/joint_commands` 小角度测试每个关节（例如逐关节 ±0.1 rad），确认真机与
   RViz2 同向、同姿态；异常立即断电源。
6. 方向确认后，再逐步增大角度并测量/目视比对；调高 `follower_max_speed`（默认 2000）。
7. 可用 `ros2 topic echo /real_follower/joint_states` 与 `/joint_states` 对比，或
   `ros2 topic hz /real_follower/joint_states` 查看回读频率。回读与仿真角之差应
   不超过标定/取整误差（约 0.001 rad 量级，限幅端除外）。

## 9. 验证状态（本工作环境实际执行）

- 构建：`colcon build` 通过（`-Wall -Wextra -Wpedantic` 无警告）。
- 单元测试（硬件无关）：`test_follower_calibration` 8/8 通过；
  `test_follower_bus` 8/8 通过（PTY 模拟 6 舵机、CH343 延迟/刷新行为、写白名单、
  EEPROM 拒绝、超时/错误/校验和/分片回复）；`test_ik_solver` 10/10 通过
  （链/关节/限位、零位 FK、position/pose 模式多初值、四元数取负、不可达拒绝、
  限位边距、非法参数/URDF/链）。共 26 项 GTest。
- IK 端到端（无 RViz，Gazebo + PTY follower + ik_node）：`/ik/solve` mode=pose 从零位
  求解 11 次迭代（位置误差 8.65e-05 m，姿态误差 1.08e-05 rad，解≈
  `[0.35, 0.24906, -0.44827, 0.2992, 0.2]`）；mode=position 7 次迭代（位置误差
  3.54e-05 m）；不可达目标返回失败且 `positions=[]`；`frame_id=world` 被拒绝；
  `/ik_target`（pose 模式）执行后仿真 follower 到达解，真机 PTY follower present
  counts 到达 `[2296, 2217, 1754, 2256, 2186, 2048]`（夹爪保持 2048，torque 始终 1）；
  发送不可达/world frame 目标后臂保持不动；follower/相机 mock 无回归。
- 端到端（PTY 模拟 follower + 相机 mock 图 + 真实 Gazebo 仿真 + Xvfb/RViz2）：独立验证套件
  `test/verify_e2e.py` 在干净域（ROS_DOMAIN_ID=86）最终运行 **406 项 PASS / 0 FAIL**，覆盖
  build/fixture、bridge-only（ch343 与 immediate 两种适配器）、真实 Gazebo `/joint_commands`
  驱动、全部 8 个 fixture 姿态（目标计数精确一致；回读与仿真在内部姿态差 ≤0.0007 rad，
  限位端 ≤0.016 rad）、初始非零位置 seed 顺序、无 `/joint_states` 不运动、超时保持、
  退出保持、写白名单/无 EEPROM 写审计、RViz 正常显示；以及相机替换：`/real_camera/image_raw`
  （rgb8 640×480，30 Hz，像素与 mock 图一致）、`/real_camera/camera_info`、**`/wrist_camera/*`
  不存在**、临时 URDF 无 `wrist_camera` sensor/plugin 且保留相机 link/TF、`so101_real.rviz`
  只显示 `/real_camera/image_raw`、缺失相机设备时 launch 不崩且重试、udev 规则/脚本检查。
  同一套件随后又从最终 `paper_ws/install`（无 overlay、干净域 87）运行：**406 PASS / 0 FAIL**，
  报告 `.scratch/real-verify/final_cam_paperws/report.json`。详细结果、截图与残余项见
  `src/real/test/README.md`，验证产物在 `.scratch/real-verify/cam_lead_logs/` 与
  `.scratch/real-verify/final_cam_paperws/`（`report.json`、`full_rviz*.png`）以及
  `.scratch/real-gui/final_cam/`（cam3 干净 GUI 截图）。
- 相机 GUI 验证：`cam3`（独立 Xvfb + 干净域）中唯一 RViz2 全程存活、日志 0 ERROR/WARN，
  “Real Wrist Camera” 面板显示 mock 四象限图、Global Status Ok；cam2 因 Xvfb 显示号冲突
  被关闭导致 RViz 退出，属测试环境问题（见 test README）。
- 仿真相机移除方式：仅在 `real_bring_up` launch 中通过临时 URDF 删除 sensor 块；直接运行
  `bring_up` 自身 launch 仍有原仿真相机。`wrist_camera_link` / `wrist_camera_mount_link`
  网格与 TF 保留；如要连网格隐藏可在 RViz 配置里禁用这两个 link。
- 已知非阻塞项：Xvfb+RViz 高负载下曾出现 1–2 次遥测 `SYNC_READ` 超时（1/3，自动恢复、
  未重连）；80 ms 响应超时在模拟器调度抖动下偶尔偏紧，真机 USB/总线时延需在硬件上
  观察。移除仿真腕部相机 sensor 后，`rviz:=false` + 无 X display 的 headless 运行在
  Lead 测试中可成功生成（Gazebo 仍打印 RenderEngine 警告）；GUI 仍需显示（Xvfb 或真实 DISPLAY）。
- 实机方向检查（2026-12-15 22:18）发现 M2/M3 与原 `-1` 符号下与 RViz 反向，已把两关节
  `signs` 修正为 `+1`（现六关节全部 `+1`），fixture/GTest/文档同步更新；M1/M4/M5 方向与
  零位/比例仍需真机确认。
- **未在真实硬件上验证（本开发环境）**：除 2026-12-15 22:18 的真机 M2/M3 方向观察外，
  本会话环境看不到 `/dev/ttyACM*` 与 `/dev/video*`，不能给真机上电/运动或写 `/etc`。
  以上 E2E 结果仍为 PTY 模拟 follower + mock 相机的验证；真机零位/比例（当前端点推导值有
  偏差风险）、M1/M4/M5 方向、速度/加速度手感、真实 V4L2/MJPG 采集、udev 实际安装需按
  第 8 节与 `docs/CAMERA.md` 第 5 节确认。

## 10. 已知限制

- 只支持**原厂 3.x 固件**（本机 3.10）；若 follower 升级到 v9 扩展固件，本包
  会预检失败（v9 遥操作/回放路径不同，需要另行适配）。
- 只支持 **Gazebo Classic 11 + ROS 2 Humble**（与仿真包一致）。
- 真机位置分辨率约 1 count（≈0.0015 rad）；目标整数取整与端点标定带来的误差
  ≤~0.001 rad（0.06°）；行程最两端因 EEPROM 10-count 安全余量，真机最多比仿真
  差约 0.9°。
- M6（夹爪）标定：实测行程 1484 counts 映射到 URDF 夹爪 110° 行程（`counts_per_radian=772.97`，
  而非 651.9），两端对齐、中段按比例缩放；这是当前 follower 标定数据的结果。
- 仿真 `/joint_commands` 若超出 URDF 限位，真机会被限幅，因此不再与 RViz2 完全相同。
- Gazebo/RViz 需要可用的 OpenGL/X11 显示；无显示时用 `rviz:=false`。
- 本包不把真机位置反馈回 `/joint_states` 或 RViz；真机状态见 `/real_follower/*`。
- 真机与仿真 follower 的“位姿相同”依赖同一套标定零点/方向/比例；真机重新标定后
  必须更新 YAML。
- **相机**：本开发会话无 `/dev/video*`，真实 V4L2 采集、实际曝光/对焦、画面方向/
  帧率、热插拔重连未在真机验证；已验证节点逻辑、mock 图像发布（30 Hz、RGB 通道
  正确）、缺失设备重试、RViz 配置和仿真相机确实关闭。`camera_info` 未标定（K/D=0）。
- **udev 规则**：本会话无 root、`/etc` 只读、`/dev` 无 video 节点，规则未实际安装；
  已用 `udevadm test` 验证匹配/权限/链接名，`bash -n` 与 `--dry-run` 通过；请在主机
  执行 `sudo bash scripts/setup_camera_udev.sh` 并确认 `/dev/soarm101-camera`。
- 通过本包 launch 只关闭仿真**相机传感器/画面**，`wrist_camera_link` /
  `wrist_camera_mount_link` 网格与 TF 仍在模型内；仿真包自身 launch 仍保留原相机。
- 同一主机有两台同型号 `USB2.0_CAM1` 相机时默认规则会冲突，需改用 udev 里的端口规则。

## 11. 故障排查

| 现象 | 可能原因 / 处理 |
| --- | --- |
| `cannot open follower bus ... No such file or directory` | 设备名错误/未插好/udev 规则未生效；`ls -l /dev/soarm101-follower`；用 `follower_port:=...` 指定实际端口 |
| 打开报 `Permission denied` | 当前用户无串口权限；用 udev 规则 `MODE=0666`（已有）或加入 `dialout` 组 |
| `PING discovery failed` / 缺 ID | 舵机未上电、总线未接、波特率不是 1 M、ID 不唯一、其它程序占用串口 |
| `preflight failed: EEPROM positionCorrection does not match` | 真机标定与 YAML 不一致（重新标定过/标定未写入）；重做端点标定并更新 YAML，或确认后 `follower_verify_calibration:=false`（不推荐） |
| `firmware 9.x is not supported` | follower 已刷 v9 扩展固件；本包只支持原厂 3.x |
| `servoStatus=0x..` | 舵机保护报警（过流/过压/堵转等）；先断电报错排查，UI 清报警 |
| 真机某关节方向与 RViz 相反 | 该关节 `signs` 需取反；确认后修改 `config/follower_calibration.yaml` 并重启 |
| 启动时手臂下坠/抖动 | 原本无力矩，桥接使能力矩；请托住/固定手臂，降低 `follower_max_speed` |
| 真机不动，日志显示 `no fresh /joint_states` | 仿真未启动/尚未生成、`/joint_commands` 未发、ROS_DOMAIN_ID 不一致；`ros2 topic hz /joint_states` |
| 真机在运动但 RViz 没动 | RViz 固定帧/话题问题或仿真未接收 `/joint_commands`；检查 `/joint_states` 与 RViz |
| 真机比 RViz 慢/追不上 | 提高 `follower_max_speed`（≤ 舵机能力），或降低仿真运动速度；检查是否被 EEPROM 限位夹紧（限位端会 clamp） |
| 退出后真机仍保持力矩 | 设计如此（防下坠）；断电源释放 |
| 日志反复 `camera device /dev/soarm101-camera not found` | udev 规则未安装/未生效；`sudo bash scripts/setup_camera_udev.sh` 后重插相机；或临时 `camera_device:=/dev/video0` |
| 相机 `not readable/writable` / 设备忙 | udev 规则 `MODE 0666` 未生效；或本地 UI 相机预览仍在占用同一个 `/dev/video0`，先关闭它 |
| RViz “Real Wrist Camera” 一直 No Image，但相机节点有画面 | 检查 RViz 配置/话题是否 `/real_camera/image_raw`；确认只有一个 RViz；`ros2 topic hz /real_camera/image_raw`；`camera_mock_image` 是否误设 |
| 画面上下颠倒/镜像 | 加 `camera_transform:=rotate_180`（或 `flip_horizontal`/`flip_vertical` 等） |
| RViz 中仍有 `/wrist_camera` 画面/话题 | 是否用了本包 launch（而不是直接 `ros2 launch bring_up ...`）；是否还有旧 gzserver 占用同一 ROS 域 |
| 相机实际帧率低/花屏 | USB 带宽/线材；关闭其它相机使用者；降低 `camera_fps`；确认不是 Xvfb 慢速渲染 |

## 12. 测试

- IK 求解器 GTest：`test/test_ik_solver.cpp`（10 项，随 `colcon test` 运行）。
- IK 端到端（Gazebo + PTY follower + `ik_node`，独立 ROS 域，`rviz:=false`）：
  `test/verify_ik_e2e.py --mode pose`（或 `--mode position`）。

```bash
# 包内 GTest（无需硬件；需要构建测试：默认 BUILD_TESTING=ON）
colcon test --packages-select real_bring_up --event-handlers console_direct+
colcon test-result --verbose

# 独立 E2E（PTY 模拟 follower + 相机 mock 图 + Gazebo 仿真 + Xvfb/RViz；无硬件）
cd src/real/test
./run_all.sh --with-gui    # 或 ./run_all.sh（不截图）；具体见 test/README.md
```

GTest 也可单独运行：
`./build/real_bring_up/test_follower_calibration`、`./build/real_bring_up/test_follower_bus`。
E2E 的独立验证设计、PTY 模拟器、fixture 对比和结果记录见 `src/real/test/README.md`；
标定 fixture 见 `test/fixtures/README.md`。
