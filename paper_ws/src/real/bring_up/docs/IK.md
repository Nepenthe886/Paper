# 逆运动学（IK）使用说明

本页只说明 `ik_node`（C++，KDL + Eigen）及其与现有仿真/真机链路的接口。`ik_node` 默认由
`bring_up.launch.py` 启动（`ik:=true`），在收到目标前完全空闲。

## 1. 运动学与坐标系

- **基坐标系**：`base_link`。目标位姿、FK/Jacobian 全部在 `base_link` 下；`world` **不是**
  IK 基准（仿真 URDF 中 `world -> base_link` 只是 `xyz=0,rpy=0` 的固定挂接；Gazebo 生成模型
  时的 `z=0.42` 摆放偏移不属于运动学）。`/ik/solve` 和 `/ik_target` 只接受
  `header.frame_id` 为 `""` 或 `"base_link"`，其它 frame（包括 `world`）直接拒绝。
- **末端**：`gripper_frame_link`（默认 `tip_link`），KDL 链为
  `base_link -> shoulder_link -> upper_arm_link -> lower_arm_link -> wrist_link -> gripper_link -> gripper_frame_link`。
- **活动关节（5 个，链顺序）**：`shoulder_pan`、`shoulder_lift`、`elbow_flex`、`wrist_flex`、`wrist_roll`；
  `gripper` 不参与 IK，IK 节点只向 `/joint_commands` 写这 5 个关节，**不会改夹爪目标**。
- **5 自由度限制**：SO-101 是 5 个臂关节 + 夹爪，任意 6D 位姿一般不可达：
  - `task_mode:=position`（默认）：3D 位置任务（XYZ），姿态不约束（仍计算并报告姿态残差）；
  - `task_mode:=pose`：位置 + 姿态的加权 6D 任务，只有位置误差 ≤ `position_tolerance` 且姿态误差
    ≤ `orientation_tolerance` 才算成功；否则失败，不输出关节目标、不执行运动。
  - `/ik/solve` 每次请求可用 `mode` 字段覆盖节点默认值 (`position` / `pose`)。

## 2. ROS 2 接口

### 2.1 服务 `/ik/solve`（纯求解，不运动）

类型：`real_bring_up/srv/SolveIK`（`ros2 interface show real_bring_up/srv/SolveIK`）。

请求：

| 字段 | 含义 |
| --- | --- |
| `target` (`geometry_msgs/PoseStamped`) | 目标位姿，`base_link` 下；`mode=position` 时姿态可忽略（零四元数也可） |
| `seed` (`float64[]`) | 可选，5 个臂关节初值（链顺序）；空 = 用当前 `/joint_states` 的臂关节位置 |
| `mode` (`string`) | `position` 或 `pose`；空 = 节点参数 `task_mode` |

响应：

| 字段 | 含义 |
| --- | --- |
| `success` | 是否收敛到容差内 |
| `message` | 结果说明；失败时含残差 |
| `joint_names` | 5 个臂关节名（链顺序） |
| `positions` | 解出的 5 个关节角 [rad]；`success=false` 时为空 |
| `position_error` | 末端位置残差 [m] |
| `orientation_error` | 姿态残差 [rad]（position 模式也报告，但成功判定忽略） |

### 2.2 话题 `/ik_target`（求解 + 平滑执行）

类型：`geometry_msgs/PoseStamped`。每收到一条消息：

1. 校验 `frame_id` 为空或 `base_link`；
2. 以当前 `/joint_states` 的 5 个臂关节为初值，用节点 `task_mode` 求解；
3. 若失败：只打印拒绝原因，**不改变当前 `/joint_commands`**（若已有运动在跑则继续）；
4. 若成功：从当前臂关节到解做五次多项式（quintic）插值，以 `command_rate_hz` 发布到
   `/joint_commands`；时长 = `max(min_move_duration, max|Δq| / max_joint_speed)`；
   只写 5 个臂关节，夹爪保持不动；最后保持目标。

运动过程中收到新的合法目标会从当前实际关节重新规划并覆盖；求解失败的目标不会打断已在执行的运动。
没有 `/joint_states`（仿真未启动）时 `/ik_target` 被忽略；`/ik/solve` 可用显式 `seed` 工作。

