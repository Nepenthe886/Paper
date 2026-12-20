# SO-ARM101 本地控制台（Local Console）

> 位置：`paper_ws/src/robonine-local-ui`（本应用） + `paper_ws/src/STS32XX-Firmware`（官方工具链）
> 目标：本地 Web UI 完成 **连接/状态监测、校准电机（零点偏移）、校准机器人（关节范围）、远程控制（主从遥操作）**，功能对标 `lab.robonine.com/tools` 的核心工具。
> 说明：**这是自研 UI**，不是复制 Robonine Lab 平台代码；硬件层复用官方 Apache-2.0 的 `STS32XX-Firmware`（`sts32xx-servo-driver` + `settings`/`teleoperation` CLI）。

## 安全锁（重要）

真实硬件模式**默认只读**：

| 启动方式 | 能力 |
|---|---|
| `./start.sh` | 连接、状态监测、只读发现、备份（只读）。**校准/遥操作默认被拒绝** |
| 页面右上角「解锁运动」 | 运行中临时开启校准（写 EEPROM）与遥操作，带确认弹窗；随时可「锁定」恢复只读 |
| `./start.sh --mock` | 模拟模式：6 个虚拟舵机，可完整演示所有流程，不碰硬件 |

> 不需要任何启动参数：直接 `./start.sh`（会自动结束本应用之前的旧实例），需要写入/运动时在页面上点「解锁运动」即可。
> （`--allow-motion` 启动参数仍保留，供无人值守/二次开发时可选使用。）

**急停**：页面上有「急停」按钮，会立即停止遥操作并尝试断开两个角色的力矩。官方 CLI 的 `Ctrl+C` **不是急停**，真正的急停是断电机电源。

> 注意：真实硬件模式即使只读，**连接串口时也会打开设备并做只读发现（discover）**；这不会使能力矩或运动，但仍属于与硬件的交互。首次使用建议先 `./start.sh`（只读）+ 页面连接 + 查看状态，确认无误后再考虑 `--allow-motion`。

## 启动

```bash
cd /home/nepenthe/zmf/Paper/paper_ws/src/robonine-local-ui
./start.sh --mock        # 先看 UI（无硬件安全演示）
# 或
./start.sh               # 真实硬件 · 只读
```

浏览器打开启动日志里打印的地址（默认 `http://localhost:8231`；手机/平板可用同日志中的局域网地址；无鉴权，仅在可信局域网使用）。

> 端口 8231 被占用时会**自动顺延**（8232、8233…）并在启动日志里打印实际地址；也可 `./start.sh --port 8321` 手动指定。
> 如果之前开过旧服务忘了关，在旧终端按 Ctrl+C，或 `pkill -f "server/index.mjs"`。

## 功能

- **连接**：自动枚举串口（含 `/dev/soarm101-follower`、`/dev/soarm101-leader` 稳定名），分别连接/断开 leader、follower；显示发现到的舵机 ID。
- **状态监测**：6 轴位置（0–4095）、固件版本、电压、温度、舵机状态位、运动标志；500ms 实时刷新。
- **备份**（只读）：把每个舵机的持久设置备份到 `STS32XX-Firmware/tools/settings/backups/servo-<ID>.json`。
- **校准向导**（真实模式需 `--allow-motion`）：
  1. 电机零点：手动摆到可重复参考位姿 → 确认（参考位=2048）
  2. 机器人关节范围：逐关节从一端扫到另一端 → 确认（保存限位，端点内缩 10 counts）
  3. 完成（偏移+限位写入 EEPROM）
  真实模式通过 spawn 官方 `tools/settings/cli.js calibrate` 完成；本 UI 把交互输出/输入代理到页面（日志 + 「确认 / Enter」按钮）。
- **远程控制**：主从遥操作（leader 手动摆动 → follower 跟随）。真实模式自动生成 `tools/teleoperation/controller.local.json` 并 spawn 官方 `tools/teleoperation/cli.js --run`；停止时 SIGINT。
- **急停**：停止遥操作 + 尝试写 `torqueEnable=0` 断开两个角色的力矩。
- **远程访问**：后端监听 `0.0.0.0`，启动日志/「远程控制」页显示局域网访问地址。

## 与官方工具链的关系

