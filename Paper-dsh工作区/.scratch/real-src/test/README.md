# SO-101 真机从动臂镜像验证套件 / Real-follower mirroring verification suite

本目录是**独立验证工具**（只测试，不属于生产代码）。验收目标（用户修正后的需求）：

> **启动 Gazebo 时，真实从动臂（real follower）必须跟随 Gazebo / RViz2 中显示的仿真从动臂姿态。**

数据流 / Data flow:

```
/joint_commands ──► Gazebo libso101_control.so ──► /joint_states (仿真从动臂实际姿态 = RViz2 显示)
                                                          │
                                                          ▼
                                   follower_bridge (URDF 角度 ─► 目标 counts，限幅到 EEPROM 限位)
                                                          │  SYNC_WRITE 0x29..0x2F + WRITE 0x28
                                                          ▼
                                   真实从动臂 6× STS3215 (ID 1..6, /dev/soarm101-follower)
                                                          │  读回 presentPosition
                                                          ▼
                     /real_follower/joint_states, /real_follower/servo_counts, /real_follower/target_counts
```

本套件用**独立的 STS3215 PTY 从动臂仿真器**（`sts3215_emulator.py`，不共享任何生产代码）替代真实从动臂，并用独立的
目标 counts 预言机（从 2026-12-15 follower endpoint 标定数据 + 限位独立推导）核对：

```
target_i = clamp( llround( 2048 + sign_i * angle_i * counts_per_radian_i ), eeprom_min_i, eeprom_max_i )
angle_i  = (reported_i - 2048) / counts_per_radian_i * sign_i
```

标定常量（零位/比例/EEPROM 数据与线上 `endpoint-follower-2026-12-15T05-50-39.318Z.json`、
`limits-follower.json` 对齐；**方向符号 `signs` 以 2026-12-15 22:18 实机方向检查为准：
M2/M3 用端点推导的 `-1` 时与 RViz 反向，已改为 `+1`，全部为 `+1`**）:

| ID | joint | sign | counts_per_radian | EEPROM min..max | positionCorrection (逻辑值) |
| -- | ----- | ---- | ----------------- | --------------- | --------------------------- |
| 1 | shoulder_pan | +1 | 708.384986405 | 698..3398 | -1563 |
| 2 | shoulder_lift | +1 | 677.522302373 | 875..3220 | -1285 |
| 3 | elbow_flex | +1 | 655.621301775 | 950..3146 | 943 |
| 4 | wrist_flex | +1 | 693.581655670 | 908..3188 | -1965 |
| 5 | wrist_roll | +1 | 689.518107236 | 166..3997 | -434 |
| 6 | gripper | +1 | 772.971821427 | 1923..3387 | -2027 |

> 注：EEPROM 中 `positionCorrection` 使用厂商标定编码（`register_encode_position_offset`，见
> `STS32XX-Firmware/firmware/core/registers/registers.c`），逻辑值 `[-1563,-1285,943,-1965,-434,-2027]`
> 对应寄存器原始值 `[0x0E1B, 0x0D05, 0x03AF, 0x0FAD, 0x09B2, 0x0FEB]` = `[3611,3333,2991,4013,2482,4075]`。
> （`0x161B` 之类的 4096+|v| 写法不是本固件的编码，不要使用。）

---

## 1. 目录内容 / Files

| 文件 | 作用 |
| ---- | ---- |
| `verify_e2e.py` | 主验证脚本：5 个场景（build / fixture / bridge-only / gazebo / full），输出 PASS/FAIL 与 JSON 报告 |
| `ros_probe.py` | ROS 2 探针模块（被 `verify_e2e.py` 导入）：订阅全部话题、TF buffer、`ros2 launch/run` 进程组管理 |
| `sts3215_emulator.py` | 独立从动臂 STS3215 PTY 仿真器（完整寄存器镜像、CH343 flush、即时回复两种模式、写入白名单审计、运动快照） |
| `run_all.sh` | 一键入口：source ROS + 工作区 + overlay，调用 `verify_e2e.py` |
| `README.md` | 本文档 |

`ros_probe.py` 是 `verify_e2e.py` 的必需依赖（不是废弃文件）。`fixtures/` 下的期望目标数据属于生产包
`bring_up/test/fixtures/follower_expected_targets.yaml`，本套件在 build/fixture 场景中交叉核对它。

---

## 2. 快速开始 / Quick start

### 2.1 本验证环境（overlay 构建，无真实硬件）

```bash
cd /home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch/real-src/test
./run_all.sh                    # build + fixture + bridge-only(ch343 & immediate) + gazebo
./run_all.sh --with-gui         # 额外运行 full（Xvfb + RViz2 截图）
./run_all.sh --scenario bridge-only
./run_all.sh --scenario gazebo --report /tmp/report.json
```

`run_all.sh` 自动完成：`HOME` 可写回退、`source /opt/ros/humble/setup.bash`、
`source paper_ws/install/setup.bash`（仿真包 `bring_up`）、
`source .scratch/real-ws/install/setup.bash`（`real_bring_up` overlay；若不存在则用 `paper_ws/install`）、
设置隔离的 `ROS_DOMAIN_ID=76`、`GAZEBO_MASTER_URI=http://127.0.0.1:11376`、日志目录
`../real-verify/logs`。可用环境变量覆盖：`PAPER_WS`、`REAL_OVERLAY`、`VERIFY_LOG_DIR`、`ROS_DOMAIN_ID`、
`GAZEBO_MASTER_URI`、`DISPLAY`（`--display` 优先）。

### 2.2 用户主机（`real_bring_up` 正常安装在 `paper_ws/install`）

```bash
source /opt/ros/humble/setup.bash
source <你的工作区>/paper_ws/install/setup.bash
bash <你的工作区>/paper_ws/src/real/test/run_all.sh
```

需要：ROS 2 Humble、Gazebo Classic 11、rviz2、python3 + numpy/pyyaml/Pillow（`build` 场景之外仅 `gazebo` 需要
Gazebo；`full` 需要 Xvfb 或可用 `DISPLAY`）。无硬件时默认全场景均为硬件无关（PTY 仿真器）。

---

## 3. 场景与断言 / Scenarios

