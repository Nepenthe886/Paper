# SO-ARM101 真机控制（官方开源工具链）

> 位置：`paper_ws/src/STS32XX-Firmware`（官方仓库，Apache-2.0） + `paper_ws/src/so-arm101-control`（本说明与便捷脚本）
> 官方仓库：https://github.com/roboninecom/STS32XX-Firmware （克隆提交 `c079717`）
> 官方文档本地副本：`STS32XX-Firmware/docs/i18n/zh-CN/`；详细流程见同目录 `RUNBOOK.zh-CN.md`

## 当前安装状态（2026-12-09 已验证）

| 项目 | 状态 |
|---|---|
| 官方工具链 | ✅ 已克隆到 `paper_ws/src/STS32XX-Firmware`（已裁剪文档视频、移除嵌套 `.git`） |
| Node 依赖 `npm ci` | ✅ 完成（22 个包，Node v26.13.0 / npm 11.20.0） |
| 官方单元测试 `npm test` | ✅ **477 项全部通过**（硬件用 mock，不需要接机械臂） |
| flash 工具 Python venv | ✅ `tools/flash/.venv`（Python 3.12 + pyserial 3.5） |
| USB 适配器 | ✅ 两个 CH343 适配器均已识别：`/dev/ttyACM0`=follower（S/N `5C93131397`）、`/dev/ttyACM1`=leader（S/N `5CF7066707`） |
| 串口权限/稳定名 | ✅ **已绑定两个**：`/dev/soarm101-follower -> ttyACM0`、`/dev/soarm101-leader -> ttyACM1`（udev `99-soarm101.rules`，MODE 0666，按芯片序列号绑定） |
| 机械臂总线/电源 | ⚠ follower 与 leader 总线均 **0 个舵机响应**（只读 discover）→ 需给两条臂上电并接好各自的 3-pin 舵机总线 |
| 固件版本 | 未读取（串口未通）。v9 扩展固件 / 原厂 3.10 由 `read-bus.js` 首次读出 |

> 注意：DSH 会话沙箱的 `/dev` 是私有最小挂载，**看不到 `/dev/ttyACM0`**。本目录的脚本请在**你自己的普通终端**里运行。

> 2026-12-09 22:20 实测：follower 绑定生效（`/dev/soarm101-follower -> ttyACM0`，0666），全波特率扫描无舵机响应。
> 2026-12-09 22:29 实测：leader 适配器接入（S/N `5CF7066707`，USB 口 `3-2`），已绑定 `/dev/soarm101-leader -> ttyACM1`；两条总线只读 discover 均为 0 舵机（等待上电/接线）。

## 目录结构

```
paper_ws/src/
├── STS32XX-Firmware/            # 官方工具链（固件 + Node 驱动 + CLI 工具）
│   ├── host/servo-driver/       # Node 串口驱动（统包 SDK，也可 npm pack 单独使用）
│   ├── host/arm-control/        # 共享控制器、重力补偿、profile
│   ├── tools/settings/          # discover / backup / restore / calibrate
│   ├── tools/poses/             # record-poses / replay / replay-legacy
│   ├── tools/teleoperation/     # 主从遥操作
│   ├── tools/flash/             # 固件烧录（Python，需要 venv）
│   ├── tools/diagnostics/       # bus-benchmark / telemetry
│   ├── tools/tuning/            # 自动化 PID 调参
│   ├── tools/simulation/        # MuJoCo 遥测可视化（Python 3.12，可选）
│   ├── firmware/                # STS32XX 固件源码（GD32F130，Apache-2.0）
│   └── docs/i18n/zh-CN/         # 官方中文文档
└── so-arm101-control/           # 本目录
    ├── README.md
    ├── RUNBOOK.zh-CN.md         # 官方流程中文手册（标定/回放/遥操作/烧录/排查）
    └── scripts/
        ├── list-ports.sh        # 查看串口（/dev + sysfs + udev + Node/Python）
        ├── make-udev-rule.sh    # 生成 udev 规则：固定权限 + 稳定设备名
        ├── check-env.sh         # 环境自检（只读）
        ├── first-contact.sh     # 只读总线发现（ID + 报警）
        ├── read-bus.js          # 只读读状态（固件/位置/电压/温度/状态）
        ├── backup-all.sh        # 只读备份全部舵机设置
        ├── record-poses.sh      # 手动示教记录姿态（会断力矩！）
        ├── replay.sh            # 回放姿态（会运动！先预览）
        └── teleop.sh            # 主从遥操作（会运动！先预览）
```