## 3. 启动与参数

默认启动（`bring_up.launch.py`）已包含 IK 节点，接口为 `/ik/solve` + `/ik_target`：

```bash
cd /home/nepenthe/zmf/Paper/paper_ws
source /opt/ros/humble/setup.bash
source install/setup.bash
ros2 launch real_bring_up bring_up.launch.py
```

与 IK 相关的 launch 参数：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `ik` | `true` | 是否启动 `ik_node`（`false` 时无 IK 服务/话题） |
| `ik_task_mode` | `position` | `/ik_target` 执行用的模式；`pose` = 6D 加权 |
| `ik_max_joint_speed` | `0.4` | 执行轨迹最大关节速度 [rad/s] |
| `ik_command_rate_hz` | `50.0` | 轨迹发布频率 [Hz] |

节点参数（可直接 `ros2 run real_bring_up ik_node --ros-args -p ...` 或 launch 覆盖）：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `urdf_file` | `bring_up` 安装的 `robot/so101_new_calib_camera.urdf` | 运动学 URDF（只取运动学） |
| `base_link` / `tip_link` | `base_link` / `gripper_frame_link` | KDL 链起止 frame |
| `task_mode` | `position` | `/ik_target` 与 `/ik/solve` 未指定 mode 时的默认 |
| `position_weight` / `orientation_weight` | `1.0` / `1.0` | pose 模式残差权重 |
| `position_tolerance` / `orientation_tolerance` | `1e-4 m` / `1e-3 rad` | 收敛判定 |
| `damping` | `0.05` | DLS 阻尼 λ |
| `max_step` | `0.2` | 单次迭代每关节最大步长 [rad] |
| `joint_limit_margin` | `0.01` | 距 URDF 限位的安全边距 [rad] |
| `max_iterations` | `100` | 最大迭代次数 |
| `max_joint_speed` | `0.4` | 执行轨迹最大关节速度 [rad/s] |
| `min_move_duration` | `0.5` | 最短运动时长 [s] |
| `command_rate_hz` | `50.0` | 轨迹发布频率 [Hz] |
| `joint_states_topic` / `command_topic` / `target_topic` | `/joint_states` / `/joint_commands` / `/ik_target` | 话题名 |

## 4. 示例

目标位姿取自一组已知关节角 `q = [0.35, 0.25, -0.45, 0.30, 0.20]` 的 FK（完整精度）：

```
position    = (0.389817634, -0.129802769, 0.227006501)   # base_link [m]
orientation = (x=0.073542516, y=0.737905223, z=-0.166404467, w=0.649920714)
```

（1）只求解、不运动（当前仿真已在运行，使用当前 `/joint_states` 作初值）：

```bash
ros2 service call /ik/solve real_bring_up/srv/SolveIK "{target: {header: {frame_id: 'base_link'}, pose: {position: {x: 0.389817634, y: -0.129802769, z: 0.227006501}, orientation: {x: 0.073542516, y: 0.737905223, z: -0.166404467, w: 0.649920714}}}, seed: [], mode: 'pose'}"
```

（2）通过 `/ik_target` 让机械臂运动到该位置（默认 `task_mode=position`，只保证 XYZ）：

```bash
ros2 topic pub --once /ik_target geometry_msgs/msg/PoseStamped "{header: {frame_id: 'base_link'}, pose: {position: {x: 0.389817634, y: -0.129802769, z: 0.227006501}, orientation: {x: 0.073542516, y: 0.737905223, z: -0.166404467, w: 0.649920714}}}"
```

（3）若需要同时匹配姿态（目标必须在可达流形上；5DOF 任意 6D 目标可能失败）：

```bash
ros2 launch real_bring_up bring_up.launch.py ik_task_mode:=pose
# 再执行上面的 /ik_target 发布
```

也可以用服务模式 `pose` 验证可达性；不可达时 `success=false`、`positions` 为空、机械臂不动。
成功执行后仿真 follower 的 `/joint_states` 到达解；`follower_bridge` 照常把仿真 follower 镜像到真机，
无需改桥接。

用关节角反查 FK 目标（写入脚本/测试时）可用 `ik_solver.compute_fk(...)`，或查看
`test/test_ik_solver.cpp` 中的示例。