| 场景 | 启动方式 | 核心断言 |
| ---- | -------- | -------- |
| `build` | 无 | `real_bring_up` 可执行/launch/YAML/文档已安装；YAML 的 counts_per_radian/reference/corrections 与端点标定数据一致，**signs 与实机修正后的 `[+,+,+,+,+,+]` 一致**；与线上 endpoint/limits JSON 交叉核对（endpoint JSON 的 M2/M3 方向符号作为历史数据保留） |
| `fixture` | 无 | 用本套件自己的预言机重算 `follower_expected_targets.yaml` 全部 8 个 pose（含 URDF 上下限、超限）的 raw/rounded/clamped counts 与 clipped 标志，逐项完全一致；与已安装 YAML 也一致 |
| `bridge-only` | `ros2 run real_bring_up follower_bridge --ros-args --params-file ... -p port:=/dev/pts/N` + 仿真器；由本套件直接发布合成 `/joint_states`（无 Gazebo） | 预检/种子/扭矩顺序；**首个 `/joint_states` 前不运动**；全部 8 个 fixture pose 的写入目标 == fixture `target_counts`（含限幅）；读回 == YAML 映射；CH343 与 immediate 两种适配器模式；写入白名单审计；`/joint_states` 超时后保持；Ctrl+C 后扭矩/目标保持 |
| `gazebo` | `ros2 launch real_bring_up bring_up.launch.py rviz:=false follower_port:=/dev/pts/N`（真实仿真 + `follower_bridge`，Xvfb 下运行 Gazebo OGRE/GLX） | `/joint_commands` → 仿真 `/joint_states` → bridge 写入目标 == 对**最新仿真 `/joint_states`** 施加预言机；`/real_follower/target_counts` == 写入目标；仿真器 target/present == 目标；`/real_follower/servo_counts` == present；`/real_follower/joint_states` == YAML 映射且与仿真姿态误差 ≤0.01 rad（限幅 pose 0.02）；初始非零 present 被正确 seed；首次跟踪只在首个 `/joint_states` 之后；TF 树/时间戳、话题类型、leader 旧话题已消失；写入审计；退出保持扭矩/目标 |
| `full` | 同上但 `rviz:=true`，自有 Xvfb + RViz2 | RViz 进程存活、日志无错误、`/robot_description` 可用、数值跟踪仍成立、初始与 `mock_pose` 两张截图（RViz 显示仿真从动臂跟随移动） |

### 3.1 初始非零位置（seed 测试）

仿真器上电 `presentPosition = [2300,1700,2200,1900,2400,2100]`（刻意 ≠ 2048，且 register `targetPosition` 上电为 0）。
`bridge-only` 与 `gazebo` 都断言：

1. 第一个 `SYNC_WRITE` 的 6 个目标 == 当前 present（seed），且发生在任何 `torqueEnable` WRITE 之前；
2. 随后 6 个 `WRITE 0x28=1` 打开扭矩；
3. **在第一个跟踪目标（非 seed）写入之前，`presentPosition` 从未变化**（仿真器只有在扭矩打开时才会跟随目标，若桥先开扭矩再 seed 会产生 0 跳变，审计会发现）；
4. 在收到首个仿真 `/joint_states` 之前不发送跟踪目标。

### 3.2 写入白名单审计（独立仿真器侧）

仿真器记录每一个解析出的请求帧，套件断言：

- 指令集合 ⊆ `{PING, READ, SYNC_READ, SYNC_WRITE, WRITE}`，所有帧 checksum 有效；
- `WRITE` 仅 `addr=0x28, len=1`（torqueEnable），值只会是 1（从不写 0 关闭扭矩）；
- `SYNC_WRITE` 仅 `addr=0x29, block_len=7, ids=1..6`，布局为官方 `[id1,payload1,id2,payload2,...]`；每个 payload 解码后加速度寄存器 = `20`、目标速度寄存器 = `2000`、goalPWM = `0`（由 launch 参数 `follower_max_speed=2000`、`follower_acceleration=2000`、`configFlags=0x0C` 推出）；
- **无 EEPROM/设置区写入**（任何 `<0x28` 或其它地址的写请求、REG_WRITE/ACTION/BULK_WRITE 都会进入 `violations`，且**不会**被应用）；
- 所有目标 counts 都落在对应舵机 EEPROM `[min,max]` 内（`out_of_range_targets` 为空）；
- CH343 模式下每个请求后都有 `0x00` flush 字节（`flushes == requests`）。

---

## 4. 本环境已验证结果（最终运行）

> **重要：以下验证均在无真实从动臂/无 USB 串口适配器的条件下完成**（PTY 仿真器 + Gazebo + Xvfb/RViz）。
> 真实硬件行为（真实舵机运动方向/零位/跟踪误差/CH343 实际时序）**尚未验证**，见第 5 节。

- 命令：`REAL_OVERLAY=.scratch/real-ws/install ROS_DOMAIN_ID=86 GAZEBO_MASTER_URI=http://127.0.0.1:11386 ./run_all.sh --with-gui`（构建：`.scratch/real-ws/install` overlay；干净 ROS 域）
- 结果：**406 PASS / 0 FAIL / 0 SKIP**（含相机替换后的 build/fixture/bridge-only(ch343+immediate)/gazebo/full/camera-missing 场景）
- 报告：`.scratch/real-verify/cam_lead_logs/report.json`（overlay 干净域 86 复核）；最终又从 `paper_ws/install`（无 overlay、干净域 87）运行同一套件：**406 PASS / 0 FAIL**，报告 `.scratch/real-verify/final_cam_paperws/report.json`，截图同目录 `full_rviz_mock_pose.png`
- 完整控制台/场景日志：`.scratch/real-verify/cam_lead_logs/`（`gazebo_launch.log`、`full_launch.log`、`camera_missing_launch.log` 等）
- RViz 截图（相机替换后）：`.scratch/real-verify/cam_lead_logs/full_rviz.png`、`full_rviz_mock_pose.png`；
  另有 `.scratch/real-gui/final_cam/rviz_real_camera_initial.png`、`rviz_real_camera_moved.png`（cam3 干净 GUI 验证）
- 说明：更早一次复用 `ROS_DOMAIN_ID=76` 的运行在 `gazebo` 场景出现 2 个 `/wrist_camera/*` “只在 `ros2 topic list` 里、0 条消息、打补丁后的 URDF 无 sensor/plugin” 的失败，判定为同域内旧 Gazebo/DDS 发现残留；在干净域（86）复核全绿。复跑建议使用全新 `ROS_DOMAIN_ID` 并确认无遗留 `gzserver`。