## ⚠ 安全须知（务必先读）

- **急停 = 断电源**：官方 CLI 的 `Ctrl+C` 只是中断，不是急停。手边保持电源开关可断电。
- 首次上电/首次运动前：固定机械臂底座、清空运动范围、确认电源（舵机总线 5V/12V 按套件要求）稳定。
- `record-poses` 会**关闭力矩**（机械臂失去支撑，会掉下来）——必须用手扶住再运行。
- `replay --run` / `teleoperate --run` 会**真实驱动机械臂**——先不带 `--run` 预览。
- 刷固件有变砖/丢校准风险，见「7. 固件」与官方 `tools/flash/README.md`，不要贸然操作。

---

## 0. 串口权限（只需一次）

当前用户不在 `dialout` 组，`/dev/ttyACM0` 权限为 `root:dialout 660`，所以会报权限错误。**任选一种**（在普通终端执行）：

**方案 A（推荐，永久，无需重新登录）**
```bash
sudo tee /etc/udev/rules.d/99-soarm101.rules >/dev/null <<'RULE'
SUBSYSTEM=="tty", ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="55d3", MODE="0666", GROUP="dialout"
RULE
sudo udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=tty
```

**方案 B（临时，重插/重启失效）**
```bash
sudo chmod 666 /dev/ttyACM0
```

**方案 C（加入 dialout 组，需要重新登录）**
```bash
sudo usermod -aG dialout $USER
```

验证：
```bash
ls -l /dev/ttyACM0        # 期望 crw-rw-rw- 或 crw-rw---- + 你在 dialout 组
./scripts/check-env.sh
```

## 1. 接线与上电

1. **断电状态**下接线：USB 适配器接电脑；适配器串口线接主臂/从臂的舵机总线；接好舵机电源（按套件要求，注意正负极）。
2. 确认机械臂固定牢靠、运动范围内无异物、线缆不会被拉扯。
3. 上电，观察舵机是否有异常（抖动/异响/报警）。首次上电建议**不要**立即让程序使能力矩。
4. 检查设备：`ls -l /dev/ttyACM0`（拔插一次确认节点名；不同适配器可能是 `/dev/ttyUSB0`）。

> 单臂（只有一套从臂+一个适配器）：用「5. 首次运动」的 record-poses → replay 流程。
> 主从遥操作需要**两条独立总线**（两套适配器/两块驱动板），见「6. 遥操作」。

## 1.5 查看串口与绑定稳定设备名（推荐）

### 查看串口

在**普通终端**里任选（推荐 `list-ports.sh` 一次看全）：

```bash
cd paper_ws/src/so-arm101-control
./scripts/list-ports.sh                    # 一次性输出：/dev 权限、sysfs、lsusb、稳定链接、Node/Python 视角

ls -l /dev/ttyACM* /dev/ttyUSB*            # 设备节点与权限
lsusb | grep -i 1a86                       # 适配器是否被 USB 识别（CH343 = 1a86:55d3）
ls -l /dev/serial/by-id/                   # 内核按芯片序列号生成的稳定路径（临时方案）
udevadm info -q property -n /dev/ttyACM0 | grep -E 'ID_SERIAL|ID_VENDOR|ID_MODEL|DEVPATH'
dmesg | tail -20                           # 插拔瞬间能看到枚举日志
```