## 5. 算法与安全行为

- **迭代加权阻尼最小二乘**：
  `A = W J, b = W e, Δq = Aᵀ(AAᵀ + λ²I)⁻¹b`；位置误差在 `base_link` 下，姿态误差用
  `log(R_target R_currentᵀ)`（与 KDL Jacobian 角速度行同坐标系）；每步 `max_step` 限幅、
  关节限位裁剪（含 `joint_limit_margin`）。
- **初值**：`/ik_target` 和空 `seed` 的服务调用使用当前 `/joint_states` 臂关节；显式 `seed`
  越界会被裁剪到安全限位内。
- **失败不运动**：残差未达容差时服务返回失败、`/ik_target` 拒绝；不会输出“带大残差”的关节目标。
- **执行限速**：轨迹按 `max_joint_speed` 做五次插值，仿真插件的 2.5 rad/s 限速和真机桥的
  速度/加速度限制仍然生效；默认 0.4 rad/s 较保守。
- **不改夹爪**：IK 只写 5 个臂关节；夹爪目标与夹爪开合时序由其他节点/消息管理。
- **不处理碰撞/避障/路点**：当前仅单目标 IK + 关节空间点到点插值（不是笛卡尔直线规划）；
  这些属于后续运动规划层，不在本节点范围内。
- **真机路径**：`ik_node -> /joint_commands -> Gazebo follower -> /joint_states -> follower_bridge -> 真机`。
  若仿真未启动，`/ik_target` 不执行；此时可用 `/ik/solve` + 显式 `seed` 离线求解。

## 6. 本环境验证结果

- 标定符号：2026-12-15 22:18 实机方向检查发现 M2/M3 与 RViz 反向，已把两关节的
  `signs` 从 `-1` 修正为 `+1`（当前六关节全部 `+1`）；IK 测试中的期望 follower 计数
  已按修正后的方向更新。
- **GTest**（`test/test_ik_solver.cpp`，10 项）：链/关节/限位、零位 FK、位置模式多初值、
  pose 模式多目标（含四元数取负）、不可达拒绝、非法参数/初值/零四元数、限位边距约束、URDF/链错误。
  `colcon test --packages-select real_bring_up` 全部通过。
- **Gazebo + PTY follower 端到端**（`ik_task_mode:=pose`，`rviz:=false`，独立 ROS 域）：
  - `/ik/solve` mode=pose 从零位求解成功（11 次迭代，position_error=8.65e-05 m，
    orientation_error=1.08e-05 rad），解 ≈ `[0.35, 0.24906, -0.44827, 0.2992, 0.2]`；
  - `/ik/solve` mode=position（零四元数）成功（7 次迭代，position_error=3.54e-05 m）；
  - 不可达目标 `(2,0,0)` 返回失败、`positions=[]`；`frame_id=world` 被拒绝；
  - 发布 `/ik_target`（pose 模式）后仿真 follower 在几秒内到达解，真机 PTY follower
    的 present counts 到 `[2296, 2217, 1754, 2256, 2186, 2048]`（与标定目标一致，
    夹爪保持 2048），全程 `torque_enable=1`；
  - 发送不可达目标与 `world` frame 目标各等待 1 s，臂关节保持不动；
  - follower 桥、相机 mock 均正常工作。
- 验证为无真实硬件环境（PTY 模拟 follower、无真实相机），真机方向/标定/动力学跟踪仍需上真机确认；
  仿真与真机的关节零位/方向按现有 follower 标定一致。

## 7. 已知限制与后续

- 5DOF 导致任意 6D 姿态一般不可达；桌面自上而下抓取建议用 `position` 模式或提供可达的 `pose` 目标。
- 只有单目标点到点执行，没有笛卡尔直线/圆弧/多路点/避障；这些需要后续规划层（如 MoveIt 2）。
- 没有自定义 TCP 参数；默认 `gripper_frame_link`，可用 `tip_link` 指定其它 URDF 链末端。
- 没有直接写真机串口：真机仍通过现有 `follower_bridge` 跟随仿真 `/joint_states`；
  IK 节点的求解与执行均不依赖相机、多模态或世界模型。