关键实测数据（来自 `report.json`）：

| 项目 | 实测 |
| ---- | ---- |
| 目标 counts（真实仿真，`/joint_commands` 驱动） | `all_zeros→[2048]*6`；`mock_pose→[2296,2217,1753,2256,2186,2434]`；`pose_2→[2261,2319,1917,2117,2048,2434]`；`near_travel_extremes→[3350,916,3126,940,250,3200]`，全部与 fixture **精确相等** |
| 目标 counts（含限幅，桥 + 合成 `/joint_states`） | `urdf_upper_limits / past_upper_limits→[3398,3220,3146,3188,3997,3387]`；`urdf_lower_limits / past_lower_limits→[698,875,950,908,166,1923]`，与 fixture 精确相等 |
| `/real_follower/servo_counts` == 仿真器 `presentPosition` | 精确相等（每步） |
| `/real_follower/joint_states` 与仿真 `/joint_states` | 内部 pose ≤ **0.0007 rad**（≈0.5 count 量化）；限幅 pose ≤ **0.016 rad**（限位 margin 10 counts 造成，符合预期） |
| 写入/审计 | `SYNC_WRITE` 全为 `0x29 len7 ids1..6`；`WRITE` 仅 `0x28=1` ×6；`violations=[]`；`out_of_range_targets=[]`；`flushes == requests`；无 EEPROM 写入 |
| 运动寄存器 | 全部 `SYNC_WRITE`：`accel=20, goalVelocity=2000, goalPWM=0`（与 launch 默认 `follower_max_speed=2000`、`follower_acceleration=2000` 一致） |
| 速率 | 仿真 `/joint_states` ≈48.6 Hz；`/real_follower/target_counts` ≈50.0–50.1 Hz；`/real_follower/joint_states` 与 `servo_counts` ≈9.0 Hz（名义 10 Hz，串口阻塞读导致略低）；`/clock` ≈9.8 Hz |
| 时间戳 | 仿真 `/joint_states`、TF 为当前 sim time（与 `/clock` 差 ~17 ms）；`/real_follower/joint_states` 为 wall time（桥不使用 sim time，属设计） |
| 退出保持 | Ctrl+C 后：6 舵机 torque=1、target=最后目标、present=target；全程无 `0x28=0` 写入；日志含 `shutting down: holding last target, torque remains enabled` |
| TF/话题 | 从动臂 TF 树与仿真 URDF 完全一致（parent 与 `/tf`/`/tf_static` 归属正确）；world 只有 `base_link` 一个根；无任何 `leader/*` 帧/话题；`/real_follower/*` 类型为 `sensor_msgs/JointState` / `std_msgs/Int32MultiArray` |
| 预检 | 日志确认 fw 3.10、limits `[698,3398]..[1923,3387]`、`corr=-1563..-2027`（已按 position-offset 编码正确解码）、`flags=0x0C`、`EEPROM positionCorrection matches ...` |
| 遥测警告 | `full` 场景出现 1–2 次瞬态 `telemetry read failed (1/3): SYNC_READ timed out`（[WARN]，随后恢复、未触发重连）；其余场景 0 错误/警告。属高负载（Gazebo+RViz+Xvfb）下 80 ms 超时的残余风险 |

---

## 5. 仍需真实硬件验证 / Needs the physical follower

以下项目**本环境无法验证**，必须在用户主机上用真实从动臂完成：

1. 真实从动臂的实际运动方向与零位（M2/M3 已于 2026-12-15 22:18 实机确认并修正；M1/M4/M5 的默认 `+` 号仍待核对）；
2. 真实舵机的跟踪误差、速度/加速度曲线、回差（backlash）与保持抖动；
3. 真实 CH343 适配器的 flush 时序（3 ms）、USB/调度延迟、`response_timeout_ms=80` 是否足够；
4. 真实 EEPROM 的 `positionCorrection` / 限位 / 固件 3.10 与预检是否一致（`verify_calibration=true`）；
5. `/dev/soarm101-follower` udev 符号链接、供电、1 Mbaud 总线电气可靠性；
6. 真实 GPIO 安全行为：断电释放、异常/过载保护、断电重启后 `targetPosition` 上电默认值（因此必须先 seed 再开扭矩）；
7. 视觉上人眼确认"真机姿态 == RViz2 姿态"（包括方向、幅度、零位、限幅）；2026-12-15 22:18 已确认 M2/M3 方向相反并修正，零位/比例另见第 8 节第 8 条。

### 5.1 硬件冒烟测试步骤 / Hardware smoke test

> 安全第一：真实从动臂会被 `follower_bridge` **上扭矩并运动**。清空工作空间、手放在电源开关附近；
> 先不要运行本地 UI / 端点标定（串口只能有一个占用者，且 UI 会写 EEPROM/力矩）。详见第 7 节。

**准备**

```bash
# 1) 确认只有一个进程占用串口，本地 UI 已断开
ls -l /dev/soarm101-follower          # 应指向 /dev/ttyACMx
# 2) (可选) 记录当前 EEPROM 预检参数作为"未被改写"的对照：记下 UI 中的
#    positionCorrection / minAngleLimit / maxAngleLimit（或先跑一次下面 launch 看 preflight 日志）
source /opt/ros/humble/setup.bash
source <paper_ws>/install/setup.bash
# 3) 确认仿真侧没有遗留 gzserver 占用默认 Gazebo master（建议用独立端口）
export GAZEBO_MASTER_URI=http://127.0.0.1:11376
```

**启动完整栈（仿真 + 真从动臂 + RViz）**

```bash
ros2 launch real_bring_up bring_up.launch.py
# 无显示环境：ros2 launch real_bring_up bring_up.launch.py rviz:=false
# 真机端口不是默认符号链接时：follower_port:=/dev/ttyACM1
```

在启动日志中逐项确认（`follower_bridge` 输出）：