Node 视角（在 `STS32XX-Firmware` 目录下）：
```bash
node -e "require('serialport').SerialPort.list().then(console.log)"
```
Python 视角（flash venv）：
```bash
tools/flash/.venv/bin/python -c "from serial.tools import list_ports; print(list_ports.comports())"
```

本机当前识别结果：`/dev/ttyACM0`，`1a86:55d3`（CH343），`ID_SERIAL=1a86_USB_Single_Serial_5C93131397`，USB 端口 `1-2`；**已绑定稳定名 `/dev/soarm101-follower`**。

> 本会话沙箱的 `/dev` 看不到设备节点（sysfs 能看到），所以脚本要在你自己的普通终端跑。

### 为什么要"绑定"

- Linux 按枚举顺序分配 `ttyACM0/ttyACM1`，**插拔或换 USB 口后会变**，脚本/配置写死 `ttyACM0` 不稳。
- 主从遥操作需要同时区分 **leader / follower** 两条总线。
- 绑定 = 用 udev 规则依据**芯片序列号**（推荐）或**USB 端口**给设备固定权限 + 固定名字（`/dev/soarm101*`）。

### 一键生成规则（脚本只打印命令，不会自动 sudo）

```bash
./scripts/make-udev-rule.sh                                             # 单适配器，默认名 soarm101
./scripts/make-udev-rule.sh --name soarm101-follower --serial 5C93131397
./scripts/make-udev-rule.sh --name soarm101-leader --serial <另一适配器序列号>
```

单适配器生成的规则形如（按序列号绑定，权限 0666，创建 `/dev/soarm101`）：
```
SUBSYSTEM=="tty", ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="55d3", ATTRS{serial}=="5C93131397", MODE="0666", GROUP="dialout", SYMLINK+="soarm101"
```
安装并验证（**普通终端，需要 sudo**）：
```bash
sudo tee /etc/udev/rules.d/99-soarm101.rules >/dev/null <<'RULE'
SUBSYSTEM=="tty", ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="55d3", ATTRS{serial}=="5C93131397", MODE="0666", GROUP="dialout", SYMLINK+="soarm101"
RULE
sudo udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=tty
ls -l /dev/soarm101 /dev/ttyACM*        # /dev/soarm101 -> ttyACM0
```

### 两个适配器（主从遥操作）

逐个插上取序列号（只插一个时读）：
```bash
udevadm info -q property -n /dev/ttyACM0 | grep ID_SERIAL_SHORT
```
在同一个规则文件里写两条：
```
SUBSYSTEM=="tty", ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="55d3", ATTRS{serial}=="<主臂序列号>", MODE="0666", GROUP="dialout", SYMLINK+="soarm101-leader"
SUBSYSTEM=="tty", ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="55d3", ATTRS{serial}=="<从臂序列号>", MODE="0666", GROUP="dialout", SYMLINK+="soarm101-follower"
```

少数适配器没有唯一序列号时，改用 **USB 端口**绑定（代价：换 USB 口失效）：
```
SUBSYSTEM=="tty", KERNELS=="1-2", MODE="0666", GROUP="dialout", SYMLINK+="soarm101-follower"
```
`KERNELS` 取自 `udevadm info -q property -n /dev/ttyACM0 | grep DEVPATH` 中 `usb1/1-2` 的 `1-2`。

### 在软件配置里使用稳定名

绑定成功后就不要再写 `ttyACM0`：

- 遥操作 `tools/teleoperation/controller.local.json`：
  `"leaderPort": "/dev/soarm101-leader"`，`"followerPort": "/dev/soarm101-follower"`
- 姿态回放 `tools/poses/replay.local.json`：`"followerPort": "/dev/soarm101-follower"`
- 手册脚本可直接传端口：`./scripts/first-contact.sh /dev/soarm101`
- 不想配 udev 时，可临时用内核稳定路径：
  `/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C93131397-if00`

