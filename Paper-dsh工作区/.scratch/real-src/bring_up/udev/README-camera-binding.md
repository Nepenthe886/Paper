# 腕部相机 udev 绑定 `/dev/soarm101-camera`

把实体 SO-101 腕部 USB 相机的 **采集节点**（video4linux capture node）绑定到固定设备名
`/dev/soarm101-camera`，供 `real_camera` 节点和原有 UI 相机助手使用；`/dev/soarm101-camera`
是默认设备路径，因此装好规则后无需改节点参数、也不受 `/dev/videoN` 序号漂移影响。

## 设备事实（已在当前主机通过 sysfs / udevadm 核对）

| 项目 | 值 |
| --- | --- |
| 型号 / 厂商 | Sonix Technology `USB2.0_CAM1`（UVC） |
| USB VID:PID | `05a3:9230` |
| 序列号（`ID_SERIAL_SHORT` / `ATTRS{serial}`） | `USB2.0_CAM1`（通用字符串，不是唯一序列号） |
| 采集节点 | `/dev/video0`，`ATTR{index}=="0"`，`ID_V4L_CAPABILITIES=:capture:` |
| 元数据节点 | `/dev/video1`，`ATTR{index}=="1"`（不绑定，规则用 `ATTR{index}=="0"` 排除） |
| 当前 USB 路径 | USB 总线 1、端口 1、接口 1.0（`KERNELS=="1-1:1.0"`，`ID_PATH=pci-0000:0a:00.0-usb-0:1:1.0`） |
| 规则结果 | `SYMLINK+="soarm101-camera"`，`MODE="0666"`，`GROUP="video"`（本机 gid 44） |

## 主机安装（需要 root；本开发会话的 `/etc` 只读，无法代为安装）

在主机上进入 `real_bring_up` 包目录后执行：

```bash
# 1) 预览（不需要 root，不修改系统）：查看规则内容与将执行的命令
bash scripts/setup_camera_udev.sh --dry-run

# 2) 安装规则 + 重载 udev + 重新触发 video4linux + 自动验证
sudo bash scripts/setup_camera_udev.sh
```

脚本行为（可重复执行，幂等）：

1. 把 `udev/99-soarm101-camera.rules` 安装为 `/etc/udev/rules.d/99-soarm101-camera.rules`
   （若内容已相同则跳过覆盖）；**不会修改**已有的串口规则 `/etc/udev/rules.d/99-soarm101.rules`。
2. `udevadm control --reload-rules`
3. `udevadm trigger --subsystem-match=video4linux --action=add`（一般无需重新插拔）
4. `udevadm settle --timeout=10`
5. 等待并检查 `/dev/soarm101-camera`：打印 `ls -l`、解析目标、确认目标 `index == 0`；
   若未出现则打印排查步骤并以非 0 退出（通常重新插拔相机后再跑一次即可）。

预期成功输出类似：

```text
[camera-udev] SUCCESS: /dev/soarm101-camera is available
lrwxrwxrwx 1 root root 6 ... /dev/soarm101-camera -> video0
[camera-udev] resolves to: /dev/video0
[camera-udev] /dev/video0 mode=666 group=video
[camera-udev] verified: capture node (video4linux index 0) -> /dev/video0
```

如果执行后没有出现符号链接：先重新插拔相机，等 1–2 秒后再执行一次
`sudo bash scripts/setup_camera_udev.sh`。若相机插在其它 USB 口，当前规则（按序列号匹配）
仍然生效；只有同时接入两台同型号相机时才需要改用下面的端口规则。

## 安装后验证

```bash
# 符号链接是否存在、指向哪个 /dev/videoN
ls -l /dev/soarm101-camera
readlink -f /dev/soarm101-camera

# 确认它指向 capture 节点（index 0），且不是 metadata 节点（index 1）
cat /sys/class/video4linux/$(basename "$(readlink -f /dev/soarm101-camera)")/index   # 应为 0

# 权限/属组：应为 0666 root:video
stat -c '%n mode=%a owner=%U:%G' "$(readlink -f /dev/soarm101-camera)"

# （可选）列出 V4L2 设备，确认 video0 是 USB2.0_CAM1 的采集节点
v4l2-ctl --list-devices 2>/dev/null || true

# （可选）用 camera 节点做一次取流冒烟测试（需已安装 v4l2-utils / ffmpeg）
# v4l2-ctl -d /dev/soarm101-camera --list-formats-ext
# ffplay -f v4l2 -i /dev/soarm101-camera
```

`real_camera` 节点与 UI 相机助手默认设备即 `/dev/soarm101-camera`；启动相机节点前确认该
符号链接存在即可。若相机被拔掉，符号链接会消失；重新插入后 udev 会自动重新创建。

## 规则说明与取舍

安装后的规则（单行，完整内容见 `udev/99-soarm101-camera.rules`）：

```udev
SUBSYSTEM=="video4linux", KERNEL=="video*", ATTR{index}=="0", ATTRS{idVendor}=="05a3", ATTRS{idProduct}=="9230", ATTRS{serial}=="USB2.0_CAM1", MODE="0666", GROUP="video", SYMLINK+="soarm101-camera"
```

- **主规则按序列号（serial）匹配**：`ATTRS{idVendor}` / `ATTRS{idProduct}` / `ATTRS{serial}`
  取自视频节点的 USB 父设备；换 USB 口、换 hub、主机重新枚举总线后仍然生效。