```
[follower_bridge] PING discovery OK on /dev/soarm101-follower: servo IDs [1,2,3,4,5,6]
[follower_bridge] preflight:
  servo ID 1: fw 3.10 limits=[698,3398] corr=-1563 flags=0x0C scale=50 maxVel=65 maxAccel=50 torque=... present=... -> accelReg=20 goalVelReg=2000
  ... (ID 2..6)
[follower_bridge] EEPROM positionCorrection matches the calibration for all 6 servos
[follower_bridge] follower ready: all 6 servos are seeded at their current positions and torque is enabled; waiting for simulation /joint_states to track
[follower_bridge] received first sim /joint_states ...
[follower_bridge] tracking simulation follower: target counts [...]
```

- 若预检报 `EEPROM positionCorrection does not match ...`：**不要**用 `follower_verify_calibration:=false` 绕过；
  说明舵机 EEPROM 的标定与 YAML 不一致，先核对/重做端点标定并更新 YAML（见第 6 节）。
- 若 `limits=[...]` 与上表不同：说明 EEPROM 限位被改过；更新 YAML/重新标定，否则限幅会与真实限位不一致。
- 启动后真实从动臂应**停在当前姿态**（seed = present，无跳变），扭矩已使能并保持。

**驱动仿真并观察真机跟随**

```bash
# 终端 A：发布一个安全的中间姿态（一次只动一个关节更便于核对方向，见 6.1）
ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState \
  "{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: [0.35, 0.25, -0.45, 0.30, 0.20, 0.50]}"

# 终端 B：查看桥的输出
ros2 topic echo /real_follower/target_counts --once   # 期望 [2296, 2217, 1753, 2256, 2186, 2434]
ros2 topic echo /real_follower/servo_counts --once    # 真机读回 present counts（跟随目标后 ≈ target）
ros2 topic echo /real_follower/joint_states --once    # 读回角度
ros2 topic hz /real_follower/joint_states             # ≈9–10 Hz
ros2 topic hz /real_follower/target_counts            # ≈50 Hz
```

- 真机应移动到与 RViz2 中仿真从动臂一致的姿态（`mock_pose`）；`/real_follower/joint_states` 与仿真 `/joint_states`
  的差应接近量化/回差量级（仿真中 ≤0.0007 rad；真机受回差/跟踪误差影响更大，建议以 ≤0.02–0.05 rad + 目视一致为准）。
- 再发 `pose_2`：`[0.3, 0.4, -0.2, 0.1, 0.0, 0.5]` → 期望 target `[2261, 2319, 1917, 2117, 2048, 2434]`。
- 近极限（不碰到桌面的安全姿态）：`[1.837983618, -1.670793708, 1.644241877, -1.597504765, -2.60761825, 1.490351871]`
  → 期望 target `[3350, 916, 3126, 940, 250, 3200]`。
- 极限/超限（仅当机械上安全、周围无碰撞时）：`[1.91986, 1.74533, 1.69, 1.65806, 2.84121, 1.74533]`
  → 期望 target 被 EEPROM 限位钳制为 `[3398, 3220, 3146, 3188, 3997, 3387]`；`[698,875,950,908,166,1923]` 为反向限位。
- 停止：在 launch 终端 `Ctrl+C`。真机**保持最后目标且扭矩保持使能**（不会掉臂）；要释放请**关闭电源**。
- 再次启动后确认预检的 `corr`/`limits` 与之前一致 → 证明运行期间未写 EEPROM（桥只写 RAM：0x28 与 0x29..0x2F）。

**回归检查（仿真侧未被破坏）**

```bash
ros2 topic echo /joint_states --once    # 6 关节，sim time 时间戳
ros2 topic echo /clock --once
ros2 run tf2_ros tf2_echo world moving_jaw_so101_v1_link
```

### 5.2 真机相机冒烟测试（宿主机）

> 本会话没有 `/dev/video*`，`real_camera` 的真实 V4L2/MJPG 采集未验证；以下步骤供宿主机确认。
> 相机为 UVC 设备（Sonix `USB2.0_CAM1`，`05a3:9230`），采集节点 `video0`（index 0），
> metadata 节点 `video1`；udev 把它绑定为 `/dev/soarm101-camera`。

```bash
# 1) 安装 udev 规则（只需一次，root；不会修改现有 99-soarm101.rules）
cd <paper_ws>/src/real/bring_up
bash scripts/setup_camera_udev.sh --dry-run      # 可选预览
sudo bash scripts/setup_camera_udev.sh
ls -l /dev/soarm101-camera                       # 应指向 capture 节点
cat /sys/class/video4linux/$(basename $(readlink -f /dev/soarm101-camera))/index   # 应为 0

# 2) 先用 mock 图验证 RViz 相机面板与仿真相机关闭逻辑（无需相机）
ros2 launch real_bring_up bring_up.launch.py camera_mock_image:=/abs/mock_640x480.jpg

# 3) 关闭本地 UI 相机预览/标定，再用真实相机启动
ros2 launch real_bring_up bring_up.launch.py
# 若未装 udev 规则，可临时指定：camera_device:=/dev/video0
```

检查：日志 `[real_camera] opened /dev/soarm101-camera: ... pixel format 'MJPG' ...`、`first frame published`；
`ros2 topic list` 应只有 `/real_camera/image_raw`、`/real_camera/camera_info`，**没有** `/wrist_camera/*`；
`ros2 topic hz /real_camera/image_raw` 约 30 Hz；RViz “Real Wrist Camera” 显示真机画面；
若画面倒置/镜像，用 `camera_transform:=rotate_180`（或 `rotate_90_cw`/`rotate_90_ccw`/`flip_horizontal`/`flip_vertical`/`flip_both`）；
若设备忙，先关闭本地 UI/其它相机使用者。详见 `bring_up/docs/CAMERA.md` 与 `bring_up/udev/README-camera-binding.md`。

---

## 6. 关节方向 / 零位检查与标定 YAML 修改 / Direction, zero & calibration

所有映射参数在 `paper_ws/src/real/bring_up/config/follower_calibration.yaml`（node 参数 `follower_bridge`）：

```yaml
follower_bridge:
  ros__parameters:
    joint_names: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper]
    signs: [1.0, 1.0, 1.0, 1.0, 1.0, 1.0]   # M2/M3 于 2026-12-15 22:18 按实机方向修正
    counts_per_radian: [708.384986405, 677.522302373, 655.621301775, 693.581655670, 689.518107236, 772.971821427]
    reference_counts: [2048.0, 2048.0, 2048.0, 2048.0, 2048.0, 2048.0]
    reference_angles: [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    expected_position_corrections: [-1563, -1285, 943, -1965, -434, -2027]
```