- 串口驱动：`STS32XX-Firmware/host/servo-driver`（官方，MIT）——本应用通过 Node 直接 require，不重复实现 Feetech 协议。
- 校准/遥操作：复用官方 CLI，保证行为与官方文档一致。
- 硬件协议/固件：官方 Apache-2.0。本应用不打包/不修改固件。
- 后续可选：接入官方 MIT 插件（`.robo9`）做插件宿主、加载公开 URDF 做 3D WorldView、相机标定等。

## 目录

```
robonine-local-ui/
├── start.sh              # 启动脚本
├── server/index.mjs      # 后端（REST + SSE，无第三方依赖）
└── web/                  # 前端（原生 ESM，无需构建）
    ├── index.html
    ├── app.js
    └── styles.css
```

## API（供二次开发）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/info`、`/api/state` | 服务信息 / 完整状态快照（含 `motionAllowed`、`readonly`） |
| GET | `/api/events` | SSE：`state` / `log` / `job` 事件 |
| GET | `/api/ports` | 串口列表（稳定名优先） |
| POST | `/api/connect` `{role,port}`、`/api/disconnect` `{role}` | 连接管理 |
| POST | `/api/backup` `{role}` | 只读备份（真实模式） |
| POST | `/api/calibrate/start` `{role,ids}` | 校准任务（需 `--allow-motion`） |
| POST | `/api/job/input` `{jobId,text}` | 向官方 CLI 发送输入（如空行=Enter） |
| POST | `/api/job/stop` `{jobId}` | 取消任务 |
| POST | `/api/teleop/start`、`/api/teleop/stop` | 主从遥操作（需 `--allow-motion`） |
| POST | `/api/estop` | 急停 |

## 当前验证状态（2026-12-09 23:00 更新）

- ✅ 模拟模式端到端通过：连接、状态表格、校准两步向导、遥操作（模拟镜像）、备份、急停、SSE 实时推送
- ✅ 安全锁通过：真实模式无 `--allow-motion` 时，`/api/calibrate/start`、`/api/teleop/start` 返回 403 类错误拒绝执行
- ✅ **真实机械臂只读模式验证通过**：follower / leader 各发现 6 个舵机（ID 1–6，原厂固件 3.10），可实时显示位置/电压/温度；校准、遥操作仍被安全锁拒绝（需 `--allow-motion`）
- ⏸ 真实机械臂：**尚未执行任何运动/校准/EEPROM 写入**（等用户明确授权）

> 已修复本机 CH343 适配器的"应答延迟到下一次写"问题（见 `so-arm101-control/README.md`「硬件实测与关键修复」）；UI 后端的连接逻辑已使用该修复。
> 注意：当前 follower 是原厂 3.10 固件，主从遥操作需要 v9 扩展固件；校准（legacy 寄存器）可用。

## URDF 手势校准（2026-12-09 新增）

- **3D 引导**：用 SO-101 官方 URDF（Apache-2.0，TheRobotStudio/SO-ARM100，本地 `web/models/so101/`）展示**唯一一个参考姿态**（与用户现场照片一致）：
  底座竖直、大臂和小臂水平向前伸直、腕部顺直、夹爪闭合。该姿态重力力矩较大（肩部约 0.86 N·m），
  断力矩后请用手托住手臂摆稳再保存。
- **流程**：UI 摆出姿态 → 手动把机械臂摆成一样 → 「读取当前位姿」→ 全部采集后「计算偏移」→ 预览每个电机的 `positionCorrection` → 「写入电机 EEPROM」（需 `--allow-motion`，写入不使电机运动）。
- **算法**：沿用官方校准公式 `positionCorrection_new = wrap(reported_ref + positionCorrection_old) − 2048`；写入走官方 `settings.save`（解锁→写→校验→加锁）；参考零位处应读回 2048。
- **映射假设**：ID 1–6 = shoulder_pan / shoulder_lift / elbow_flex / wrist_flex / wrist_roll / gripper（SO-101 标准）；若拟合残差异常，请先核对接线/ID。
- **保存**：校准记录写 `so-arm101-control/calibrations/<role>-<时间>.json`（gitignored）。

### 手势校准使用步骤（真机）