### 验证 / 排错

```bash
udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=tty
udevadm info -q property -n /dev/soarm101 | grep -E 'DEVNAME|ID_SERIAL'
udevadm test /sys/class/tty/ttyACM0 2>&1 | grep -i soarm101   # 调试规则
./scripts/check-env.sh                                        # 会显示"稳定设备名"状态
```
规则不生效常见原因：`tee` 时规则行被 shell 吃掉、文件名不是 `*.rules`、写了 `ATTRS{serial}` 但设备没有序列号、改完没 `trigger`、或 `KERNELS` 端口写错。

## 2. 只读检测（不产生运动）

```bash
cd paper_ws/src/so-arm101-control
./scripts/check-env.sh
./scripts/first-contact.sh                 # 自动找 /dev/ttyACM0 或 /dev/ttyUSB*
./scripts/read-bus.js --port /dev/ttyACM0  # 固件/位置/电压/温度/状态
```

官方也自带只读示例（无需写代码）：
```bash
cd STS32XX-Firmware
node host/servo-driver/examples/discover.js /dev/ttyACM0        # ID / 位置 / 电压 / 报警
node host/servo-driver/examples/v9-feedback.js /dev/ttyACM0 1   # 只读判定 v9 扩展固件（ARMC 9.0）
```

`first-contact.sh` 等价于官方的只读发现：
```bash
cd STS32XX-Firmware
npm run settings -- discover --port /dev/ttyACM0 [--baud 500000]
```
输出为 JSON：响应的舵机 ID 与报警。**发现是只读的**，不使能力矩、不运动。

`read-bus.js` 额外给出固件版本：
- `9.0` = Robonine 扩展 v9 固件（`replay` 需要）
- `3.10` = 原厂 Feetech 固件（可用 `replay-legacy` 回放，基础读写可用）

## 3. 备份（只读，强烈建议先做）

> **2026-12-09 23:05 已完成两臂备份（只读舵机）**：
> - 驱动 JSON 格式（恢复单舵机设置）：`STS32XX-Firmware/tools/settings/backups/{follower,leader}/servo-1..6.json`
> - 烧录工具恢复格式（刷固件回滚后修设置用）：`STS32XX-Firmware/backups/{follower,leader}/servo-1..6-settings.json`
> - 每臂 6 个舵机 × 2 种格式，共 24 个文件；均被 `.gitignore` 忽略（不会上传仓库）。
> - 备份只读取舵机，未使能力矩、未写 EEPROM；文件中含舵机 ID/波特率/限位/电压/力矩等 40 项设置。

## 3. 备份（只读，强烈建议先做）

```bash
./scripts/backup-all.sh /dev/ttyACM0
# 备份到 STS32XX-Firmware/tools/settings/backups/servo-<ID>.json，已存在不覆盖
```
官方单舵机命令：`npm run settings -- backup --port /dev/ttyACM0 --id 2 --file tools/settings/backups/servo-2.json`

## 4. 标定（改变零点/限位，需要物理摆位）

先决条件：机械臂可手动活动、各关节在机械行程内。流程（官方 `settings calibrate`）：

```bash
cd STS32XX-Firmware
npm run settings -- calibrate --port /dev/ttyACM0 --ids 1,2,3,4,5,6 \
  --file tools/settings/calibrations/arm.json
```

1. **参考位姿**：把所有关节摆到可重复的中间位（SO-101 参考图：`tools/settings/images/so101-reference-pose.png`；底座竖直、大臂竖直、小臂和夹爪朝前、腕转居中、夹爪半开），扶稳后按 Enter → 每个电机在该位姿读数为 2048。
2. **关节限位**：逐个关节从一端缓慢转到另一端，在两端各停一下，按 Enter 保存（工具会在测得端点内缩 10 counts）。
3. 标定会改变编码器零点→旧的录像/重力模型角度映射可能失效；重新标定后需同步更新。