### 6.1 逐关节方向与零位检查（真机）

1. 先在仿真里让所有关节处于 0（`position: [0,0,0,0,0,0]`），确认真机姿态与 RViz2 的零位一致。
2. 一次只动一个关节，例如：
   ```bash
   # 仅 shoulder_pan +0.20 rad（其余不动）
   ros2 topic pub --once /joint_commands sensor_msgs/msg/JointState \
     "{name: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper], position: [0.20, 0, 0, 0, 0, 0]}"
   ```
   观察真机该关节转动方向与 RViz2 是否一致；用 `+0.20` 与 `-0.20` 各试一次，再对 `shoulder_lift`、`elbow_flex`、
   `wrist_flex`、`wrist_roll`、`gripper`（夹爪开合）重复。
3. **方向相反**：把对应关节的 `signs[i]` 取反（+1 ↔ -1）。仅当该关节"仿真 + 角度 → 真机向另一方向转"时才改；
   注意 **M2/M3 在 2026-12-15 22:18 实机检查中曾表现为与 RViz 反向，已从 `-1` 改为 `+1`**；
   M1/M4/M5 仍为默认 `+`（需目视确认）。端点标定推导的方向符号不可靠，以实机为准。
4. **零位偏差**：若仿真 0 位时真机某关节明显偏转：
   - 首选重新做一次 follower endpoint 标定（本地 UI 的端点标定流程），使 EEPROM `positionCorrection` / 限位更新，然后同步更新
     YAML 的 `expected_position_corrections`、`signs`、`counts_per_radian`（见 docs/CALIBRATION.md）；
   - 仅当不能重标定时，才用 YAML 的 `reference_counts[i] = 2048 + sign_i * (真机在仿真零位时的 reported count - 2048)`
     微调零位（`reference_angles` 保持 0）。改完务必重新运行 `run_all.sh --scenario build,fixture`（fixture 会与 YAML 对比，
     若不更新 fixture 会报不一致；此时应同步更新 `test/fixtures/follower_expected_targets.yaml` 或仅把 fixture 作为历史参考）。
5. **幅度/比例偏差**：命令 `±0.5 rad`，对比真机实际角度与 RViz2。若系统性偏大/偏小，调整 `counts_per_radian[i]`：
   `counts_per_radian = (真机在该关节两端的 reported counts 差) / (URDF 上限 - 下限)`（端点标定已给出上表数值）。
6. **限位**：真机目标被钳制到 EEPROM `minAngleLimit/maxAngleLimit`（启动 preflight 读取，不受 YAML 控制）；若 EEPROM 限位被改，
   需重新标定/更新，桥的预检会打印实际 `limits=[min,max]` 与 fixture 中的 `eeprom_min_counts/eeprom_max_counts` 对照。
7. 修改 YAML 后重新构建/安装（`colcon build --symlink-install --packages-select real_bring_up`；使用 symlink install 时 YAML 直接生效），
   重启 launch；**不要**在运行中改 YAML 期望生效。`verify_calibration:=false` 仅用于调试，绝不能在 EEPROM 与 YAML 不一致时长期使用。

> 映射公式：`target_count = 2048 + sign * angle * counts_per_radian`；`angle = sign * (reported - 2048) / counts_per_radian`。
> `reference_counts/reference_angles` 在 2026-12-15 端点标定后均为 2048 / 0；UI 代码里的 `REF_ANGLES`（M2 1.3、M3 -1.25、M4 -0.05、
> gripper -0.174533）只用于标定时的方向判定，**不是**运行时映射的参考角度，不要填进 `reference_angles`。

---

## 7. 安全注意事项 / Safety

- **真实从动臂是会动的**：`follower_bridge` 启动后给全部 6 个舵机上扭矩（`torqueEnable=1`）并持续发送目标位置。
  运行前清空工作空间、移开桌上杂物/线缆，避免手臂在极限附近撞桌或自碰撞（Gazebo 中 URDF 上下限姿态就因碰撞不可达）。
- **手放在电源开关附近**；异常（异响、抖动、过流/保护、线缆拉扯）立即**切断舵机电源**（不是只看 Ctrl+C）。
- **Ctrl+C / 关闭串口不会释放舵机**：桥故意保持最后目标与扭矩使能（防掉臂）；要释放必须断电。断电后重新上电，
  舵机上电 `targetPosition=0`，因此下一次启动必须先 seed 再开扭矩（本套件已验证该顺序；请勿修改此逻辑）。
- **只读 vs 可写**：本阶段 `real_bring_up` 是**可写**驱动，只允许 RAM 控制/运动寄存器（`0x28` torqueEnable 单字节 WRITE，
  `0x29..0x2F` 7 字节 SYNC_WRITE）。**任何 EEPROM/设置寄存器（位置校正、限位、PID、ID、波特率、lock 等）都不会被写**；
  但请勿同时运行本地 UI / 端点标定 / 其它串口工具，避免串口冲突或 UI 写 EEPROM/力矩。
- 首次上真机建议先 `follower_verify_calibration:=true`（默认），并先用很小的仿真角度步进（如 ±0.1 rad）观察方向；
  确认方向/零位后再运行较大姿态。不要一开始就发极限/超限姿态。**2026-12-15 22:18 实机检查已确认
  M2/M3 方向此前相反，现已修正为 `+1`**；其余方向/零位/比例仍需按第 5 节验证。
- 供电：6 舵机同时运动电流较大，使用稳定电源；USB 线/CH343 牢固；不要在运动中热插拔串口。
- 不要让仿真以 >2.5 rad/s 大步长长时间跑动后再接真机（真机 goalVelocity=2000 counts/s ≈ 2.8 rad/s、accelReg=20=2000 counts/s²，
  大阶跃会滞后/冲击）；建议小步进或平滑轨迹。`command_timeout_s=0.5 s` 内没有仿真 `/joint_states` 时桥保持最后目标。
- 机械安全：夹爪附近不要放手；手臂运动范围内不要有人员/易损物。

---

## 8. 残余风险与限制 / Residual risks & limitations