1. `./start.sh`，然后在页面右上角点「解锁运动」（写 EEPROM 需要；只做采集无需解锁）
2. 浏览器打开 `http://localhost:8231` →「手势校准」标签
3. 选校准臂（follower / leader）→ 在「状态监测」按「急停」断开力矩
4. 依次跟着 3D 模型摆 5 个手势，每摆好一个点「读取当前位姿」：
   - **参考零位**（必须最后用于计算偏移；各关节行程中点 = URDF 零位 = 2048）
   - 抬起大臂 / 肩转+肘弯 / 腕部弯曲+旋转 / 夹爪闭合（用于一致性校验）
5. 只需摆好一次参考姿态并「保存」，然后点「计算偏移」→ 检查表格（原偏移/新偏移）
6. 点「写入电机 EEPROM」→ 输入 `APPLY` 确认（不运动，仅写 `positionCorrection` 并校验读回）
7. 保持参考零位再点一次「读取当前位姿」可验证读回≈2048；校准记录写入 `so-arm101-control/calibrations/`

> 实测（2026-12-09）：真机只读路径已验证——follower 6 个电机可读取现有 `positionCorrection`
> （M1 −1533、M2 −1260、M3 1019、M4 −1960、M5 −416、M6 −2030），说明该臂此前已被标定过；
> 写入我们的手势校准会覆盖这些旧偏移（已有完整备份，可回滚）。
> 比例理论值 ≈ 4096/(2π) ≈ 651.9 计数/rad；若某关节符号为负表示安装方向相反。

## 关节限位标定（官方校准第二步，2026-12-10 新增）

- 新标签页「关节限位」：先「释放力矩」→「开始记录」→ 用手**缓慢**把每个关节（含夹爪/扳机）从一端扫到另一端、端点停顿 →「停止并预览」→（右上角解锁运动）→「写入限位（EEPROM）」。
- 算法与官方 `RangeCapture` 一致：记录 reported 位置的连续行程（跨零点用最短步进），要求行程 ≥64 且不跨编码器边界；写入 `minAngleLimit = min+10`、`maxAngleLimit = max-10`，`settings.save` 解锁→写→读回校验→加锁。
- 校准记录写 `so-arm101-control/calibrations/limits-<role>-<时间>.json`。
- **leader 也要做一遍**（legacy 遥操作需要 leader 的限位做中心/范围映射）。

## Legacy 主从遥操作（原厂固件，2026-12-10 新增）

官方 `teleoperate` 要求 follower 为 v9 扩展固件。本 UI 提供 **legacy 模式**，直接用原厂 3.10 固件实现：

- 启动前：两臂已连接、follower 已完成「偏移 + 限位」标定、leader 力矩已释放（遥操作页有「释放 leader 力矩」按钮）。
- 流程：读 leader `presentPosition` → 关节 1–5 按「位移中心映射」、夹爪按「行程比例映射」→ 限幅到 follower 限位内 → 转成 raw（+positionCorrection）→ 25 Hz `syncWrite` 目标位置（速度 900 step/s 限速）。
- 停止：正常停止会让从臂**保持当前位置**（力矩仍开）；按**急停**立即切断从臂力矩。异常时自动断电。
- 起始位置超出限位、限位无效、主臂力矩未关、使能后保护状态异常都会在启动前/后拒绝并提示。
- 方向映射默认 `direction=1`（与官方默认一致）；如个别关节方向相反，需要再增加反向开关。

---

## 机械臂 Harness 综合页（2026-12-20 新增）

页面顶部标签栏新增 **「机械臂 Harness」**（位于「远程控制」与「日志」之间）。切换进去是一个单页综合界面，包含四块：

| 区域 | 内容 |
|---|---|
| 摄像头画面 | D435 RGB、D435 深度（16UC1 彩色化）、腕部相机；面板可 × 关闭、用「添加画面」加回，选择存 localStorage；MJPEG 流 |
| follower 3D 可视化 | `web/models/so101/follower.urdf`（Three.js `viewer.js`）；每 250ms 用实际关节角刷新，显示实际位姿/关节读数；6 个关节滑块（松开即发 6 关节目标） |
| 手动控制平台 | X/Y/Z(m)、Roll/Pitch/Yaw(°)、夹爪 0–100%、IK 模式（仅位置/位置+姿态）；上/下/左/右/前/后方向键（1/2/5cm）；腕部 M5 左/右转 ±10°；夹爪张开/闭合/按输入开合；连接、解锁/锁定、使能保持/释放、急停、同步当前 |
| 对话 | 与本地 Ollama `qwen3-vl:8b` 多轮对话；可选「附带当前画面」把腕部或 D435 RGB 当前帧随消息发送 |