⚠ 若电机上电时已使能，工具会要求先扶住机械臂再释放力矩。不要强推限位。

## 5. 首次运动：手动示教 → 回放（单臂即可）

**5.1 记录姿态（关力矩，手动摆）**
```bash
./scripts/record-poses.sh 1,2,3,4,5,6 /dev/ttyACM0
```
按提示先扶住机械臂再确认；手动摆好姿态 → Enter 捕获 → 可输入名字（如 `home`）→ 输入 `done` 结束。录像文件在 `STS32XX-Firmware/tools/poses/recordings/`。
官方命令：`npm run record-poses -- --port /dev/ttyACM0 --ids 1,2,3`

**5.2 回放（先预览，再运行）**
首次先准备控制器配置：
```bash
cd STS32XX-Firmware
cp tools/poses/replay.example.json tools/poses/replay.local.json
# 编辑 replay.local.json：followerPort、每个电机的 profiles；速度/容差见官方 README
```
预览（只读，不运动）：
```bash
npm run replay -- tools/poses/replay.local.json tools/poses/recordings/<你的录像>.json
```
真正运动：
```bash
npm run replay -- tools/poses/replay.local.json tools/poses/recordings/<你的录像>.json --run
```
- v9 固件用 `replay`；原厂 3.10 固件用 `npm run replay-legacy -- POSES.json --port /dev/ttyACM0 [--run]`
- 正常结束或 Ctrl+C 会保持上电保持位（**不是急停**）。

> ⚠ **重力补偿注意**：官方 SO-101 controller 自带 `gravityModel`，它绑定原机械臂的标定；**刚重新标定过**的机械臂在 preflight 会拒绝加载。要么复制 controller 配置并删掉 `gravityModel` 字段，要么重新拟合模型（详见 `RUNBOOK.zh-CN.md` 第 7 章），不要直接照抄官方 offsets。
>
> 官方**没有**“整臂移动到 XYZ 坐标”的 CLI；整臂运动只有 `replay`、`teleoperate`、`tune` 三条路径。`host/servo-driver/examples/v9-move.js` 只是**台架单电机示例**，不能承载整臂负载。

## 6. 主从遥操作（需要主从两套总线）

```bash
cd STS32XX-Firmware
cp tools/teleoperation/example.json tools/teleoperation/controller.local.json
# 编辑：leaderPort / followerPort / baudRate / joints(leaderId↔followerId, mapping, direction) / profiles
npm run teleoperate -- tools/teleoperation/controller.local.json          # 只读预检/预览
npm run teleoperate -- tools/teleoperation/controller.local.json --run    # 开始跟随
```
- 主臂可以保持原厂固件；**从臂需要 v9 扩展固件**。
- 主臂扭矩必须已关闭；工具不会写主臂。
- 两条总线各自只包含配置里的 ID；先预览确认位置/目标方向再 `--run`。

## 7. 固件（v9 烧录 / 回滚原厂，有风险）

工具：`STS32XX-Firmware/tools/flash/`（Python venv 已就绪：`tools/flash/.venv`）