1. **无真实硬件验证**：所有 PASS 均来自独立 PTY 仿真器 + Gazebo；真机方向/零位/回差/跟踪误差/CH343 真实时序/udev/供电需按第 5 节验证。
2. **仿真器运动模型为 SNAP**：`presentPosition` 在扭矩使能后立即等于最后目标，不代表真实舵机的速度/加速度曲线与回差；真机读回与仿真姿态的差可能大于本环境测得的 0.0007 rad（量化）以及限幅时的 0.016 rad。
3. **CH343 时序仅在 PTY 上模拟**：真实适配器 3 ms flush 延迟、USB 调度、1 Mbaud 总线负载未验证；`full` 场景高负载下出现过 1 次 `SYNC_READ` 80 ms 超时（[WARN]，自动恢复，未重连）。若真机频繁超时，可增大 `response_timeout_ms`（节点参数，默认 80）并观察日志。
4. **Gazebo 无法到达 URDF 极限姿态**：`urdf_upper_limits`/`urdf_lower_limits` 在 Gazebo 中因桌面/自碰撞（物理位置伺服）无法收敛；因此 **限幅逻辑** 通过 `bridge-only`（合成 `/joint_states` 精确输入）与 fixture 验证，`gazebo` 场景只验证可达的 interior/near-extremes 姿态。真机上极限附近能否安全到达取决于实际环境，须人工确认。
5. **时间戳**：仿真 `/joint_states`/TF 用 sim time；`follower_bridge` 是 wall-time 节点（不使用 `use_sim_time`，不发布 TF），`/real_follower/joint_states` 为 wall time。两者**不能直接按时间戳对齐/比较**；桥仅用最新收到的仿真姿态作为目标，不插值 sim time。若 Gazebo 暂停/卡顿 >0.5 s，桥保持最后目标，恢复后跳到当前仿真姿态（由舵机速度/加速度限制平滑）。RViz 只显示仿真从动臂，不显示真机。
6. **遥测频率**：名义 10 Hz，实测约 9.0 Hz（单线程阻塞读串口）；`target_counts` ≈50 Hz；`/clock` ≈9.8 Hz。均满足监控需求。
7. **单线程执行器**：预检/重连/发现阶段会阻塞回调至多约 1 s（期间 `/joint_states` 最新值暂存，之后从最新姿态继续）；串口读写在 50 Hz wall timer 中阻塞执行。未观察到写入失败或丢步。
8. **方向符号与零位/比例**：2026-12-15 22:18 实机单关节检查发现 M2/M3 在原 `-1` 符号下与 RViz 反向，已改为 `+1`（当前全部 `+1`）；M1/M4/M5 仍为默认 `+1`，尚未逐关节目视验证。零位/比例仍来自端点标定（零位=机械端点中点，比例=端点跨度/URDF 行程）；已发现 `counts_per_radian` 与标称 `4096/(2π)=651.8986` 有 0.6%–18.6% 偏差，若实机零位偏或大角度超转，需按 `docs/CALIBRATION.md` 用标准参考姿态 + 标称 4096 counts/rev 重标定。方向确认以实机为准；若发现反向，只改 YAML `signs` 并重跑 fixture/回归。
9. **EEPROM 依赖**：YAML 的 `expected_position_corrections`/`counts_per_radian`/`signs` 依赖 2026-12-15 端点标定仍留在 EEPROM 中；若 EEPROM 被改，预检会失败（默认 `verify_calibration=true`），必须重新标定并更新 YAML。
10. **固件/协议**：假定出厂 3.x 固件（3.10）、`operationMode=0`、`positionScalingDivisor=1`、`responseStatusLevel=1`、`configFlags=0x0C`、`lock=1`、`servoStatus=0`；其它固件/配置被预检拒绝。
11. **白名单小宽松**：`FollowerBus::sync_write` 允许 `0x28..0x2F` 的 SYNC_WRITE（契约只要求 `0x29..0x2F`；`0x28` 由单独 WRITE 使用）。桥实际只发 `0x29`；不含 EEPROM 地址，安全影响低（评审项，`src/follower_bus.cpp:446`）。
12. **Gazebo/RViz 无头**：本套件在自有 Xvfb + 软件 GLX 下运行 Gazebo/RViz；`DISPLAY=:1` 无 GLX 会导致 gzserver OGRE 崩溃，故 `gazebo`/`full` 场景优先自启 Xvfb（可用 `--display` 指定真实显示）。
13. **仿真器初始 `targetPosition=0`**：按 STS3215 控制表上电默认值建模；若真机上电 target 恰为 present，seed 仍是无害的。

- **相机路径**：真实 UVC/V4L2 采集未验证（仅 mock 图）；图像方向/曝光/帧率/热插拔、SELinux/udev 实际安装需真机确认；
  `camera_info` 未标定；OpenCV V4L2 线程在设备异常时 `read()` 可能短暂阻塞退出；同型号多相机需端口规则。
- **仿真相机移除方式**：依赖当前仿真 URDF 中 `wrist_camera` sensor 块的唯一性；launch 在找不到唯一块时
  会报错拒绝启动（避免静默保留仿真相机）；若仿真 URDF 结构变化需同步更新 launch 正则。
- **Xvfb/并发测试**：多个验证/截图进程共用同一 DISPLAY 时会互相影响（例如旧的 Xvfb 被关闭导致 RViz 退出）；
  请为并行测试分配独立 DISPLAY/ROS_DOMAIN_ID/GAZEBO_MASTER_URI。

---

## 9. 独立代码审查记录（针对最终生产文件）

审查对象：`.scratch/real-src/bring_up/{src,include,launch,config,CMakeLists.txt,package.xml}`（构建于
`.scratch/real-ws/install`，与最终 paper_ws 同步后以相同源码为准）。