- **已知限制**：该相机上报的序列号是通用的 `USB2.0_CAM1`，不是唯一序列号（`ID_SERIAL` 也只是
  `Sonix_Technology_Co.__Ltd._USB2.0_CAM1_USB2.0_CAM1`）。因此同一主机接入**两台同型号相机**
  时两条规则都会匹配并争用 `/dev/soarm101-camera`。只有一台腕部相机时，按序列号匹配最省心。
- **端口备选规则**（文件中已注释，按主机端口绑定）：若固定插在同一 USB 口且担心第二台同型号
  相机冲突，可注释掉主规则、取消该行注释后重装：
  `... KERNELS=="1-1" ...`（`1-1` = USB 总线 1、端口 1 的 USB 设备；当前 `ID_PATH` 为
  `pci-0000:0a:00.0-usb-0:1:1.0`）。
  注意：由于 `ATTRS{idVendor}`/`ATTRS{idProduct}`/`ATTRS{serial}` 匹配在 USB 设备父节点 `1-1`
  上，udev 要求同一规则里所有父设备匹配键命中**同一个**父设备，因此必须写 `KERNELS=="1-1"`，
  **不能**写接口名 `KERNELS=="1-1:1.0"`（已用 `udevadm test` 实测：后者与 ATTRS 键组合时不命中，
  前者命中；`KERNELS=="1-2"` 作为负例不命中）。也可以用
  `ENV{ID_PATH}=="pci-0000:0a:00.0-usb-0:1:1.0"` 替代 `KERNELS`（同样实测命中）。
  换 USB 口/换主机后用 `udevadm info -q property -p /sys/class/video4linux/video0 | grep -E 'ID_PATH|DEVPATH'`
  与 `udevadm info -q all -a -p /sys/class/video4linux/video0 | grep -B2 'KERNELS=='` 重新核对
  总线/端口号（例如变成 `2-1`）再改 `KERNELS`。
- **只绑定采集节点**：`ATTR{index}=="0"` 排除 `/dev/video1`（metadata 节点）；`KERNEL=="video*"`
  与 `SUBSYSTEM=="video4linux"` 限定到 V4L2 video 节点。
- **权限**：`MODE="0666"` + `GROUP="video"`（本机 `video` gid 44）；系统默认的 `uaccess` ACL
  仍会附加，不冲突。若希望更严格，可把 `MODE` 改为 `0660`（同组 `video` 用户仍可访问）。
- 规则文件名 `99-soarm101-camera.rules` 与现有串口规则 `99-soarm101.rules` 并存、互不影响
  （两者子系统不同：`video4linux` vs `tty`）。

## 排查

```bash
# 相机是否在线 / 当前视频节点
lsusb -d 05a3:9230
ls -l /dev/video* /dev/v4l/by-id/ 2>/dev/null

# udev 看到的属性（核对 VID/PID/serial/ID_PATH/capture 能力）
udevadm info -q property -p /sys/class/video4linux/video0 | \
  grep -E 'ID_VENDOR_ID|ID_MODEL_ID|ID_SERIAL_SHORT|ID_PATH|ID_V4L_CAPABILITIES'

# 新规则是否命中（应看到 99-soarm101-camera.rules 与 LINK 'soarm101-camera'）
udevadm test /sys/class/video4linux/video0 2>&1 | grep -E '99-soarm101-camera|soarm101-camera'

# 已安装规则内容
cat /etc/udev/rules.d/99-soarm101-camera.rules

# udev 守护进程日志
journalctl -u systemd-udevd -b | tail -50
```

- 若 udev 属性里 `ID_SERIAL_SHORT` 不是 `USB2.0_CAM1`（批次不同），修改规则中的
  `ATTRS{serial}=="..."`，重跑脚本。
- 若 `ID_VENDOR_ID` / `ID_MODEL_ID` 不同，说明不是这支相机，核对 `lsusb` 后调整规则。
- 若 `/dev/video0` 被占用或序号变化，`/dev/soarm101-camera` 仍解析到当前采集节点，不影响使用。
- 卸载规则（需要 root）：
  `sudo rm -f /etc/udev/rules.d/99-soarm101-camera.rules && sudo udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=video4linux --action=add`。

## 本会话验证范围（诚实声明）

- 已做：`bash -n` 语法检查；`--dry-run` 与帮助输出；非 root 拒绝行为；在私有挂载命名空间中用
  `udevadm test` 验证规则实际命中 video0（`GROUP 44`、`MODE 0666`、`LINK 'soarm101-camera'`，
  `DEVLINKS` 包含 `/dev/soarm101-camera`）且不命中 video1（metadata）；备选端口规则
  (`KERNELS=="1-1"`) 与 `ENV{ID_PATH}=="pci-0000:0a:00.0-usb-0:1:1.0"` 变体同样命中 video0，
  负例 `KERNELS=="1-2"` 不命中；正/负向字段与 `udevadm info` 属性逐项核对。
- **未做**：真实安装到 `/etc/udev/rules.d` 与在真实 `/dev` 上创建 `/dev/soarm101-camera`
  （本会话无 root、`/etc` 只读、`/dev` 无 video 节点；`udevadm test` 因 `/run/udev` 只读而无法
  真正创建链接，但规则匹配、权限/属组赋值与链接名均已由 udev 解析确认）。请按上面“主机安装”
  在真实主机执行并验证。
