# SO-ARM101 真机控制运行手册（基于官方文档整理）

> 目标：在这台 Linux 机器上，用官方开源仓库
> [roboninecom/STS32XX-Firmware](https://github.com/roboninecom/STS32XX-Firmware)
> 的工具链（Node.js 上位机 + Python 刷机工具）控制一台真实的 SO-ARM101。
> 本文件是**草稿**：所有命令都逐字摘自上游仓库的文档/脚本，未在真机上执行过的
> 项目明确标为「未验证」。

## 0. 元信息与标记说明

| 项目 | 值 |
| --- | --- |
| 上游仓库 | `git@github.com:roboninecom/STS32XX-Firmware.git`（HTTPS 在本机有 CA 问题，用 SSH） |
| 本地克隆命令 | `git clone --depth 1 git@github.com:roboninecom/STS32XX-Firmware.git` |
| **克隆到的上游提交** | **`c0797172c9097f2568d4d6f380a451accc15903e`**（2026-11-18 14:39:54 +0300，`chore(sponsors): link Robonine funding profile`，`origin/HEAD -> origin/main`） |
| 上游发布标签 | `v0.1-preview` → `86d066ab2096b5f7e1dc6474ca50e48b70ce25c9`（用 `git ls-remote --tags` 确认） |
| 自定义 v9 固件资产 | `custom-v9-e44c0e6.zip`（内含 `release.json` + `firmware.enc`，`firmware.enc` 的 sha256 = `71b406a2166a9dec8c02b9daa3c67648c52f045ef03c9cfb80134a0bfa68e003`，`release.json` 标 `"release": "local-e44c0e6"`） |
| 原厂固件资产 | `factory-3.10.zip`（`factory_SCServo21-GD32-TTL.enc`，sha256 = `1e267ff0117eff318d30d8ba6c29651a567fa55da3849d5af616dae0a7256a35`，`release.json` 标 `factory: {major: 3, minor: 10}`）；同一镜像也随仓库自带：`tools/flash/factory/release.json` |
| 许可证 | 仓库整体 Apache-2.0；`host/servo-driver/` 单独 MIT（见 `NOTICE`、`host/servo-driver/LICENSE`） |
| 支持机型 | SO-101（= SO-ARM101）、SO-102；均使用 GD32F130 的 STS3215 TTL 舵机 |
| 本文写作时间 | 2026-12-09（基于上述提交；上游后续可能变化） |

标记约定：

- **【文档】** = 直接摘自上游仓库文档/源码，附文件路径。可信度最高。
- **【本机已验证】** = 本次工作会话中在这台机器上实际执行成功/观察到的结果（多为离线或环境检查）。
- **【未验证】** = 仓库文档未记载、或需要真机/用户 sudo 才能确认。**不要把它当成本手册的承诺。**

> ⚠️ **本会话的能力边界（务必先读）**：本 agent 会话运行在一个受限容器里，
> `/dev` 里看不到 `/dev/ttyACM0` 设备节点（`ls /dev/ttyACM0` → 没有该文件），
> 虽然 `udevadm` / Node `SerialPort.list()` 都能从 sysfs 看到该适配器。
> 因此**任何真正打开串口的命令都必须在用户自己的宿主机终端里执行**；
> 本手册中所有真机步骤均为「按文档编写、未在本会话执行」。
> 另外本会话 `sudo` 被禁用（`sudo: The "no new privileges" flag is set`），
> 系统级权限配置也必须由用户自己完成。

## 1. 硬件准备与安全

### 1.1 上游文档明确要求的事项【文档】

- **刷固件有真实风险**：`QUICKSTART.md` 第 2 节原文：
  “**Flashing can damage the servo or erase calibration.** Secure the mechanism,
  use stable power, disable torque and close other serial programs. Settings must
  be locked and alarms cleared before flashing.”
- `tools/flash/README.md` 开头：“**Warning: flashing firmware can damage your servo,
  erase calibration or leave it unusable. Use this tool at your own risk. Recovery
  is not guaranteed.**”
- 运动前必须**支撑机构**：所有 replay / teleoperation / tuning / calibration 文档都反复写
  “Secure the mechanism”“Support the mechanism throughout”。舵机转矩被释放时，带负载的手臂
  **可能直接掉下来**（`host/servo-driver/README.md`：“releasing a loaded arm can make it fall”）。
- **Ctrl+C 不是急停**：`QUICKSTART.md` 第 5 节：“**Normal completion leaves motors
  powered, holding the final target. Ctrl+C is not an emergency stop.**”
  `host/arm-control/README.md` 也写：“Ctrl+C is not an emergency stop.”
- 真正需要立即停运动时，仓库给出的手段是**断开电机电源**：
  `tools/hw-diff-tests/README.md`：“If motion must stop immediately, disconnect motor
  power; then verify communication, settings and torque state before continuing.”
- 出厂/自定义烧写时：**不要对总线 power-cycle**（正常刷写时逐个 ID 串行刷，
  其他电机可以继续连着跑）；**恢复（recover）时只接目标那一个舵机**。
- 测温/保护：`DETAILED_DOCUMENTATION.md#current-limits` 说明温度保护使用原始传感器读数，
  扩展反馈里的温度是经过滤波的，二者可能不一致；电流/输出限制相关设置必须按实际机构调整。

### 1.2 供电（仓库未给出电源规格 → 【未验证】）

- 本仓库**没有**给出 SO-ARM101 的电源电压/电流规格、接线图、上电顺序或硬件急停方案。
  这些属于 SO-ARM101 套件/LeRobot 官方资料范畴，**本手册不臆造**。
- 仓库唯一涉及供电的量化信息是 telemetry 工具的电压检查默认窗口：
  `tools/diagnostics/README.md`：“`--voltage-min 5.5 --voltage-max 8.4` … defaults to
  **8–16 V**. Set this for the connected motors and power supply.”
  即：默认按 8–16 V 供电范围做检查，实际电源请对照套件规格设置 `--voltage-min/--voltage-max`。
- **通用安全建议（非仓库文档，【未验证】）**：用带限流的稳压电源；先断电检查接线；
  上电前把手臂摆到有支撑、不会自由下坠的姿态；首次上电不要装负载/夹持物；手边保留
  能立即断电的开关。首次运动测试用最小幅度、最低速度。

### 1.3 USB 连接（本机实测）

任务背景称适配器为 CH343、`cdc_acm`、枚举为 `/dev/ttyACM0`。本会话从 sysfs/udev 确认到的事实
【本机已验证】：

```
$ udevadm info -q property -p /sys/class/tty/ttyACM0
DEVNAME=/dev/ttyACM0
DEVPATH=.../usb1/1-2/1-2:1.0/tty/ttyACM0
ID_BUS=usb
ID_VENDOR_ID=1a86
ID_MODEL_ID=55d3
ID_USB_DRIVER=cdc_acm
ID_SERIAL=1a86_USB_Single_Serial_5C93131397
DEVLINKS=/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C93131397-if00
```

- 即：USB `1a86:55d3`（WCH/沁恒，product `USB Single Serial`，序列号 `5C93131397`），
  驱动 `cdc_acm`，设备名 `/dev/ttyACM0`，稳定的 by-id 路径为
  `/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C93131397-if00`。
- **CH343 这个型号名未从仓库文档得到确认**（仓库文档只写“compatible serial adapter”，
  示例端口是 macOS 的 `/dev/cu.usbmodem…` 和 Linux 的 `/dev/ttyUSB0`，从未提到 `ttyACM0`/CH343/dialout/udev）。
- Node serialport 在本会话里 `SerialPort.list()` 也能看到它：
  `{ path: '/dev/ttyACM0', manufacturer: '1a86', serialNumber: '5C93131397',
    pnpId: 'usb-1a86_USB_Single_Serial_5C93131397-if00', vendorId: '1a86', productId: '55d3' }`
  【本机已验证】。
- 打开串口的命令请放到宿主机终端执行；在本会话中 `serialport` 打开它会报
  `Error: No such file or directory, cannot open /dev/ttyACM0`（因为容器 `/dev` 没有该节点）。

## 2. 串口识别、权限与只读验证

### 2.1 识别端口（宿主机终端）

仓库文档没有专门的 Linux 串口识别章节。可用以下**只读**系统命令（非仓库命令，【本机已验证】其中部分）：

```sh
# 设备节点与权限（宿主机上应能看到 crw-rw---- root dialout /dev/ttyACM0）
ls -l /dev/ttyACM0

# 稳定的 by-id 链接（本机实测值）
ls -l /dev/serial/by-id/

# udev 属性（本机已验证输出见 §1.3）
udevadm info -q property -p /sys/class/tty/ttyACM0

# Node 视角的端口列表（本机已验证）
node -e "require('serialport').SerialPort.list().then(p => console.log(JSON.stringify(p, null, 2)))"
```

### 2.2 权限修法 A：加入 dialout 组（Ubuntu 标准做法；仓库未记载，【未验证】）

本机实测：当前用户**不在** `dialout` 组【本机已验证】：

```
$ id
uid=1000(nepenthe) gid=1000(nepenthe) 组=1000(nepenthe),65534(nogroup)
$ getent group dialout
dialout:x:20:
```

宿主机终端执行（**需要用户自己的 sudo；本会话 sudo 不可用**）：

```sh
sudo usermod -aG dialout "$USER"
```

然后**注销重新登录**（或重启）使组生效；`newgrp dialout` 只对当前 shell 生效，是否可用【未验证】。
重新登录后用 `id` 确认输出里出现 `dialout`，再 `ls -l /dev/ttyACM0` 应显示
`crw-rw---- 1 root dialout …`（Ubuntu 默认 ulimit/udev 规则下的预期，【未验证】）。

### 2.3 权限修法 B：udev 规则 `MODE="0666"`（仓库未记载，【未验证】）

不想改用户组、或希望该适配器插上即可用时，可写一条 udev 规则。以下内容**不是仓库文档**，
是按本机 USB ID 写的系统配置，**需要 sudo 且本会话无法验证**：

```sh
# /etc/udev/rules.d/99-soarm101.rules
SUBSYSTEM=="tty", ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="55d3", MODE="0666", GROUP="dialout"
```

```sh
sudo udevadm control --reload-rules
sudo udevadm trigger
# 然后拔插 USB 适配器，再 ls -l /dev/ttyACM0 应看到 crw-rw-rw-
```

- 安全影响：`MODE="0666"` 意味着**任何本地用户**都能打开该串口并向舵机发命令，
  相当于把机械臂的写权限放开。多用户机器上建议改用 2.2 的 `dialout` 组，
  或写成 `MODE="0660", GROUP="dialout"`。
- 也可以加固定名：`SYMLINK+="soarm101"`（可选，【未验证】）。
- udev 规则的匹配字段用本机实测的 `1a86:55d3`；若换适配器，`idVendor/idProduct` 要改。

### 2.4 Node serialport 要求

- 根 `package.json`：`"engines": { "node": ">=20" }`；依赖 `"serialport": "^13.0.0"`。
- lock 文件解析出 `serialport@13.0.0`、`@serialport/bindings-cpp@13.0.0`（`node-gyp-build@4.8.4`，
  要求 Node >=18），`@serialport/parser-*@13.0.0` 要求 Node >=20。
- 仓库驱动 README：“Requires **Node.js 20 or newer** and a compatible serial adapter.”
- 权限错误形态：驱动把底层 `serialport` 的 open 错误原样抛出；在本会话中打开不存在的节点得到
  `Error: No such file or directory, cannot open /dev/ttyACM0`【本机已验证】。
  宿主机上权限不足时预期为 `Error: Permission denied, cannot open /dev/ttyACM0`（【未验证】错误原文）。

### 2.5 只读验证总线（不产生运动）【文档】

以下命令都只读/不使能转矩（`npm test` 完全离线）：

```sh
cd "$REPO"

# 1) 发现 ID + 报警，只扫描指定波特率（默认 1,000,000），只读
npm run settings -- discover --port "$SERVO_PORT"

# 2) 只读示例：打印每个 ID 的 alarms + presentPosition/presentVoltage/servoStatus
node host/servo-driver/examples/discover.js "$SERVO_PORT"

# 3) 只读示例：检查 v9 能力并打印 configuration/feedback/tuning（要求 v9 固件）
node host/servo-driver/examples/v9-feedback.js "$SERVO_PORT" 1

# 4) 静止遥测 + 总线延迟基准（都不使能转矩、不移动、不写设置）
npm run bus-benchmark -- --port "$SERVO_PORT" --ids 1 --repetitions 100
npm run telemetry -- --port "$SERVO_PORT" --ids 1 --samples 1000 --interval-ms 20 \
  --output tools/diagnostics/results/first-check
```

- `settings discover` 是**只读**的：清单里只有 `{ id, alarms }`，且“Discovery is read-only and
  scans the selected baud rate, which defaults to 1,000,000”。只接受 `--port`、`--baud`。
- `host/servo-driver/examples/discover.js` 源码明确只读：`servo.connect()` 后
  `bus.read(id, ['presentPosition','presentVoltage','servoStatus'])`。
- `telemetry` / `bus-benchmark` 文档原文：“Neither enables torque, moves a motor, flashes firmware,
  or saves settings.”（`tools/diagnostics/README.md`）
- `v9-feedback.js` 只读，但它要求扩展 v9；原厂 3.10 固件上会请求失败/超时（见 §4.3）。

## 3. 安装

### 3.1 Node 依赖（本机已验证）

要求 Node.js **>= 20**（根 `package.json` 的 `engines`）。本机 Node v26.13.0 / npm 11.20.0 满足。

```sh
cd "$REPO"
npm ci
npm test          # 离线测试，不打开串口
```

本机结果【本机已验证】：

- `npm ci` 成功：`added 22 packages`，`found 0 vulnerabilities`。npm 11 会提示
  `@serialport/bindings-cpp@13.0.0 (install: node-gyp-build)` 的 install script 未被 allow，
  但**不影响使用**：`require('serialport')` 与 `SerialPort.list()` 均成功（预编译 binding 已随包提供）。
- `npm test` 成功：`tests 477 / pass 477 / fail 0`，约 6.7 s。

> 上游文档中有些工具页写的是 `npm install`；`QUICKSTART.md` 与 `tools/hw-diff-tests/README.md`
> 用的是 `npm ci`。两种都能装依赖，**本手册统一使用 `npm ci`**。

### 3.2 刷机工具 Python venv（`tools/flash`）

上游要求 Python **3.10+**（`tools/flash/README.md`：“Requires **Python 3.10 or newer**.”），
依赖只有 `pyserial==3.5`（`tools/flash/requirements.txt`）。上游命令：

```sh
cd "$REPO"
python3 -m venv tools/flash/.venv
source tools/flash/.venv/bin/activate
python -m pip install -r tools/flash/requirements.txt
```

**本机注意（两个 Python 环境不一样）**【本机已验证】：

- `python3` = 3.10.12，但系统缺 `ensurepip`，`python3 -m venv tools/flash/.venv` **失败**：
  ```
  The virtual environment was not created successfully because ensurepip is not available.
  ... You need to install the python3-venv package ... apt install python3.10-venv
  ```
  要修只能由用户 `sudo apt install python3.10-venv`（**本会话 sudo 不可用**，【未验证】）。
- `python3.12` = 3.12.16（uv 安装的独立 CPython，自带 pip），**本机直接可用**；
  已验证下面这条等价流程能建 venv、装 `pyserial==3.5`、并运行 `flash.py inspect`：
  ```sh
  python3.12 -m venv tools/flash/.venv
  tools/flash/.venv/bin/python -m pip install -r tools/flash/requirements.txt
  ```
  这属于**本机变通，不是上游文档写法**（上游只写 `python3 -m venv`），故标【未验证】级别：
  只是这一步在本机确实跑通，**不代表**上游对 3.12 做过认证。
- 装好后的调用方式（文档里两种都用）：`.venv/bin/python tools/flash/flash.py …`
  或先 `source tools/flash/.venv/bin/activate` 再 `python tools/flash/flash.py …`。

### 3.3 仿真 viewer 的 Python 3.12 venv

上游明确要求 Python **3.12**（`tools/simulation/README.md`）：

```sh
cd "$REPO"
python3.12 -m venv tools/simulation/.venv
tools/simulation/.venv/bin/python -m pip install -r tools/simulation/requirements.txt
```

本机结果【本机已验证】：安装成功，装到 `mujoco==3.14.0`、`numpy==2.5.3`、`glfw==2.10.2`、
`PyOpenGL==3.1.10` 等（requirements 全部满足；`mujoco` 仅存在于这个 venv 中，系统 Python 没有）。
本机 `DISPLAY=:1`（X11），viewer 理论上可开窗口（窗口显示未验证）。

### 3.4 固件构建工具链（可选，仅当你要自己编译固件）

上游构建需要 `arm-none-eabi-gcc` + 带 sanitizer 的宿主 C 编译器 + Python 3 + Make（`firmware/README.md`）：

```sh
make          # 构建固件到 build/motor-release/
make verify   # 构建 + C 回归测试（离线，不刷硬件）
```

本机情况【本机已验证】：`gcc 11.4.0`、`make 4.3` 存在，但 **`arm-none-eabi-gcc` 未安装**
（`command -v arm-none-eabi-gcc` 无输出）。**控制真机不需要自己编译**——用 §5 的
GitHub 发布固件 ZIP 即可；只有要改固件源码时才需要装 ARM 工具链（需 sudo/apt，【未验证】）。

## 4. 只读验证与「v9 扩展固件 vs 原厂 3.10」判定

### 4.1 读位置/电压/报警（只读）【文档】

```sh
cd "$REPO"
node host/servo-driver/examples/discover.js "$SERVO_PORT"
```

输出是 JSON 数组，每项形如：`{ "id": 1, "alarms": [], "registers": { "presentPosition": …,
"presentVoltage": … (raw，120 = 12.0 V), "servoStatus": … } }`（字段名见
`host/servo-driver/registers/ControlTable.js`；示例脚本源码确认读取这三个键）。

`npm run settings -- discover --port "$SERVO_PORT"` 只给 `{ id, alarms }`，不给电压/位置。

### 4.2 读「固件版本」与「设置快照」

**最稳的做法：先备份，再从备份 JSON 读版本号。** `settings backup` 生成的 JSON 结构
（源码 `tools/settings/cli.js#readSettingsDocument`，文档只笼统说“saves device identity”）：

```sh
npm run settings -- backup --port "$SERVO_PORT" --id 1 \
  --file tools/settings/backups/servo-1.json
# 打开 JSON：device.firmwareMajor / firmwareMinor / modelMinor / modelMajor
```

- 原厂 **3.10** 的身份字节是确定的：`fusion.py` 的 `verify_factory()` 校验
  `table[:4] != bytes([3, 10, 0, 9])` 即 **firmwareMajor=3、firmwareMinor=10、
  modelMinor=0、modelMajor=9**（`tools/flash/flash.py` 源码）。型号字节 `[9,3]` 也在两个
  `release.json` 的 `model_bytes` 里。
- 也可以用 Node API 直接读（寄存器名来自 `ControlTable.js`，非仓库文档示例，【未验证】）：
  ```js
  const { StsServo } = require('sts32xx-servo-driver');
  const servo = new StsServo({ serial: { path: '/dev/ttyACM0', baudRate: 1000000 } });
  const found = await servo.connect();
  for (const id of found.ids) {
    const v = await servo.bus.read(id, ['firmwareMajor', 'firmwareMinor', 'modelMinor',
      'modelMajor', 'presentPosition', 'presentVoltage', 'servoStatus']);
    console.log(id, v, found.alarms.get(id) ?? []);
  }
  await servo.close();
  ```

### 4.3 判定 v9 扩展固件（关键）

- 自定义固件在**扩展协议 capabilities（selector `0x90`）**里返回 8 字节：ASCII `ARMC`、
  major **9**、minor **0**、保留 0、控制器周期 1 ms（`DETAILED_DOCUMENTATION.md#capabilities--0x90`）。
- 只读检查命令（要求 v9）：
  ```sh
  node host/servo-driver/examples/v9-feedback.js "$SERVO_PORT" 1
  ```
  脚本逻辑：`capabilities()` 后 `if (capabilities?.major !== 9) throw new Error('Servo 1 requires
  extension v9')`；通过则打印 capabilities/configuration/feedback/tuning。原厂 3.10 上
  capabilities 请求会被拒绝或超时（驱动文档：“unsupported firmware may reject the request or
  time out”）。
- **不要只用 legacy 版本寄存器判断自定义固件**：`tools/flash/flash.py` 的 `verify_factory()`
  docstring 明确写 “Check legacy identity and **reject custom firmware with identical version
  bytes**”——即自定义固件可能保留与 3.10 相同的 legacy 版本字节。可靠判据是扩展 capabilities
  的 `ARMC` + 9.0。
- `tools/hw-diff-tests` 可以对比原厂/自定义行为，但那是**专用测试台**，会移动电机、替换保存的
  设置与 reset template，**不要装好整臂后直接跑全套**。只读离线命令：
  ```sh
  npm run diff -- --list      # 只列场景，不开串口
  ```
  `--stage safe` 仍会发送一次针对只读寄存器的 WRITE（用于验证拒绝），不是纯只读（`--help` 原文）。

## 5. 备份 / 烧写 v9 固件 / 回滚原厂

> ⚠️ 本节是**风险最高**的部分。上游原文：“Flashing can damage the servo or erase calibration.”
> 以及 “Recovery is not guaranteed.” 请先读完再动手。

### 5.1 刷写前必须满足（【文档】）

1. 机构已固定/有支撑，电源稳定，关闭其他占用串口的程序。
2. **转矩关闭、设置已锁定、没有活动报警**（“disable torque, lock settings writes and clear any
   active alarm using your usual control tool”）。
3. 记录当前 ID 与波特率；先做设置备份（见下）。
4. 正常刷自定义固件：ID 唯一的电机可以继续接在总线上，**一次刷一个 ID，每刷完等验证通过**，
   **不要对总线 power-cycle**。
5. 恢复（recover）时：**只接目标那一个舵机**（bootloader 传输不按 ID 寻址）。

> 关于「锁定设置/清报警」：仓库文档只说“用你常用的控制工具”，**没有给出单独的命令**。
> 本工具链中，`settings calibrate` 结束时“settings are locked after saving”，
> `settings restore` 结束会“relocks the motor”，`servo.settings.save` 在驱动层会上锁；
> 清报警的具体命令上游未记载 →【未验证】。报警会阻止设置写入（calibration 文档：“Alarms or
> unexpected torque pause its settings writes until cleared”），应先排查供电/温度/过载，
> 断电重启后再复查。

### 5.2 备份：两种格式，都要做

① **Node 设置备份（JSON，用于日常 restore）** — `tools/settings/README.md`：

```sh
npm run settings -- backup --port "$SERVO_PORT" --id 1 \
  --file tools/settings/backups/servo-1.json
```

- 只读、不覆盖已有文件；不给 `--file` 时自动在 `tools/settings/backups/` 生成带时间戳的文件；
  `backups/` 被 git 忽略。
- 内容：设备身份（固件/型号版本）+ 控制表里所有 EEPROM 持久设置（校准、限位、增益、ID、波特率选择）。
- **注意：这个 JSON 只覆盖 legacy 设置，不包含扩展配置，也不能和刷机工具的备份格式互换。**

② **刷机工具设置备份（`tools/flash/settings.py` 格式，回滚原厂后修设置必需）** —
`tools/flash/README.md`：

```sh
tools/flash/.venv/bin/python tools/flash/settings.py backup \
  --port "$SERVO_PORT" --id 1 \
  --file backups/servo-1-settings.json
```

- 该工具实际命令集为 `backup | restore | verify`；`backup` 不提示确认，文件已存在会报
  “Backup already exists; choose a new filename”。
- 恢复出厂固件后 `restore` 要求用**同型号/同一舵机**的 backups；两种备份格式不通用。

### 5.3 准备自定义 v9 发布包

- 从 GitHub Release `v0.1-preview` 的 **Assets** 下载 `custom-v9-e44c0e6.zip`
  （不要把 GitHub 的 *Source code* 归档拿去刷）。本会话已确认该资产存在、大小 26,137 B，
  内含 `release.json` + `firmware.enc`。
- 解压后**把 `release.json` 和固件映像放同一目录**（上游示例目录：`tools/flash/releases/custom/`）。
  `tools/flash/releases/` 被 git 忽略。
- 本机 GitHub HTTPS 有 CA 问题（`curl` 报 `SSL certificate problem: unable to get local issuer
  certificate`）【本机已验证】；SSH 正常。下载资产请先修好系统 CA，或在能访问 GitHub 的机器上
  下载后拷过来。（本会话为了核对发布物用了 `curl -k`，**不建议**把 `-k` 写进日常流程。）

### 5.4 离线检查发布包（不连舵机）【本机已验证】

```sh
cd "$REPO"
tools/flash/.venv/bin/python tools/flash/flash.py inspect \
  --manifest tools/flash/releases/custom/release.json
```

本机已验证结果（对下载的 custom-v9-e44c0e6.zip 解压后的 manifest）：

```
"release": "local-e44c0e6", "image": "firmware.enc", "size": 25744,
"sha256": "71b406a2…68e003", "target": "gd32f130-sts-ttl",
"model_bytes": [[9,3]], "extension": {"major": 9, "minor": 0}
"encoded_bytes_verified": 25744
```

同样验证了**原厂** manifest（仓库自带 `tools/flash/factory/release.json`）：
`factory-3.10` / size 16816 / sha256 `1e267ff0…56a35` / `model_bytes [[9,3]]` / `factory {3,10}` /
`encoded_bytes_verified: 16816`。`inspect` 只检查文件大小、校验和与 manifest，不连接舵机。

### 5.5 烧写 v9（逐个 ID）

```sh
cd "$REPO"
tools/flash/.venv/bin/python tools/flash/flash.py flash \
  --manifest tools/flash/releases/custom/release.json \
  --port "$SERVO_PORT" --id 1
```

- 提示时输入 **`FLASH`**；保持供电直到命令结束。工具会：检查舵机 → 保存其设置快照 →
  上传 → 检查应用（extension capabilities 必须匹配 release 的 9.0）→ 对比设置。
- **成功验证后转矩保持关闭**；“Successful verification leaves torque disabled.”
- 对每个 ID 重复该命令，每次等验证完成；不要中途 power-cycle 总线。
- 报告在 `backups/flash/`；可用 `--output DIRECTORY` 改目录，`--yes` 跳过确认（所有检查仍执行）。
- 中断 = 可能变砖：“If flashing is interrupted, the servo may need recovery.”

### 5.6 恢复不响应的舵机（recover）

```sh
tools/flash/.venv/bin/python tools/flash/flash.py recover \
  --manifest tools/flash/factory/release.json \
  --port "$SERVO_PORT" --id 1
```

- 先确认电源/接线/ID/波特率都正确；**只接目标舵机**。
- 确认后按提示**给舵机断电再上电（power-cycle）**，USB 适配器保持连接；工具最多等 60 s 等
  bootloader。
- 恢复无法预先检查型号、也无法先备份设置，硬件兼容性要自己确认；恢复后先检查校准和限位再使能转矩。

### 5.7 回滚原厂固件并修复设置

```sh
# 1) 刷回原厂 3.10（隔离该舵机：原厂启动可能把 ID 改成 1，和总线上的其他电机冲突）
tools/flash/.venv/bin/python tools/flash/flash.py flash \
  --manifest tools/flash/factory/release.json \
  --port "$SERVO_PORT" --id 1

# 2) 用刚才 tools/flash/settings.py backup 的备份恢复设置（输入 RESTORE 确认）
tools/flash/.venv/bin/python tools/flash/settings.py restore \
  --port "$SERVO_PORT" --id 1 \
  --file backups/servo-1-settings.json

# 3) 断电再上电，然后用恢复后的 ID/波特率验证
tools/flash/.venv/bin/python tools/flash/settings.py verify \
  --port "$SERVO_PORT" --id 1 \
  --file backups/servo-1-settings.json
```

要点（`tools/flash/README.md`）：

- 刷完原厂后工具会检查原 ID/波特率，必要时再试 ID **1** / **1,000,000** 并打印可用连接；
  **退出码 2** = 原厂固件有响应但设置变了 → 去做设置修复，**不要再刷一遍**。
- `restore` 只支持原厂 **3.10**，检测到自定义固件会拒绝；会替换 saved reset template、
  修复设置、锁设置并重启舵机；不发送运动命令。
- 之后必须 power-cycle 再 `verify`；`verify` 前保持转矩关闭。
- 没有有效备份就无法恢复原校准；只能按同型号获取设置并重新标定。
- 报告：flash 在 `backups/flash/`，settings 在 `backups/settings/`；失败时先保留报告再排查，
  “repair attempts to relock settings but does not undo partial writes”。

### 5.8 风险清单（务必看）

- 刷写/恢复都可能**损坏舵机、擦除校准、变砖**；恢复不保证成功。
- 刷机工具**不会自动恢复设置**；刷自定义固件是“settings-preserving”（保留设置），
  但从原厂↔自定义来回切换后仍要复核校准/限位。
- 正常刷写要求“设置锁定 + 报警清除 + 转矩关闭”，三者任一不满足都可能失败。
- 刷完后如果 verification 失败：看报告，确认 ID/波特率/设置，别盲目重刷；
  若传输完成但验证失败，先检查再决定 recover。

## 6. 标定：电机偏移（neutral/offset）与关节范围（limits）

> 目的：让每个关节在你选定的**物理参考位姿**下读数 **2048**，并记录每个关节的机械行程限位。
> 这一步**必须在记录位姿/拟合重力模型之前完成**，否则后续数值的物理意义全错。

### 6.1 命令【文档】

```sh
cd "$REPO"
npm run settings -- calibrate --port "$SERVO_PORT" --ids 1,2,3,4,5,6 \
  --file tools/settings/calibrations/arm.json
```

- 不传 `--ids` = 标定所有发现到的电机（最多 6 个）；显式 `--ids` = 只标定这些，其他电机不动。
- 前提：GD32 STS 型号族 9、**位置模式且位置分辨率 `positionScalingDivisor=1`**、关节有机械限位、
  关闭其他串口程序。
- 支持 1–6 个 ID（1–253）；可选 `--baud`；可选 `--expected-ranges FILE.json` 做行程范围告警
  （示例格式 `{"1": {"counts": 2000, "tolerance": 100}}`，仅为格式示例）。

### 6.2 两步流程（需要人工摆位）

第 1 步（**physical**）：把每个选中关节摆到参考位姿 → 扶稳不动 → 按 **Enter**。
工具写入 offset，让每个关节在该位姿读数 **2048**，并读回校验。

- SO-101 的新标定参考位姿（`tools/settings/README.md#reference-pose-images`）：
  “Place the base upright, the upper arm upright, and the forearm and gripper pointing forward as
  shown. Center the base rotation and wrist roll between their mechanical stops; set the gripper
  halfway between closed and open. Use the physical travel to find these positions, not the
  uncalibrated counts.”
- 参考图（本地）：`STS32XX-Firmware/tools/settings/images/so101-reference-pose.png`
  （SO-102 为 `so102-reference-pose.png`）。图中标注假设“usual motor IDs 1–6”。
- 也允许“没有官方参考位姿的新机构”：在每个关节行程中部附近选一个**可重复**的姿势。
- 行程必须能装进 0–4095（参考点 2048 以下最多 2048 counts、以上最多 2047）。
  接近一整圈的关节要特别小心居中；靠近端点的姿势可能不够空间。

第 2 步：逐个关节从一端手动移动到另一端，**在两端短暂停顿**，不要硬顶限位；
查看实时 min/max/midpoint/travel 表后按 **Enter** 保存限位。

- 工具会在每个实测端点内留 **10 counts** 的间隙写入限位。
- 每个关节必须移动 **至少 64 counts 且小于一整圈** 才能保存；跨 0/4095 的行程会显示
  `crosses zero`，无法存成普通限位（需要重选参考位姿）。
- 中间值 `Middle=(Min+Max)/2` 只是信息，**不会**把 2048 挪到中点。
- 用 `reset 2` 可只重扫 2 号电机的范围（不重做第 1 步、不影响其他关节）；
  输入 `cancel` 或 Ctrl+C 退出。
- **若第 2 步取消/失败：第 1 步已保存的 offsets 仍然生效，旧限位保持到被替换。**
  因此**校准没完整完成前不要使能运动**（“Complete calibration before enabling motion”）。
- 标定期间“No motion is commanded; torque remains off”；若启动时电机是上电的，工具会先要求你
  支撑机构再释放转矩。
- 结果文件 `--file` 每次运行会被覆盖；电机备份保留在同目录 `backups/` 下；
  只有 `status: "verified"` 才表示两步都完成。报告记录参考读数、offsets、实测范围和写入结果，
  不存照片/物理角度。

### 6.3 验证与后续

```sh
# 只读复核：ID 与报警
npm run settings -- discover --port "$SERVO_PORT"

# 只读读位置/电压/状态（应能看到位置在合理范围）
node host/servo-driver/examples/discover.js "$SERVO_PORT"

# 静止遥测（转矩关闭、设置锁定）
npm run telemetry -- --port "$SERVO_PORT" --ids 1 --samples 1000 --interval-ms 20 \
  --output tools/diagnostics/results/after-calibration
```

- 改 offset 后**必须重新记录位姿**，并更新/重拟合重力模型与仿真映射
  （“Neither is updated by this command”）。
- 不要复制别的机械臂的 offsets；只改模型里的 `encoderCalibration` 字段并不能修正物理角度关系。
- 2048 **不等于**模型里的 0°：viewer/重力模型需要自己匹配 referenceRadians/系数。

## 7. 控制真机（Node API 与 CLI）

> 重要：仓库**没有**面向整臂的“移动到 XYZ”CLI。整臂运动通过
> **记录位姿 → replay**、**teleoperate**、**tune run** 三种方式完成；
> Node API 是给自写程序用的。`host/servo-driver/examples/v9-move.js` 只是**单电机台架示例**，
> 上游明确说 “not a controller for an unsupported arm load”“Do not use it to support an arm load”。

### 7.1 推荐最小真机路径（SO-ARM101）

```sh
cd "$REPO"

# 1) 记录位姿（转矩会先被关闭，先支撑机构；手动摆位，按 Enter 保存，输入 done 结束）
npm run record-poses -- --port "$SERVO_PORT" --ids 1,2,3,4,5,6

# 2) 准备控制器文件：官方 SO-101 profile
cp host/arm-control/profiles/so101/controller.json \
   host/arm-control/profiles/so101/controller.local.json
# 编辑 controller.local.json，把 "followerPort": "/dev/ttyUSB0" 改成 "/dev/ttyACM0"
# （上游要求：“Set followerPort in the chosen controller file.” 文件里的 profile/gravity 相对路径不要动）

# 3) 先预览（只读，不动电机）
npm run replay -- host/arm-control/profiles/so101/controller.local.json POSES.json

# 4) 真正运动
npm run replay -- host/arm-control/profiles/so101/controller.local.json POSES.json --run
```

- `POSES.json` 用记录器打印的路径（录制文件在 `tools/poses/recordings/`）。
- 也可用官方 profile 的原路径直接跑（只要 `followerPort` 已改成你的端口）：
  `npm run replay -- host/arm-control/profiles/so101/controller.json POSES.json --run`；
  `host/arm-control/profiles/README.md` 就是这么示例的。
- **正常结束/Ctrl+C 都会保持通电 hold 在最后目标**；Ctrl+C 不是急停。需要立即停 → 断电机电源。
- 这份官方 SO-101 controller **自带 `gravityModel`**（`../../models/so101-upright-empty.json`）。
  该模型绑定原始机械臂的编码器校准；preflight 会拿 `encoderCalibration` 与你的舵机寄存器比对，
  **不匹配会直接拒绝启动**。刚标定过的新臂通常不匹配 → 两个选择：
  1）复制一份 controller 配置并**删掉 `gravityModel` 字段**（文档：“Without `gravityModel`,
     replay clears any retained gravity effort and then runs without gravity compensation.”）；
  2）按你的臂重新拟合/适配模型并验证（`host/arm-control/models/README.md`）。
  **不要**为了通过检查去抄别的臂的 offsets。

### 7.2 CLI 能力对照

| 需求 | 命令 | 备注 |
| --- | --- | --- |
| 记录位姿（手动摆位） | `npm run record-poses -- --port "$SERVO_PORT" --ids 1,2,3,4,5,6` | 转矩关闭；可选 `--baud`、`--output DIR`、`--timeout-ms` |
| 扩展 v9 回放位姿 | `npm run replay -- CONFIG.json POSES.json [--run] [--compact]` | 不带 `--run` 只预览 |
| 回放录制的遥操作会话 | `npm run replay -- CONFIG.json SESSION.ndjson [--run]` | 只连从臂、不需要 leader |
| legacy 回放（原厂 PID） | `npm run replay-legacy -- POSES.json --port "$SERVO_PORT" [--run]` | 支持原厂或自定义 v9；`--speed`/`--acceleration`/`--hold-ms`/`--baud` |
| 遥操作 | `npm run teleoperate -- CONFIG.json [--run]` | 见 §8 |
| 调参/应用设置 | `npm run tune -- inspect\|preflight\|run PLAN.json`、`apply CONFIG.json` | 见 §9 |
| 单电机台架运动 | `node host/servo-driver/examples/v9-move.js PORT ID POSITION_COUNTS SPEED_COUNTS_S CONFIG_JSON [GRAVITY_EFFORT]` | **台架单电机**，不承载整臂负载；需自备 CONFIG_JSON |

### 7.3 Node API：连接与只读

（摘自 `host/servo-driver/README.md`，逐字保留 API 名称）

```js
const { StsServo } = require('sts32xx-servo-driver');

const servo = new StsServo({
  serial: { path: '/dev/ttyACM0', baudRate: 1000000 },
});

async function main() {
  try {
    const found = await servo.connect();
    for (const id of found.ids) {
      const values = await servo.bus.read(id,
        ['presentPosition', 'presentVoltage', 'servoStatus']);
      console.log(id, values, found.alarms.get(id) ?? []);
    }
  } finally {
    await servo.close();
  }
}
main().catch(console.error);
```

说明：`connect()` 打开串口并发现 ID；`open()` 只开串口。寄存器值用原始单位
（例如 `presentVoltage: 120` 表示 12 V）。多字节字段小端；signed legacy 值用 sign bit 编码。

### 7.4 Node API：v9 控制生命周期（设置目标位置/速度、重力补偿、读反馈）

摘自 `host/servo-driver/README.md` 的 “v9 control lifecycle” 示例：

```js
const options = { timeoutMs: 100, rejectOnAlarm: true };
const caps = await servo.arm.capabilities(id, options);
if (caps?.major !== 9) throw new Error('Extension v9 is required');

// config must contain values validated for this motor and mechanism.
await servo.arm.configure(id, config, options);
await servo.arm.select(id, true, session, options);
await servo.bus.write(id, { torqueEnable: 1 }, options);
// Check readiness using servo.arm.feedback() before sending motion.

await servo.arm.setTargets([
  { id, target: { sequence: 1, positionQ8: 2048 * 256, speedLimit: 100 } },
], session, options);

await servo.arm.updateGravity(id,
  { session, sequence: 1, gravityEffort: -20 }, options);
```

关键规则（同文档 + `DETAILED_DOCUMENTATION.md`）：

- `config` 每个字段都必须显式给出：
  `{ kpQ8, kdQ8, kiQ8, integralLimit, effortLimit, velocityLimit, accelerationLimit,
  velocityFilterQ8, rampTimeMs, velocityFeedforward: { positiveGainQ8, negativeGainQ8,
  effortLimit }, gravitySlewEffortPerS }`。增益是“真实增益 × 256”（Q8）。
  示例配置（仅示意格式，不是推荐参数）：
  ```js
  const config = {
    kpQ8: 256, kdQ8: 0, kiQ8: 0,
    integralLimit: 0, effortLimit: 100,
    velocityLimit: 100, accelerationLimit: 500,
    velocityFilterQ8: 64, rampTimeMs: 30,
    velocityFeedforward: {
      positiveGainQ8: 0, negativeGainQ8: 0, effortLimit: 0,
    },
    gravitySlewEffortPerS: 1000,
  };
  ```
- 位置单位：`positionQ8` = 编码器 counts × 256；`speedLimit` = counts/s；
  `gravityEffort` = 有符号 PWM effort（−1000…1000）；`effortLimit` 1–1000；
  `accelerationLimit` 1–30000；`rampTimeMs` 1–255；`velocityFilterQ8` 1–255；
  `gravitySlewEffortPerS` 1–10000。
- **会话/序号**：每次启动用新的 session（1–65535）；TARGETS 和 GRAVITY 各有独立递增 sequence，
  从 1 开始，允许前向间隔（<32768）；被拒绝的命令不推进序号。
- **不是心跳模型**：主机命令停了，从机会保持最后目标/最后重力补偿；**关闭串口不会停车/释放电机**。
  释放电机要写 `torqueEnable: 0`。
- 完整示例（含验证、就绪轮询、失效清理）在 `host/servo-driver/examples/v9-move.js`；
  该示例要求舵机“torque off, locked settings, no alarms and no queued legacy command”，
  并对 `lock !== 1` 直接报错。
- 也可以直接走 legacy：`await servo.bus.write(id, { targetPosition: 2048 }, { timeoutMs: 100,
  rejectOnAlarm: true });`——但文档警告 “A legacy goal write can automatically enable torque,
  depending on saved settings. Disable torque before changing settings.” 只建议在已固定的
  单电机测试里用。

### 7.5 读反馈

- 命令行：`node host/servo-driver/examples/v9-feedback.js "$SERVO_PORT" 1`（只读，打印
  capabilities/configuration/feedback/tuning）。
- Node API：`servo.arm.feedback(id, options)`（C1 运行反馈），`servo.arm.tuning(id, options)`
  （C2 含 reference、P/D/I 分量、重力补偿、速度前馈）。判定样本可用性看
  `fresh / ageMs / sampleSequence / armed / driveEnabled / outputReady`；
  `running: false` 只表示规划器不再运动，不代表零误差。
- 反馈/配置的完整字节布局见 `DETAILED_DOCUMENTATION.md#extension-registers`（`0x90`/`0xA0`/
  `0xB8`/`0xC1`/`0xC2`）。

### 7.6 启用重力补偿（按步骤）

1. 先完成 §6 标定并验证（模型与校准强绑定）。
2. 在 controller/teleop 配置里加**顶层字段**（路径**相对于配置文件**）：
   ```json
   "gravityModel": "host/arm-control/models/so101-upright-empty.json"
   ```
   - SO-101 用 `host/arm-control/models/so101-upright-empty.json`；
     SO-102 用 `host/arm-control/models/arm-upright-empty.json`。
   - 官方 `host/arm-control/profiles/so101/controller.json` 里已经是相对路径
     `"../../models/so101-upright-empty.json"`（相对该 controller 文件）。
   - 这是一个**加在完整配置里的字段**，不是独立文件；`gravitySlewEffortPerS` 只控制变化速率，
     单独设置它**不会**开启重力补偿。
3. 用 replay/teleoperate 的 preview 先做 preflight：它会读固件、设置限位、健康状态、profiles、
   模型输入（必须给每个 follower 提供 profile；每个受控电机都要模型）；
   `encoderCalibration` 不匹配会在使能转矩前被拒绝。
4. 只有 `--run` 才真正运动；重力约每 50 ms 刷新一次；退出后固件只保留最后一次 effort，
   移臂/换负载后不再自适应。
5. 上游模型只覆盖 **M2–M4**（M1/M5/M6 显式零补偿），且绑定原臂的安装/几何/空夹爪；
   改变安装、负载或校准后必须重新验证或拟合。

## 8. 遥操作 leader-follower

### 8.1 接线与固件要求【文档】

- “Move a powered follower by moving an unpowered leader by hand. Supports 1–6 joint pairs on
  **two separate serial buses**. The leader may use factory firmware; the follower requires this
  repository's v9 firmware.”
- 即：**两根 USB 适配器/两条总线**，leader 和 follower 各一条；leader 可以是原厂 3.10，
  follower 必须是 v9 自定义固件。
- 约束：每条总线上必须**恰好**包含该总线配置的 IDs（“Each bus must contain exactly its configured IDs”）。
  两边都需要**已保存的非空位置限位**、普通位置模式、单位分辨率；follower 设置必须锁定且无
  deferred write 挂起；**leader 的转矩必须已经关闭**（工具**从不写 leader**）。
- follower 启动会自动处理“已上电/未上电”的电机。

### 8.2 配置（从 example 复制修改）

```sh
cd "$REPO"
cp tools/teleoperation/example.json tools/teleoperation/controller.local.json
```

`tools/teleoperation/example.json` 原样（需要改端口/ID）：

```json
{
  "leaderPort": "/dev/ttyUSB0",
  "followerPort": "/dev/ttyUSB1",
  "baudRate": 1000000,
  "hz": 30,
  "maxAgeMs": 100,
  "acceleration": 1000,
  "rampTimeMs": 50,
  "joints": [
    {
      "leaderId": 1,
      "followerId": 1,
      "mapping": "angle",
      "direction": 1
    }
  ],
  "profiles": {
    "1": "../../host/arm-control/profile.example.json"
  }
}
```

- 本机只有**一个**适配器（`/dev/ttyACM0`）时，遥操作无法进行（需要第二条总线）；
  只有从臂时请用 §7 的 replay / §9 的 tune apply。
- `profiles` 每个 follower 一个（可内联或相对路径）；`gravityModel` 可选，加上即启用重力补偿。
- 映射：`mapping: "angle"` 保持相对限位中心点的编码器位移；`"range"` 把 leader 每半段行程
  缩放到 follower 对应半段（夹爪常用）；`direction` 取 `1`（默认）或 `-1` 反向；
  `leaderMiddle`/`followerMiddle` 只在 `range` 映射时可选覆盖中心，必须严格位于各自限位内。
- 注意：映射中心是**已保存限位的 midpoint**，可能不等于标定参考点 2048；两边校准姿势相同
  并不保证限位不对称时目标一致——**先预览**。
- 时序默认：`hz` 60（1–60），`maxAgeMs` 100（10–10000），`responseTimeoutMs` 100（25–10000），
  `durationMs` 不限（1–86400000）。

### 8.3 预览与启动

```sh
npm run teleoperate -- tools/teleoperation/controller.local.json          # 只预览映射，不改设置
npm run teleoperate -- tools/teleoperation/controller.local.json --run    # 真正跟随
```

- 预览时“Check the reported positions and targets, support both mechanisms, and leave room for the
  follower to move toward the leader's pose.”
- 跑起来直到 Ctrl+C（或配置了 `durationMs`）。**正常退出保持通电 hold**；
  启动/重力/失败清理遵循 `host/arm-control/README.md#control-behaviour`。
- 日志：`logs/motion/` 下的 ndjson（被 git 忽略）；包含配置、session、preview、发送帧、反馈、错误。
  “A command record alone does not prove a target was sent or accepted.”

### 8.4 会话回放（不接 leader 也能重放）

```sh
npm run replay -- tools/teleoperation/controller.local.json logs/motion/SESSION.ndjson
npm run replay -- tools/teleoperation/controller.local.json logs/motion/SESSION.ndjson --run
```

- 录制的 ndjson 必须包含 `preflight`（leader 限位 + joint mapping）和单调时间戳的 `command` 事件，
  且每条命令包含所有 leader 位置；**当前配置里要用相同的 joint mapping**。
- 回放使用**当前** profiles 与 gravity；不重放历史设置/effort；保留录制中的停顿，
  卡顿会拉长时间而不是补发突发命令。

## 9. 仿真 viewer / tuning / diagnostics

### 9.1 仿真 viewer（只读，不连电机）【文档】

安装见 §3.3。命令：

```sh
cd "$REPO"
mkdir -p logs/motion
tools/simulation/.venv/bin/python tools/simulation/viewer.py live logs/motion --model so101
tools/simulation/.venv/bin/python tools/simulation/viewer.py live /path/to/events.ndjson --model so101
tools/simulation/.venv/bin/python tools/simulation/viewer.py play /path/to/events.ndjson --model so101
tools/simulation/.venv/bin/python tools/simulation/viewer.py play /path/to/events.ndjson --model so101 --render preview.png
```

- `--model so101` / `so102`（默认 so102）；`--mapping YOUR_MAP.json` 覆盖编码器映射。
- 它**永远不连电机**、不发命令；只显示日志。接受 controller event logs（replay/teleop/tuning 的
  `events.ndjson`），不接受 named pose JSON。
- 显示角度公式：`angle = referenceRadians + (counts − referenceCount) × radiansPerCount`；
  2048 是否等于 0° 取决于你的标定参考，**不是自动成立**；SO-101 默认假设 2048 时六个 URDF
  关节都是 0°（“reference pose assumed”，非硬件验证）。
- 按键：`1`–`6` 选电机、`G` 参考叠加、`C` 图表、`J` 关节标记、`M`/`R` measured/reference、
  `F` 画质、`H` 帮助。
- 本机 `mujoco` 只在 `tools/simulation/.venv` 里；窗口/GL 显示未验证（本机有 `DISPLAY=:1`）。

### 9.2 tuning（批量比较参数；只有 run 会动）【文档】

```sh
cd "$REPO"
cp tools/tuning/controller.example.json tools/tuning/controller.local.json
cp tools/tuning/example.json tools/tuning/plan.local.json
# 编辑 plan.local.json：把 "config" 设成 controller.local.json，
# 并改端口/ID/profiles/安全行程对/限位（示例值只是格式示意）

npm run tune -- inspect tools/tuning/plan.local.json    # 不连串口
npm run tune -- preflight tools/tuning/plan.local.json  # 读固件/校准/限位/健康/profiles，不改电机
npm run tune -- run tools/tuning/plan.local.json        # 会动电机
```

- 首次用 `"stage": "baseline"` 且 `"candidates": []`；调参顺序：
  baseline → gravity → velocity feedforward → P/D 与滤波 → 必要时 integral →
  acceleration/ramp → 组合运动 → validation。
- `stage` 限制可改字段：`velocity`→`velocityFeedforward`；`pid`→`kpQ8/kdQ8/velocityFilterQ8`；
  `integral`→`kiQ8/integralLimit`；`motion`→`accelerationLimit/rampTimeMs`。
- 不写 EEPROM；“no winning candidate is automatically installed”。默认正常结束恢复 baseline 并
  保持通电 hold；Ctrl+C 会尝试 torque-off，**打断前先支撑机构**。
- 每轮日志：`tools/tuning/logs/<run>/events.ndjson`、`summary.json`；
  分析/导出：
  ```sh
  npm run tune -- analyse tools/tuning/logs/RUN/events.ndjson
  node tools/tuning/cli.js extract tools/tuning/logs/RUN/events.ndjson > tools/tuning/logs/dataset.json
  node tools/tuning/cli.js fit tools/tuning/logs/dataset.json
  npm run tune -- export CONFIG.json NEW_DIRECTORY
  npm run tune -- apply NEW_DIRECTORY/controller.json
  ```
- 改动 profile 会**短暂释放该电机转矩**（“Changing a profile briefly releases that motor”），
  需要用可支撑的安全姿态。
- 线路上限：plan 会估算总线占用，达到 50% 名义容量就拒绝（“rejects requests at or above 50%
  nominal capacity”）。

### 9.3 diagnostics：总线延迟与静止遥测（只读）【文档】

```sh
cd "$REPO"
npm run bus-benchmark -- --port "$SERVO_PORT" --ids 1,2 --repetitions 1000
npm run bus-benchmark -- --list                       # 只列 case，不开串口
npm run telemetry -- --port "$SERVO_PORT" --ids 1,2 \
  --samples 1000 --interval-ms 20 --output tools/diagnostics/results/first-check
```

- bus-benchmark 默认只测 PING/READ；**`--include-writes` 才会写 RAM 寄存器 51–54**
  （文档：这些寄存器在其他固件上未定义，只在已验证兼容的舵机上用；结束/失败/正常中断会恢复原值，
  要求写应答开启）。
- telemetry 每次读寄存器 56 起的 17 字节，检查电压/温度突变、不合理读数、转矩关闭时的
  status/effort 非零等；默认电压窗口 **8–16 V**，用 `--voltage-min/--voltage-max` 按电源设置。
- 两者都**不使能转矩、不移动、不刷写、不保存设置**；用**新**输出目录（不会覆盖已有文件）；
  失败/异常读数会导致非零退出码。
- `tools/hw-diff-tests` 是专用测试台（会移动、替换设置/reset template），**装好的整臂不要跑全套**；
  只用离线 `npm run diff -- --list` 或 `npm run test:diff`。

## 10. 故障排查

| 症状 / 报错 | 可能原因 | 处理（命令为文档原样） |
| --- | --- | --- |
| `Error: No such file or directory, cannot open /dev/ttyACM0` | 端口不存在/没插/被容器隐藏/udev 未生成节点 | 宿主机 `ls -l /dev/ttyACM0`、`ls -l /dev/serial/by-id/`；拔插适配器；重载 udev（§2.3）。本会话容器内必然出现此错误【本机已验证】 |
| `Error: Permission denied, cannot open /dev/ttyACM0`（宿主机预期原文，【未验证】） | 当前用户不在 `dialout`、且无 udev `MODE="0666"` | 用 §2.2 加组并重新登录，或 §2.3 udev 规则（需 sudo） |
| 端口被占用 / 打开报 busy | 另一程序持有串口 | 关闭其他串口程序（文档要求）；可能包括串口终端/其他工具【未验证】 |
| `Servo ID 1 was not found; discovered: …` | ID 不对、端口不对、波特率不对 | 先 `npm run settings -- discover --port "$SERVO_PORT"`；试 `--baud 500000`（支持 1000000/500000/250000/128000/115200/76800/57600/38400）；discover 只扫指定波特率 |
| `Follower 1: extension v9 required` | 舵机还是原厂 3.10 | 先备份再按 §5 刷 v9；确认 `v9-feedback.js` 能过 |
| `ID 1: unusable stored position limits` | 限位为 0/相等/超范围 | 按 §6 标定（min<max、max≤32767、位置在范围内） |
| `ID 1: requires ordinary position mode and unit resolution` | `operationMode≠0` 或 `positionScalingDivisor≠1` | 用设置备份 restore（`npm run settings -- restore …`）恢复；不要在坏设置上继续动 |
| `ID 1: servo alarm 8` 等（alarm 数字） | 电压/传感器/温度/电流/角度/过载报警 | 报警位含义（`protocol/constants.js`）：`VOLTAGE=0x01, SENSOR=0x02, TEMPERATURE=0x04, CURRENT=0x08, ANGLE=0x10, OVERLOAD=0x20`。先断转矩/断电排查供电与温度，报警会阻止设置写入与校准 |
| `Follower 1: settings must be locked and no deferred write may be pending` | 设置未锁或写未完成 | 用 `settings calibrate`/`settings restore` 完成并上锁（结束时会 relock）；不要在半写状态启动 |
| `Follower 1: firmware did not arm the requested session: position … is outside saved limits …` | 上电时位置已在保存限位外 | 先手动把臂移回限位内再启动；**不要**改限位来绕过（上游明确不要 silently change limits） |
| `Follower 1: output readiness timeout` | 供电/报警/驱动未就绪 | 检查电源、`servoStatus`、报警；重试前先 `v9-feedback` |
| `Missing explicit RAM gain/effort profile for follower 1` | 配置里缺少该 ID 的 profile | 给每个 follower 提供 `profiles` 条目（或内联设置） |
| 标定 Check 列出现 `crosses zero` | 行程跨 0/4095 | 第 2 步无法保存；重选参考位姿（居中）后重跑；`reset N` 只清单个关节测量 |
| 标定行程太短 | 关节移动 <64 counts | 必须“至少 64 counts 且小于一整圈”；检查是否真的扫到两端 |
| 刷写后退出码 2（原厂） | 原厂固件有响应但设置变了 | **不要重刷**；按 §5.7 用 `settings.py restore` → power-cycle → `verify` |
| 刷写中断 / 舵机不响应 | 传输中断/变砖风险 | 只接该舵机，按 §5.6 `flash.py recover`（提示时 power-cycle，最多等 60 s）；恢复不保证成功 |
| `inspect` 报 manifest/校验错误 | 发布包不完整或来源不对 | 重新下 **Assets** 里的 ZIP（不要 Source code 归档），保持镜像与 `release.json` 同目录 |
| telemetry 大量 flagged | 电压/温度/读数异常 | 按 `--voltage-min/--voltage-max` 设对电源范围；查 `anomalies.jsonl`；不是固件故障的证明 |
| GitHub 下载报 SSL 证书错误 | 本机 CA 问题（已实测） | 修系统 CA 或换机器下载后拷贝；SSH 克隆可用 |

恢复总体顺序：**断电/断负载 → 只接目标舵机 → 检查供电与接线 → 确认 ID/波特率 → 必要时 recover →
恢复设置备份 → power-cycle → `settings.py verify` → 再标定/运动**。

## 11. 命令速查表

> 先设两个变量（按你的实际路径/端口改）：
>
> ```sh
> export REPO=/home/nepenthe/zmf/Paper/paper_ws/src/STS32XX-Firmware
> export SERVO_PORT=/dev/ttyACM0
> cd "$REPO"
> ```

### 安装与离线自检

```sh
npm ci
npm test                                      # 离线；本机 477 项全过
python3.12 -m venv tools/flash/.venv          # 本机变通；标准写法是 python3 -m venv
tools/flash/.venv/bin/python -m pip install -r tools/flash/requirements.txt
python3.12 -m venv tools/simulation/.venv
tools/simulation/.venv/bin/python -m pip install -r tools/simulation/requirements.txt
node host/servo-driver/examples/discover.js --help
node host/servo-driver/examples/v9-feedback.js --help
npm run settings -- --help
npm run tune -- --help
npm run diff -- --list
```

### 权限（宿主机、需要用户 sudo；仓库未记载）

```sh
sudo usermod -aG dialout "$USER"       # 之后注销重登
# 或 /etc/udev/rules.d/99-soarm101.rules:
# SUBSYSTEM=="tty", ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="55d3", MODE="0666", GROUP="dialout"
sudo udevadm control --reload-rules && sudo udevadm trigger
ls -l /dev/ttyACM0
```

### 只读检查 / 备份 / 标定

```sh
npm run settings -- discover --port "$SERVO_PORT"
node host/servo-driver/examples/discover.js "$SERVO_PORT"
node host/servo-driver/examples/v9-feedback.js "$SERVO_PORT" 1
npm run bus-benchmark -- --port "$SERVO_PORT" --ids 1 --repetitions 100
npm run telemetry -- --port "$SERVO_PORT" --ids 1 --samples 1000 --interval-ms 20 \
  --output tools/diagnostics/results/first-check

npm run settings -- backup --port "$SERVO_PORT" --id 1 --file tools/settings/backups/servo-1.json
tools/flash/.venv/bin/python tools/flash/settings.py backup \
  --port "$SERVO_PORT" --id 1 --file backups/servo-1-settings.json

npm run settings -- calibrate --port "$SERVO_PORT" --ids 1,2,3,4,5,6 \
  --file tools/settings/calibrations/arm.json
```

### 刷写 / 回滚（危险操作）

```sh
# 自定义 v9（发布包放 tools/flash/releases/custom/）
tools/flash/.venv/bin/python tools/flash/flash.py inspect \
  --manifest tools/flash/releases/custom/release.json
tools/flash/.venv/bin/python tools/flash/flash.py flash \
  --manifest tools/flash/releases/custom/release.json --port "$SERVO_PORT" --id 1

# 原厂 3.10（隔离该舵机；原厂启动可能改 ID 为 1）
tools/flash/.venv/bin/python tools/flash/flash.py flash \
  --manifest tools/flash/factory/release.json --port "$SERVO_PORT" --id 1

# 恢复不响应的舵机（按提示 power-cycle）
tools/flash/.venv/bin/python tools/flash/flash.py recover \
  --manifest tools/flash/factory/release.json --port "$SERVO_PORT" --id 1

# 回滚后修设置 + 验证
tools/flash/.venv/bin/python tools/flash/settings.py restore \
  --port "$SERVO_PORT" --id 1 --file backups/servo-1-settings.json
tools/flash/.venv/bin/python tools/flash/settings.py verify \
  --port "$SERVO_PORT" --id 1 --file backups/servo-1-settings.json
```

### 记录 / 回放 / 遥操作 / 调参 / 仿真

```sh
npm run record-poses -- --port "$SERVO_PORT" --ids 1,2,3,4,5,6
cp host/arm-control/profiles/so101/controller.json \
   host/arm-control/profiles/so101/controller.local.json   # 改 followerPort
npm run replay -- host/arm-control/profiles/so101/controller.local.json POSES.json
npm run replay -- host/arm-control/profiles/so101/controller.local.json POSES.json --run
npm run replay-legacy -- POSES.json --port "$SERVO_PORT"
npm run replay-legacy -- POSES.json --port "$SERVO_PORT" --run

cp tools/teleoperation/example.json tools/teleoperation/controller.local.json   # 改两个端口/ID
npm run teleoperate -- tools/teleoperation/controller.local.json
npm run teleoperate -- tools/teleoperation/controller.local.json --run
npm run replay -- tools/teleoperation/controller.local.json logs/motion/SESSION.ndjson --run

npm run tune -- inspect tools/tuning/plan.local.json
npm run tune -- preflight tools/tuning/plan.local.json
npm run tune -- run tools/tuning/plan.local.json
npm run tune -- apply NEW_DIRECTORY/controller.json

mkdir -p logs/motion
tools/simulation/.venv/bin/python tools/simulation/viewer.py live logs/motion --model so101
tools/simulation/.venv/bin/python tools/simulation/viewer.py play /path/to/events.ndjson --model so101
```

## 12. 本机环境核对（按任务要求）与未验证清单

### 12.1 实测环境【本机已验证】

| 项目 | 实测值 |
| --- | --- |
| 内核 / 发行版 | Linux 6.8.0-149-generic，Ubuntu 22.04（`lsb` 推断自 gcc/apt 版本，未单独跑 lsb_release） |
| Node / npm | v26.13.0 / 11.20.0（满足 `engines: node >= 20`） |
| Python | `python3` = 3.10.12（**无 ensurepip**）；`python3.12` = 3.12.16（可用，自带 pip 26.2.2） |
| 当前用户/组 | `uid=1000(nepenthe)`，组 `1000(nepenthe),65534(nogroup)`，**不在 dialout**；`dialout:x:20:` 无成员 |
| sudo | 存在但被禁用：`sudo: The "no new privileges" flag is set, which prevents sudo from running as root` |
| USB 适配器 | `1a86:55d3`，product `USB Single Serial`，serial `5C93131397`，driver `cdc_acm`，`/dev/ttyACM0`，by-id `/dev/serial/by-id/usb-1a86_USB_Single_Serial_5C93131397-if00` |
| 本会话 /dev | 看不到 `/dev/ttyACM0` 节点（受限容器）；`udevadm`/`SerialPort.list()` 仍能看到；open 报 ENOENT |
| npm 安装/测试 | `npm ci` 成功；`npm test` 477/477 通过；`serialport@13.0.0` 原生 binding 可用 |
| Python flash venv | `python3 -m venv` 失败（ensurepip 缺失）；`python3.12 -m venv` + pyserial 3.5 成功；`flash.py inspect`（custom/factory）成功 |
| 仿真 venv | python3.12 + `mujoco 3.14.0`/numpy 2.5.3 安装成功；`viewer.py --help` 正常；`DISPLAY=:1` |
| 固件工具链 | `gcc 11.4.0`、`make 4.3` 有；**`arm-none-eabi-gcc` 没有** → 不能本地编译固件（本任务也不需要） |
| 网络 | GitHub SSH（clone/ls-remote）可用；GitHub HTTPS 证书失败：`curl: (60) SSL certificate problem: unable to get local issuer certificate`；npm registry、PyPI 可用 |
| 上游提交 | **`c0797172c9097f2568d4d6f380a451accc15903e`**；tag `v0.1-preview` = `86d066ab2096b5f7e1dc6474ca50e48b70ce25c9` |

### 12.2 未验证 / 需要用户或真机确认的项

- **所有真机串口操作**：本会话无法打开 `/dev/ttyACM0`（容器 `/dev` 限制），§5–§9 的真机命令均未在硬件上执行。
- **串口权限具体表现**：`dialout` 组修法、`udev MODE="0666"` 规则、加入组后的权限位、
  `Permission denied` 错误原文——均需用户 sudo 后在宿主机验证。
- **电源规格/上电顺序/硬件急停/SO-ARM101 机械装配检查**：上游仓库未记载（属套件/LeRobot 官方资料），
  本手册只写了通用安全建议并标注。
- **CH343 型号名**：任务背景如此描述；本机只能确认 USB ID 与 `cdc_acm` 驱动，仓库文档从未提 CH343。
- **清报警/锁定设置的单独命令**：上游只说“用你常用的控制工具”；本工具链通过 calibrate/restore 上锁，
  未提供独立 CLI。
- **自定义 v9 固件的 legacy 版本寄存器值**：上游明确自定义固件可能保留与 3.10 相同的版本字节，
  判 v9 请用扩展 capabilities `ARMC` 9.0；legacy 读数是否仍为 3/10 →【未验证】。
- **官方 SO-101 profile + gravity model 与本机新标定臂的兼容性**：模型绑定原臂 calibration，
  preflight 会校验 `encoderCalibration`；不匹配时需删除 `gravityModel` 或重新拟合（见 §7.1）。
- **仿真窗口显示**（GL/X11）：未实际打开窗口验证；`--render preview.png` 未实际执行。
- **标定/遥操作/回放/调参在真实机构上的行为**：文档给出预期，但本会话无硬件可测。

### 12.3 关键文件路径（克隆根 = `$REPO`）

| 路径 | 作用 |
| --- | --- |
| `README.md` / `QUICKSTART.md` / `DETAILED_DOCUMENTATION.md` | 总览 / 快速上手 / 协议与配置细节（中文版在 `docs/i18n/zh-CN/`，机翻，未校审） |
| `host/servo-driver/README.md` | Node 驱动 API、v9 生命周期、示例脚本 |
| `host/servo-driver/examples/{discover,v9-feedback,v9-move}.js` | 只读发现 / 只读 v9 检查 / 单电机台架运动 |
| `host/servo-driver/registers/ControlTable.js` | 寄存器地址/编码/范围（读版本、位置、电压等） |
| `host/arm-control/README.md` | 共享控制器、重力补偿、控制行为与清理 |
| `host/arm-control/profiles/so101/controller.json` + `motor-1..6.json` | 官方 SO-101 参考 profile（含 gravityModel） |
| `host/arm-control/models/so101-upright-empty.json` | SO-101 重力模型（SO-102 用 `arm-upright-empty.json`） |
| `tools/settings/README.md`、`tools/settings/images/so101-reference-pose.png` | 发现/标定/备份；SO-101 参考位姿图 |
| `tools/flash/README.md`、`tools/flash/factory/release.json` | 刷写/恢复/原厂 3.10 manifest |
| `tools/teleoperation/README.md`、`tools/teleoperation/example.json` | leader-follower 接线/映射/配置示例 |
| `tools/poses/README.md` | 记录/回放/legacy 回放/会话回放 |
| `tools/tuning/README.md` + `example.json` + `controller.example.json` | 自动调参与日志 |
| `tools/diagnostics/README.md` | bus-benchmark / telemetry |
| `tools/simulation/README.md` | MuJoCo viewer 安装、模型、映射、按键 |
| `tools/hw-diff-tests/README.md` | 原厂 vs 自定义台架对比（危险，勿在整臂上跑全套） |
| `package.json` / `Makefile` | npm scripts / 固件构建入口 |