| 严重度 | 位置 | 发现 | 状态 |
| ------ | ---- | ---- | ---- |
| 低（已修） | `src/follower_bridge.cpp:808` | 预检多行日志用了 `"\\n  "`，日志打印字面 `\n` 而非换行 | 当前源码已改为 `"\n  "`，最终日志确认多行正常 |
| 低（已修） | `src/follower_bridge.cpp` 遥测失败路径 | 失败的遥测读曾不推进 `next_telemetry_`，高负载下会每个控制周期（50 Hz）重试形成风暴 | Lead 已修复；最终 `full` 场景仅 1 次瞬态 `WARN (1/3)` 后恢复，未重连 |
| 低（已修） | `src/follower_bus.cpp` 状态帧解析 | 未限制 status LEN / 未忽略形状不匹配的有效帧（Lead 修复） | 已修，8/8 GTest（Lead 报告 16 GTest 总通过） |
| 低（评审项） | `src/follower_bus.cpp:446` | `sync_write` 白名单条件为 `first >= 0x28 && last <= 0x2F`，因此 SYNC_WRITE 起于 `0x28` 也会被允许；契约是 `0x28` 仅经单字节 WRITE、`0x29..0x2F` 经 SYNC_WRITE。不含 EEPROM，桥实际只发 `0x29`，无安全暴露；如需更严格可改为 `first >= 0x29` | 未改（低风险，建议后续收紧） |
| 信息 | `src/follower_bridge.cpp:686-690,865,1021` | `presentPosition`/`targetPosition` 用 `ReadU16` 而非 sign15 解码；标定域 0..4095 为正数，sign 位不会置位，当前安全（负位置/多圈场景不支持） | 可接受，文档化 |
| 信息 | `src/follower_bridge.cpp` 预检位置校正 | 已实现 `DecodePositionOffset`（约 185-203 行，676-677 行调用），与固件 `register_encode_position_offset` 及仿真器编码一致：`-1563` 读回为 `-1563`，非 raw int16；此前"raw int16"疑虑在最终源码中不存在 | 已验证通过 |
| 信息 | `launch/bring_up.launch.py` | 不提供 `gazebo:=false`；总是包含仿真 launch 并转发 `rviz`/`gzclient`、固定 `use_sim_time:=true`；`follower_bridge` 不传 `use_sim_time`（wall-time）。`GroupAction(scoped=True)` 隔离 include 参数。符合当前契约；无仿真预览需直接 `ros2 run`（本套件 `bridge-only` 即如此做） | 正常 |
| 信息 | `src/follower_bridge.cpp` | 串口 I/O 在 50 Hz wall timer 内阻塞执行（单线程 executor）；预检/发现最多阻塞 ~1 s；连接失败按 `reconnect_interval_s` 重试并保持舵机最后目标。未发现功能缺陷 | 残余风险见第 8 节 |
| 信息 | `config/follower_calibration.yaml` | 与独立 endpoint 推导逐项一致（signs、未取整 counts/rad、ref 2048/0、corrections）；fixture 8 个 pose 与本套件预言机、YAML 三者一致 | 通过 |
| 信息 | `CMakeLists.txt` / `package.xml` | 已从 leader 切换为 follower_bridge/follower_bus/follower_calibration；安装 launch/config/docs 与可执行；测试目标 `test_follower_calibration` 与可选 `test_follower_bus` | 通过（`ros2 pkg prefix`/可执行/资源检查） |

> 本套件自身的 bug 修复记录（非生产代码）：`sts3215_emulator.py` 的 SYNC_WRITE 解析最初误设为
> `[addr,len,payload,id...]`，已按官方 `[addr,len,id1,payload1,id2,payload2,...]` 修正（每舵机独立 target）；
> 状态快照改为 0.25 s 节流 + 截断（避免 50 Hz 重写大 JSON 拖慢仿真器）；present 历史改为每次 SYNC_WRITE 一个原子快照。
> XWD 截图解码已按 Xvfb DirectColor(24bpp 打包于 32-bit 行宽) 修正，`full` 截图正常。

---

## 9.1 相机替换验证（2026-12-15 新增）

**改动**：通过本包 launch 启动时，仿真包 `bring_up` 收到的是一份临时 URDF
（`/tmp/so101_no_wrist_camera_<pid>.urdf`），其中唯一包含 `<sensor name="wrist_camera" type="camera">`
的 `<gazebo reference="wrist_camera_link">` 块被移除（材质、`wrist_camera_link` /
`wrist_camera_mount_link` 网格与 TF、`preserveFixedJoint` 保留；仿真包本身未改）。
`real_camera` 发布 `/real_camera/image_raw`（rgb8）+ `/real_camera/camera_info`，
本包 RViz（`config/so101_real.rviz`）的 Image 面板改为 `/real_camera/image_raw`（“Real Wrist Camera”）。

**本环境已验证（mock 相机图 / PTY follower / Gazebo / Xvfb；无真实相机硬件）**：

- 干净域最终套件：**406 PASS / 0 FAIL / 0 SKIP**（`build + fixture + bridge-only(ch343 & immediate) + gazebo + full + camera-missing`）。
- 话题：`/real_camera/image_raw`、`/real_camera/camera_info` 存在；`/wrist_camera/image_raw`、
  `/wrist_camera/camera_info` **不存在**（`ros2 topic list` 与消息计数双重检查；干净域）。
- 图像：`rgb8`、640×480、step=1920、frame_id=`wrist_camera_link`，约 30.0 Hz；
  像素抽样与 mock 图四象限/中心颜色一致（TL 红、TR 绿、BL 蓝、BR 黄、中心白/黑）；
  `camera_info` 640×480、`plumb_bob`，时间戳与图像一致；相机时间戳为系统时间（wall）。
- 仿真相机确实关闭：spawn_robot/RSP 使用的临时 URDF 无 `sensor wrist_camera`、无
  `gazebo_ros_camera`；`/robot_description` 无传感器/插件；`wrist_camera_link` /
  `wrist_camera_mount_link` 链接与 TF 仍在；gzserver/launch 日志无相机相关错误；
  `/wrist_camera/*` 消息数为 0。
- RViz：本包启动唯一 RViz2（`-d config/so101_real.rviz`），Global Status Ok；Image 面板
  显示 mock 画面；`so101_real.rviz` 不含 `/wrist_camera` 引用、只有一个 Image display；
  GUI 干净运行（cam3）rviz2 全程存活、日志 0 ERROR/WARN；截图见
  `.scratch/real-gui/final_cam/rviz_real_camera_initial.png`、`rviz_real_camera_moved.png`；
  本次 Lead 干净域运行截图见 `.scratch/real-verify/cam_lead_logs/full_rviz*.png`。
- 缺失相机设备场景（`camera_device:=/dev/does-not-exist`，无 mock）：launch 不崩、仿真和
  follower 正常、`real_camera` 进程存活并按间隔打印清晰重试 WARN；`/real_camera/*` 话题
  已 advertise 但无消息；RViz 显示 No Image；`/wrist_camera/*` 不存在。