```bash
cd STS32XX-Firmware
# 检查 release 清单（不连舵机）
tools/flash/.venv/bin/python tools/flash/flash.py inspect --manifest tools/flash/factory/release.json
# 烧原厂 3.10（示例，按需）：
tools/flash/.venv/bin/python tools/flash/flash.py flash \
  --manifest tools/flash/factory/release.json --port /dev/ttyACM0 --id 1
# 恢复（只连目标舵机）：
tools/flash/.venv/bin/python tools/flash/flash.py recover \
  --manifest tools/flash/factory/release.json --port /dev/ttyACM0 --id 1
```
- **v9 自定义固件**：从 [GitHub Release v0.1-preview](https://github.com/roboninecom/STS32XX-Firmware/releases/tag/v0.1-preview) 下载 firmware 镜像 + `release.json` 一起放到 `tools/flash/releases/`，再用同样命令 flash。
- 烧写前必须：断力矩、锁定设置、清报警、关闭其他串口程序；正常烧写可保持其他 ID 的舵机在总线（逐个烧），**恢复（recover）只接目标舵机**。
- 烧写会改动/擦除设置；完成后用第 3 节的备份恢复该舵机设置。**风险自担，见官方 README。**

刷机专用设置备份 / 回滚后修复设置（`tools/flash/settings.py`，与第 3 节 JSON 格式不同、不能混用）：
```bash
tools/flash/.venv/bin/python tools/flash/settings.py backup  --port /dev/ttyACM0 --id 1 --file backups/servo-1-settings.json
# 烧回原厂并断电重上电后：
tools/flash/.venv/bin/python tools/flash/settings.py restore --port /dev/ttyACM0 --id 1 --file backups/servo-1-settings.json  # 按提示输入 RESTORE
tools/flash/.venv/bin/python tools/flash/settings.py verify  --port /dev/ttyACM0 --id 1
```
- 自定义 v9 发布包解压后应得到 `release.json` + `firmware.enc`（不是一个 `custom/release.json` 的嵌套目录，按官方 Release 说明放置）；`flash.py inspect` 会校验大小/校验和，不连舵机。
- 本机 `curl`/`git` 的 HTTPS 有 CA 证书问题（SSH 正常）：下载 GitHub Release 资产请用浏览器，或先修好 CA 再下载。

## 8. 诊断 / 调参 / 仿真（可选）

```bash
# 通信基准（只读，保持电机不动、断力矩、锁定设置）
npm run bus-benchmark -- --port /dev/ttyACM0 --ids 1,2 --repetitions 1000
npm run bus-benchmark -- --list
# 遥测检查（只读）
npm run telemetry -- --port /dev/ttyACM0 --ids 1,2 --samples 1000 --interval-ms 20 --output tools/diagnostics/results/check
# ⚠ hw-diff-tests 全套会移动电机并覆盖设置/reset template，整臂装配状态下不要运行
# 自动调参（会运动，先看 tools/tuning/README.md 与 plan/controller 配置）
npm run tune -- inspect tools/tuning/plan.local.json
# 仿真/遥测 3D 可视化（可选，Python 3.12）
python3.12 -m venv tools/simulation/.venv
tools/simulation/.venv/bin/python -m pip install -r tools/simulation/requirements.txt
```

## 9. 常见故障排查

| 现象 | 可能原因 / 处理 |
|---|---|
| `EACCES`/权限错误、打不开串口 | 未做「0. 串口权限」；或 `dialout` 组未重新登录 |
| 找不到 `/dev/ttyACM0` | USB 未插好/线坏；`lsusb` 应有 `1a86:55d3`；`ls /sys/class/tty | grep ttyACM` |
| discover 一个都没有 | 机械臂电源未开/总线未接/接线错；确认舵机 ID 唯一、波特率 1M（可试 `--baud 500000`） |
| 报固件版本不符 | `replay` 需要 v9；原厂固件用 `replay-legacy`；或先烧 v9 |
| 舵机报警/抖动/异响 | 断电检查；可能是卡住/过载/电压不足；用 `first-contact.sh` 看报警 |
| `npm run ...` 报端口占用 | 关闭其他串口程序（浏览器 Lab 页面、串口助手等） |
| 运动到达误差大 | 检查标定/限位；调 `speed`、`toleranceCounts`、profile 增益（先看 tuning 文档） |
| 上电机械臂掉下来 | 正常：未使能力矩前无支撑。上下电时用手扶住 |

## 10. 官方文档索引（本地）

- `STS32XX-Firmware/QUICKSTART.md`、`README.md`、`DETAILED_DOCUMENTATION.md`
- 中文：`docs/i18n/zh-CN/README.md`、`docs/i18n/zh-CN/QUICKSTART.md`、`docs/i18n/zh-CN/DETAILED_DOCUMENTATION.md`
- `host/servo-driver/README.md`（Node 驱动 API）、`host/arm-control/README.md`（控制器/重力）
- `tools/settings/README.md`（发现/备份/标定）、`tools/poses/README.md`（示教/回放）
- `tools/teleoperation/README.md`、`tools/flash/README.md`、`tools/tuning/README.md`、`tools/diagnostics/README.md`
- 协议：`STS32XX-Firmware/docs/i18n/zh-CN/DETAILED_DOCUMENTATION.md`（Extension v9.0 / 寄存器）

## 备注

- 官方仓库为 **Apache-2.0**（`LICENSE`/`NOTICE` 保留在目录内）；本目录的脚本是我们自己写的便捷封装（未复制平台代码）。
- 已裁剪 `assets/`（文档视频，28 MB）并移除嵌套 `.git`；更新时可重新 `git clone` 官方仓库后覆盖代码目录（保留本目录脚本即可）。

## 硬件实测与关键修复（2026-12-09 23:00，只读验证）

**两臂均在线并成功读取（未运动、未写 EEPROM）**：

| 臂 | 设备 | 舵机 | 固件 | 电压 | 温度 |
|---|---|---|---|---|---|
| follower | `/dev/soarm101-follower` (CH343) | ID 1–6 | **3.10（原厂 Feetech）** | 12.2–12.4 V | 30–33 °C |
| leader | `/dev/soarm101-leader` (CH343) | ID 1–6 | **3.10（原厂）** | 5.5 V | 22–24 °C |

> ⚠ leader 总线电压只有 5.5 V（follower 是 12.3 V）。请确认 leader 的供电是否按套件规格（若也应由 12V 供电，5.5V 可能导致力矩不足/读值异常）。

### 根因：CH343 适配器的半双工/USB 缓冲特性

本机两只 CH343（`1a86:55d3`）存在一个特性：**舵机的应答要等到"下一次写操作"才提交给主机**。
官方 `sts32xx-servo-driver` 是同步请求/应答模型（发一帧、等回一帧），因此：
- 首次 `discover` 恒返回空；单舵机 `READ` 全部超时（应答在超时后才到）。

### 修复（不改官方源码）

每发送一个完整 STS 帧后，追发 **1 字节空写** 触发适配器刷出新应答：
- 我们的脚本：`scripts/lib/bus.cjs` 的 `installFlush()` 自动安装（`read-bus.js` / `first-contact.sh` / `backup-all.sh`等使用）；
- 官方 CLI（settings / poses / teleoperation / tuning）：包装脚本已自动注入
  `NODE_OPTIONS="--require <scripts/lib/cli-preload.cjs>"`，等价于给官方驱动的
  `SerialTransport.prototype.write` 打同样的补丁；
- 显式关闭补丁（排障用）：`SOARM_NO_FLUSH=1`。

修复后：`connect()` 约 130ms 发现 6 个舵机；寄存器读取 12–16ms / 次，稳定。

### 手势校准（URDF 3D 向导）

已在 `robonine-local-ui` 中实现「URDF 手势校准」：3D 展示 5 个易摆手势（参考零位 + 4 个校验姿态），
真机摆好后读取位置、计算并写入 `positionCorrection` 到 EEPROM。详见
`../robonine-local-ui/README.md` 的「URDF 手势校准」章节。模型来自
TheRobotStudio/SO-ARM100（Apache-2.0），已本地化到 `robonine-local-ui/web/models/so101/`。

### 当前固件对功能的影响（重要）

当前两臂都是**原厂 3.10** 固件：
- ✅ 只读发现/状态/备份、**校准（legacy 寄存器）**、`replay-legacy` 可用；
- ❌ `teleoperate`（主从遥操作）与 `replay` 需要 **v9 扩展固件**；
- 可选：给 follower 烧 v9（官方 Release；有损坏/丢校准风险，需要你明确授权并现场值守），或改用 legacy 方案。