### 控制链路（不依赖 Gazebo / real_bring_up）

```text
浏览器 Harness 页
  ├─ 3D/状态/方向键/输入 ──► /api/harness/state、/move、/command
  │       └─ server/index.mjs ──► STS32XX 串口（/dev/soarm101-follower）
  │              映射/IK：server/harness_kinematics.mjs（与 real/bring_up 的 C++ IK 数值等价）
  │              标定：../real/bring_up/config/follower_calibration.yaml（cpr/signs/预期 positionCorrection）
  ├─ 相机 ──► /api/harness/camera/<wrist|d435_rgb|d435_depth> ──► server/harness_camera.py
  │            D435 走 ROS 话题 /camera/color/image_raw、/camera/aligned_depth_to_color/image_raw
  │            腕部走 V4L2（/dev/soarm101-camera → /dev/video0）
  └─ 对话 ──► /api/harness/chat ──► Ollama http://127.0.0.1:11434/api/chat（qwen3-vl:8b）
```

- **URDF 与真机映射**：复用 2026-12-15 的 follower 端点标定（`counts_per_radian`、全 +1 方向、零位 2048），`angle=(count-2048)/cpr`，下发前校验 EEPROM `positionCorrection` 与配置一致，并同时夹到 URDF 限位与舵机 EEPROM 限位。
- **IK**：`server/harness_kinematics.mjs` 为 `real/bring_up/src/ik_solver.cpp` 的纯 JS 移植（DLS、位置/姿态模式、限位/步长/容差参数一致）；FK/IK 自测见 `_scratch` 记录。5DOF 下「位置+姿态」仅对可达姿态成功，**默认用「仅位置」**平移；姿态不可达时返回错误且不动作。
- **相机准备**：`./start.sh` 会 source ROS 2/paper_ws 环境；若 `realsense2_camera_node` 未运行则后台启动 `ros2 launch realsense_d435_bringup d435.launch.py`（日志 `logs/realsense_driver.log`；设 `SOARM_NO_D435=1` 可跳过）。腕部相机直接 V4L2，不与 ROS 驱动冲突。
- **对话**：需要 `multimodal_models` 的 Ollama 服务在 `127.0.0.1:11434` 且已有 `qwen3-vl:8b`（见 `../multimodal_models/README.md`）；可用 `SOARM_HARNESS_MODEL` / `SOARM_HARNESS_OLLAMA` 覆盖。模型首次回答约 10–90 秒，页面会显示“模型思考中…”。
- **安全**：默认只读，必须点「解锁运动」+「使能保持」后方向/关节按钮才可用；急停立即断力矩并恢复只读；启动 `follower` 连接/使能前请托住机械臂并清空运动范围。当前串口与旧标签页共用，**不要同时运行 real_bring_up/follower_bridge、官方 CLI 或遥操作**，否则会抢占 `/dev/soarm101-follower`；腕部相机同一时刻只能被一个画面流打开（关闭旧「相机」标签的预览或 Harness 面板即可）。
- **相关文件**：`web/harness.js`（新前端逻辑）、`server/harness_kinematics.mjs`、`server/harness_camera.py`、`server/harness_camera.sh`、`start.sh`（自动启动 D435）、`server/index.mjs` 中 `/api/harness/*` 段。

### 常驻运行（用户级 systemd 服务）

- 已安装用户级服务 `robonine-local-ui`（源文件 `service/robonine-local-ui.service` → `~/.config/systemd/user/robonine-local-ui.service`，`Restart=always`，配合已开启的 linger 可在注销后继续运行）。
- 状态/重启/日志：`systemctl --user status robonine-local-ui`；`./start.sh`（无参数时若服务在运行会自动转为重启该服务，避免双实例）；`journalctl --user -u robonine-local-ui -f`；应用日志仍在 `logs/ui-<日期>.log`。
- 需要 `./start.sh --mock` 或其它启动参数时，请先 `systemctl --user stop robonine-local-ui`。
- 2026-12-20 修复：`web/viewer.js` 的 `_tick` 之前把 urdf-loader 的 `jointValue`（数组，如 `[0.35]`）当标量插值，导致 3D 模型只显示初始姿态、不随真机运动；已改为读取 `jointValue[0]`，刷新页面后 URDF 会随实际关节实时更新。