- 无 X display 的 headless `rviz:=false`（Lead 单独测试，`unset DISPLAY`）：Gazebo 打印
  RenderEngine 警告但仿真成功生成、camera mock 30 Hz、话题仅 `/real_camera/*`（移除了仿真
  腕部相机 sensor 后不再因 GLX/相机导致生成失败）；GUI 仍需显示（Xvfb 或真实 DISPLAY）。
- udev：规则/脚本入包并安装到 share；`bash -n`、`--dry-run` 通过；`udevadm test`（隔离
  namespace）确认主规则只匹配 video0（index 0）并赋 `MODE 0666`/`GROUP video`/`LINK soarm101-camera`，
  不匹配 video1；端口备选规则 `KERNELS=="1-1"` 匹配、负例 `1-2` 不匹配。
  **未执行真实安装**（本会话无 root、`/etc` 只读、无 `/dev/video*`），需宿主机
  `sudo bash scripts/setup_camera_udev.sh`。

**仍需真机验证**：真实 V4L2/MJPG 采集与帧率、实际曝光/对焦、画面方向（必要时
`camera_transform`）、热插拔重连、`/dev/soarm101-camera` udev 实际创建、相机与 follower
同时工作时的 USB 带宽；`camera_info` 未标定（K/D=0）。

**相机相关审查/风险**：
- 已加固：采集线程捕获 `cv::Exception`/`std::exception` 后关闭设备重试（不让异常逃逸
  `std::terminate`）；BGRA/灰度帧先转 BGR 再应用旋转/镜像（之前会跳过变换）；mock 图像
  路径/解码错误在启动时直接报错；设备缺失/无权限/被占用有清晰日志与重试。
- 残余低风险：析构时 join 采集线程；若 UVC `read()` 在设备异常时长期阻塞，Ctrl+C 退出
  可能被延迟（OpenCV V4L2 无读超时属性；必要时断相机/杀进程）；`camera_device` 需可读写
  （udev `MODE=0666` 或同等权限）；同型号第二台相机会与主规则冲突，改用端口规则；
  `camera_info` 未标定。

---

## 9.2 IK 验证（2026-12-15 新增）

**实现**：`ik_node`（C++，KDL + Eigen DLS），链 `base_link → gripper_frame_link`（5 个臂关节），
`/ik/solve`（`real_bring_up/srv/SolveIK`）+ `/ik_target`（`PoseStamped`），默认 `position`
模式、可选 `pose` 模式；详见 `bring_up/docs/IK.md`。默认 launch 会启动 `ik_node`（`ik:=true`）。

- GTest `test_ik_solver` **10/10**：链/关节/限位、零位 FK、position 多初值、pose 多目标、
  四元数取负、不可达、非法输入、限位边距、URDF/链错误。
- 端到端（独立 ROS 域，Gazebo + PTY follower，`ik_task_mode:=pose`，`rviz:=false`）：
  - `/ik/solve` mode=pose 从零位成功（11 次迭代，position_error=8.65e-05 m，
    orientation_error=1.08e-05 rad），解 ≈ `[0.35, 0.24906, -0.44827, 0.2992, 0.2]`；
  - `/ik/solve` mode=position（零四元数）成功（7 次迭代，position_error=3.54e-05 m）；
  - 不可达 `(2,0,0)` 失败且 `positions=[]`；`frame_id=world` 被拒绝；
  - `/ik_target` 执行后仿真 follower 到达解（关节误差 ≤0.001 rad），真机 PTY follower present
    counts 到 `[2296, 2217, 1754, 2256, 2186, 2048]`（夹爪 2048 未动，torque 全 1）；
  - 发送不可达/world frame 目标各等待 1 s，臂关节保持不变（≤5e-4 rad）。
  - 复跑（独立 ROS 域，自动启动 PTY emulator + 完整 launch，`rviz:=false`；需先
    `source install/setup.bash`，且当前机器无真实硬件也能运行）：
    ```bash
    cd <paper_ws>/src/real/test
    python3 verify_ik_e2e.py --mode pose       # 姿态执行（严格）；--mode position 测默认位置模式
    ```
    脚本会调用 `/ik/solve`（pose/position/不可达/world frame）、发布 `/ik_target`、检查仿真
    follower 到达解、真机 PTY follower 计数与 torque、以及失败目标不改变臂关节。
- 未验证：真机上的 IK 跟踪误差/动力学、笛卡尔路径/避障/多路点（本节点不提供）。

---

## 10. 故障排查 / Troubleshooting

- **`/spawn_entity is not available` / gzserver `X Error ... GLX`**：继承的 `DISPLAY` 没有可用 GLX（本会话 `DISPLAY=:1` 即是）。
  用 `./run_all.sh` 会自动启动自有 Xvfb；手工运行时 `Xvfb :98 -screen 0 1600x1000x24 +extension GLX +render -noreset & export DISPLAY=:98`。
- **`[ERROR] preflight failed: EEPROM positionCorrection does not match ...`**：EEPROM 标定与 YAML 不一致；核对/重做端点标定并更新 YAML；不要在运动测试中用 `verify_calibration:=false` 掩盖。
- **`cannot open follower bus ...`**：检查 udev 链接、线缆、是否被本地 UI 占用；桥会每 `reconnect_interval_s` 重试。
- **`follower_bridge` 启动即退出**：查看 launch 日志中的参数校验信息（如 `ids`/`joint_names`/`rate_hz`/`telemetry_rate_hz` 越界）。
- **仿真 `/joint_states` 停止/超时**：桥在日志中打印 `no fresh /joint_states ... holding last target` 并保持最后目标；检查 Gazebo 是否暂停/卡死。
- **Gazebo 中极限姿态无法到达**：属物理碰撞（不是桥故障）；用 `bridge-only` 的合成输入验证限幅，真机测试选安全姿态。
- **端口/环境冲突**：默认 `ROS_DOMAIN_ID=76`、`GAZEBO_MASTER_URI=127.0.0.1:11376`、自有 Xvfb :97+；如与其它会话冲突可覆盖这些环境变量。
- **报告/日志位置**：`VERIFY_LOG_DIR`（默认 `.scratch/real-verify/logs`），`report.json` 含每项检查的期望/实测值；失败时先看对应 `*_launch.log` / `*_node.log` / `*_emulator.jsonl`。
