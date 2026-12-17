# RealSense D435 驱动（paper_ws / ROS 2 Humble）

本目录是 Intel RealSense D435 在 `paper_ws` 中的完整驱动安装包：librealsense SDK + ROS 2
`realsense2_camera` wrapper 的源码、离线构建脚本、相机设备绑定规则与真机验证脚本。

- 安装日期：2026-12-17
- 目标主机：Ubuntu 22.04.5 LTS，内核 `6.8.0-149-generic`，ROS 2 Humble
- 相机：RealSense D435，摄像头序列号 `254622070861`（USB/ASIC 序列号 `350623020061`），
  固件 `5.17.0.10`，USB 3.2
- 已验证：SDK 枚举、彩色/深度/对齐深度/点云四路话题、真实帧内容、30 fps 帧率
- 安装位置：源码在本目录；编译产物在 `paper_ws/install`（`librealsense2`、`realsense2_camera` 等）
- 相机绑定：D435 由 ROS 驱动按序列号 `254622070861` 绑定（launch 默认），并提供
  `/dev/d435-color`、`/dev/d435-camera`、`/dev/d435-depth`、`/dev/d435-ir` 稳定别名；
  Sonix 腕部相机绑定到 `/dev/soarm101-camera`。D435 与 Sonix 可同时使用，互不占用同一设备节点。

## 1. 状态速览

| 项目 | 状态 |
| --- | --- |
| librealsense SDK v2.59.2 | 已编译安装到 `paper_ws/install/librealsense2`，V4L2 后端，无需打内核补丁 |
| realsense-ros v4.59.2（`realsense2_camera` / `_msgs` / `_description`） | 已编译安装到 `paper_ws/install` |
| 便捷启动包 `realsense_d435_bringup` | 已安装；`ros2 launch realsense_d435_bringup d435.launch.py` |
| 真机取流验证 | **通过**：彩色 30.03 Hz、深度 29.86 Hz（640×480），对齐深度与带 RGB 点云均有效 |
| 相机设备绑定 | **全部生效**：Sonix -> `/dev/soarm101-camera`；D435 -> ROS 按 serial `254622070861` 绑定，V4L2 别名 `/dev/d435-color`、`/dev/d435-camera`、`/dev/d435-depth`、`/dev/d435-ir` 已创建（见第 5 节） |
| udev 规则 | **已安装并验证**：`/etc/udev/rules.d/99-realsense-libusb.rules`（RealSense USB 权限）与 `99-d435-camera.rules`（D435 别名）；D435 USB 节点 `mode=666, group=plugdev` |
| 固件升级 | 未执行，保持原固件 `5.17.0.10` |
| 红外（IR）流 | 未验证；默认关闭 |

> 快速开始：`source .../RealSense_D435/env.bash`，然后
> `ros2 launch realsense_d435_bringup d435.launch.py`。

## 2. 目录结构

```text
RealSense_D435/
├── README.md                      # 本文档
├── env.bash                       # source 后加载 ROS 2 Humble + paper_ws 环境
├── librealsense/                  # Intel RealSense SDK v2.59.2 源码
├── realsense-ros/                 # ROS 2 wrapper v4.59.2 源码
├── realsense_d435_bringup/        # 本工作区新增的 D435 便捷启动包
├── third_party/
│   ├── diagnostic_updater/        # 4.0.7（ros2-humble 分支），源码内置
│   └── xacro/                     # 2.1.1，源码内置
├── udev/
│   ├── 99-realsense-libusb.rules  # RealSense USB 节点权限（官方规则）
│   └── 99-d435-camera.rules       # D435 视频节点稳定别名：/dev/d435-*
└── scripts/
    ├── build.sh                   # 构建 SDK + wrapper + bringup 到 paper_ws/install
    ├── verify.sh                  # 一键真机校验（SDK 枚举 + ROS 2 取流）
    ├── verify_d435.py             # verify.sh 的 Python 实现
    ├── check_camera_bindings.sh   # 只读检查 D435 + Sonix 的稳定设备绑定
    └── install_udev_rules.sh      # 以 sudo 安装 RealSense 权限 + D435 别名规则并校验
```

`paper_ws/install` 中新增的包：`librealsense2`、`diagnostic_updater`、`xacro`、
`realsense2_camera_msgs`、`realsense2_description`、`realsense2_camera`、
`realsense_d435_bringup`。原有 `bring_up` / `real_bring_up` 未改动。

## 3. 快速使用

### 3.1 加载环境

```bash
source /home/nepenthe/zmf/Paper/paper_ws/src/RealSense_D435/env.bash
```

`env.bash` 会加载 `/opt/ros/humble/setup.bash` 和 `paper_ws/install/setup.bash`。如果你的
shell 已经 `source` 过 `paper_ws/install/setup.bash`，效果相同；`env.bash` 只是方便切换。

### 3.2 启动 D435

```bash
ros2 launch realsense_d435_bringup d435.launch.py
```

默认配置：

- 节点：`/camera`
- 相机绑定：`serial_no` 默认 `254622070861`（本机 D435 的 RealSense 序列号）——驱动总是选中这台
  D435，不依赖 `/dev/videoN` 编号（`realsense2_camera` 不支持传 `/dev/videoN`，序列号就是它的
  稳定绑定方式）
- 彩色：`640x480 @ 30 fps`，`rgb8`
- 深度：`640x480 @ 30 fps`，`Z16`（单位 mm）
- 开启帧同步、对齐到彩色的深度图（`aligned_depth_to_color`）和带 RGB 的点云
- IR 关闭；`initial_reset=false`（启动快，不依赖 udev）

另一个终端中检查：

```bash
source /home/nepenthe/zmf/Paper/paper_ws/src/RealSense_D435/env.bash
ros2 topic list | grep '^/camera'
ros2 topic hz /camera/color/image_raw
ros2 topic hz /camera/depth/image_rect_raw
```

> D435 只能被一个进程占用。启动前请关闭其他正在使用 D435 的程序（例如另一个
> `realsense2_camera_node`、RealSense Viewer 或相机预览）；原有 `real_bring_up` 使用的是
> Sonix 腕部相机 `/dev/soarm101-camera`，与 D435 不冲突。D435 的 V4L2 稳定别名
> `/dev/d435-color`、`/dev/d435-depth`、`/dev/d435-ir` 见第 5 节；Sonix 绑定也是独立生效的。
> 两个相机可以同时运行（例如 `real_bring_up` 用 Sonix、另一个 launch 用 D435），只要每个
> 相机各自只有一个取流进程。

### 3.3 话题

| 话题 | 类型 | 说明 |
| --- | --- | --- |
| `/camera/color/image_raw` | `sensor_msgs/Image` | RGB 彩色图，`rgb8`，640×480@30，frame `camera_color_optical_frame` |
| `/camera/color/camera_info` | `sensor_msgs/CameraInfo` | 彩色相机内参（Realsense 出厂标定） |
| `/camera/depth/image_rect_raw` | `sensor_msgs/Image` | 16UC1 深度图，640×480@30，单位 mm，frame `camera_depth_optical_frame` |
| `/camera/depth/camera_info` | `sensor_msgs/CameraInfo` | 深度相机内参 |
| `/camera/aligned_depth_to_color/image_raw` | `sensor_msgs/Image` | 对齐到彩色像素坐标的深度图，16UC1，frame `camera_color_optical_frame` |
| `/camera/aligned_depth_to_color/camera_info` | `sensor_msgs/CameraInfo` | 对齐后深度的相机信息 |
| `/camera/depth/color/points` | `sensor_msgs/PointCloud2` | 带颜色点云，字段 `x,y,z,rgb`，单位 m |
| `/camera/color/metadata`、`/camera/depth/metadata` | `realsense2_camera_msgs` | 帧元数据 |
| `/camera/extrinsics/depth_to_color` | `realsense2_camera_msgs` | 深度→彩色外参 |
| `/tf_static` | `tf2_msgs/TFMessage` | `camera_link` 到各光学坐标系等的静态 TF |

`camera_info` 使用相机出厂标定；没有在本工作区重新做内参标定。使用前如果要用于测量，
建议自行做一次标定并检查精度。

### 3.4 启动参数

`realsense_d435_bringup/d435.launch.py` 暴露的常用参数：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `camera_name` | `camera` | 节点名，同时也是话题与坐标系的名称前缀；默认得到 `/camera/...` 与 `camera_*_frame` 坐标系。修改后话题前缀和 frame_id 会随之改变（`verify.sh` 只校验默认值） |
| `serial_no` | `254622070861` | 绑定的 RealSense 相机序列号（`rs-enumerate-devices` 的 Serial Number）；换用另一台 D435 时改成新相机的序列号 |
| `color_profile` | `640x480x30` | 彩色 `<宽>x<高>x<帧率>` |
| `depth_profile` | `640x480x30` | 深度 `<宽>x<高>x<帧率>` |
| `enable_pointcloud` | `true` | 是否发布 `/camera/depth/color/points` |
| `enable_align_depth` | `true` | 是否发布对齐深度图 |
| `enable_sync` | `true` | 是否开启深度/彩色帧同步 |
| `enable_infra` | `false` | 是否开启两路红外流（未在本次验证中启用） |
| `initial_reset` | `false` | 启动时是否硬件复位；需要 USB 写权限（建议先装 udev 规则） |
| `log_level` | `info` | realsense2_camera 日志级别 |

示例：

```bash
# 只输出彩色 + 深度，不需要点云/对齐，节省带宽
ros2 launch realsense_d435_bringup d435.launch.py \
  enable_pointcloud:=false enable_align_depth:=false

# 高分辨率彩色（该 profile 在 rs-enumerate-devices 中列出，本次未实测帧率）
ros2 launch realsense_d435_bringup d435.launch.py color_profile:=1280x720x30

# 换用另一台 D435 时，绑定到新相机的 RealSense 序列号（从 rs-enumerate-devices 获取）
ros2 launch realsense_d435_bringup d435.launch.py serial_no:=<新相机序列号>
```

如果需要自定义命名空间或其他上游参数，可直接启动 `realsense2_camera`：

```bash
ros2 launch realsense2_camera rs_launch.py camera_namespace:=/ camera_name:=camera \
  enable_color:=true enable_depth:=true align_depth.enable:=true pointcloud.enable:=true
```

> 注意：在这个 ROS 2 / launch 版本中，命令行传空命名空间 `camera_namespace:=''` 会被
> launch 参数解析器报 `malformed launch argument`；用 `camera_namespace:=/` 或使用
> `realsense_d435_bringup` 的 launch 文件（内部用空/根命名空间）即可。

## 4. 重新构建

```bash
cd /home/nepenthe/zmf/Paper/paper_ws/src/RealSense_D435
bash scripts/build.sh            # 增量构建（只构建 RealSense 相关包）
bash scripts/build.sh --clean    # 先清理 RealSense 的 build/install 目录再构建
```

- 构建目标：`librealsense2`、`diagnostic_updater`、`xacro`、`realsense2_camera_msgs`、
  `realsense2_description`、`realsense2_camera`、`realsense_d435_bringup`。
- 脚本使用 `-DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=OFF`，并设置 `MAKEFLAGS=-j8`。
- 另外用默认参数（不传 `-DBUILD_TESTING=OFF`）在 `/tmp` 隔离工作区构建同一组 7 个包也成功，
  因此在 `paper_ws` 中直接运行普通的 `colcon build` 亦可；日常仍建议用 `scripts/build.sh`，
  避免误编译整个工作区。
- 构建日志中的以下两条属于已知无害提示：
  - `librealsense2` 安装时的 `/sbin/ldconfig.real: 无法创建临时缓存文件 /etc/ld.so.cache~`
    —— 当前用户无 root，运行期依靠 `paper_ws/install` 的 `LD_LIBRARY_PATH`，不影响使用；
  - `xacro` 的 `SetuptoolsDeprecationWarning: setup.py install is deprecated`。

### 4.1 为什么源码内置了 `diagnostic_updater` 和 `xacro`

本机没有安装 `ros-humble-diagnostic-updater` 和 `ros-humble-xacro`，且当前安装会话没有 root
权限执行 `apt`。`realsense2_camera` 构建硬依赖 `diagnostic_updater`，`realsense2_description`
运行依赖 `xacro`，所以从源码把两者放在 `third_party/`：`diagnostic_updater 4.0.7`（ros2-humble
分支）、`xacro 2.1.1`，随本工作区一起编译进 `paper_ws/install`。以后如果系统安装了同名 apt
包，overlay 中的这两个版本会优先被加载，不会冲突。

### 4.2 对上游源码的改动

为了在当前无 root、网络不稳定的环境下可重复地离线构建，做了以下最小改动：

1. `librealsense/CMake/lrs_options.cmake`：把以下选项默认值改为 `OFF`：
   `BUILD_EXAMPLES`、`BUILD_GRAPHICAL_EXAMPLES`、`BUILD_GLSL_EXTENSIONS`、
   `BUILD_ROSBAG2`、`CHECK_FOR_UPDATES`、`ENABLE_AI_ASSISTANT`、`ENABLE_STATS`、
   `ENABLE_CCACHE`。保留 SDK 库与 `rs-enumerate-devices` 等工具，保留 Linux V4L2 后端。
   因此不需要 OpenGL/GLFW，也不会在配置时下载 sqlite/fastcdr。
2. `librealsense/CMake/external_json.cmake`：优先使用内置的
   `librealsense/third-party/nlohmann_json`（v3.12.0），避免从 GitHub 克隆失败；如果该目录
   被删除，仍回退到上游的下载逻辑。
3. `realsense-ros/realsense2_rgbd_plugin/` 下放置了 `COLCON_IGNORE`：这是可选的 RViz RGBD
   插件，本次不构建（源码保留）。
4. 新增 `realsense_d435_bringup/` 启动包。

其他上游文件（包括 realsense-ros 的 CMake/源码）未改动。`librealsense` 使用默认 V4L2
后端，**没有启用 `FORCE_RSUSB_BACKEND`**：在本机内核 6.8 上，V4L2 已经能提供 Z16 深度、
IR 与元数据节点，真机深度/彩色取流已验证。若以后内核更新导致 V4L2 深度不可用，可改用
RSUSB 后端（需配合 udev 规则）重新编译。

### 4.3 第三方文件与版本

| 组件 | 版本 / 来源 |
| --- | --- |
| librealsense | v2.59.2，https://github.com/IntelRealSense/librealsense （现重定向到 realsenseai/librealsense） |
| realsense-ros | 4.59.2，https://github.com/IntelRealSense/realsense-ros （现重定向到 realsenseai/realsense-ros） |
| diagnostic_updater | 4.0.7，ros/diagnostics `ros2-humble` 分支，仅 `diagnostic_updater/` 子目录 |
| xacro | 2.1.1，ros/xacro 标签 `2.1.1` |
| nlohmann/json | 3.12.0，随 librealsense 离线构建使用 |

## 5. 相机设备绑定与 udev 规则（D435 + Sonix 腕部相机）

### 5.1 绑定方案

| 相机 | 稳定设备路径 | 说明 |
| --- | --- | --- |
| D435 | `/dev/d435-color` | RGB 采集节点（UVC 接口 03，V4L2 index 0），可用于 V4L2/OpenCV 直连 |
| D435 | `/dev/d435-camera` | `/dev/d435-color` 的别名，相机级名称，语义对应 `/dev/soarm101-camera` |
| D435 | `/dev/d435-depth` | 深度 Z16 采集节点（UVC 接口 00，V4L2 index 0） |
| D435 | `/dev/d435-ir` | 红外采集节点（UVC 接口 00，V4L2 index 2） |
| Sonix 腕部 | `/dev/soarm101-camera` | 腕部 RGB 采集节点，`real_camera` 节点的默认设备 |

- **D435 的 ROS 2 驱动按 RealSense 序列号绑定**：`d435.launch.py` 的 `serial_no` 默认
  `254622070861`，总是选中这台 D435，不依赖 `/dev/videoN` 编号，也不使用 `/dev/d435-*`
  路径（`realsense2_camera` 不支持传 `/dev/videoN`；librealsense 内部仍用 `/dev/video*`）。
  `/dev/d435-*` 别名用于 V4L2/OpenCV 直连、v4l2 工具或需要稳定路径的场景。
- **Sonix 腕部相机**由 `real_bring_up` 的 `99-soarm101-camera.rules` 绑定到
  `/dev/soarm101-camera`，`real_camera` 节点默认即使用该路径；原有 `real_bring_up` 的用法不变。
- 两个相机是不同 USB 设备，节点互不重叠，**可以同时运行**；但每个相机各自只能被一个取流
  进程占用。
- D435 的 metadata 节点不做别名，仍为 `/dev/videoN`；`/dev/d435-*` 只指向采集节点。
- 权限：D435 采集节点与 Sonix 一样设置为 `MODE=0666, GROUP=video`，D435 的 USB 设备节点由
  `99-realsense-libusb.rules` 设置为 `0666/plugdev`。

### 5.2 当前状态（2026-12-17 安装后实测）

- **Sonix 绑定已生效**：`/etc/udev/rules.d/99-soarm101-camera.rules` 已安装，
  `/dev/soarm101-camera -> /dev/video6`（当前枚举；重新插拔后编号可能变化，以
  `readlink -f /dev/soarm101-camera` 为准）。
- **D435 serial 绑定已生效**：`d435.launch.py` 默认 `serial_no=254622070861`，
  启动日志确认 `Device Serial No: 254622070861`。
- **D435 udev 规则已安装并生效**（经用户授权、通过 `pkexec` 以 root 安装）：
  - `/etc/udev/rules.d/99-realsense-libusb.rules`
  - `/etc/udev/rules.d/99-d435-camera.rules`
  - 当前枚举：`/dev/d435-color`、`/dev/d435-camera` -> `/dev/video4`；
    `/dev/d435-depth` -> `/dev/video0`；`/dev/d435-ir` -> `/dev/video2`
    （`/dev/videoN` 编号可能随重新枚举变化，`/dev/d435-*` 别名不变）；
  - D435 USB 节点 `/dev/bus/usb/006/009` 权限为 `mode=666, group=plugdev`；
  - 功能验证：`/dev/d435-color` 用 OpenCV 取到 640×480 彩色帧；`/dev/d435-depth` 用
    V4L2 取到 Z16 深度帧（640×480，有效深度约 62%）；`/dev/d435-ir` 为 GREY 等 IR 格式。
- 检查命令 `bash scripts/check_camera_bindings.sh` 当前全部 `PASS`。

### 5.3 安装规则

```bash
cd /home/nepenthe/zmf/Paper/paper_ws/src/RealSense_D435
bash scripts/install_udev_rules.sh --dry-run     # 可选：预览，无需 root
sudo bash scripts/install_udev_rules.sh          # 安装 RealSense 权限 + D435 别名规则并校验
```

> 本机已于 2026-12-17 执行过该安装并验证通过（通过系统密码框以 root 权限执行）；以下步骤
> 用于重装、换相机或把规则部署到新主机时参考。

脚本会：

1. 安装两个 D435 规则文件（已有且内容不同的文件先备份为 `*.bak.<时间戳>`）：
   - `udev/99-realsense-libusb.rules` -> `/etc/udev/rules.d/99-realsense-libusb.rules`
     （D435 USB 设备节点权限，来自 librealsense 官方规则）；
   - `udev/99-d435-camera.rules` -> `/etc/udev/rules.d/99-d435-camera.rules`
     （`/dev/d435-color`、`/dev/d435-camera`、`/dev/d435-depth`、`/dev/d435-ir`）；
2. 执行 `udevadm control --reload-rules`，对 Intel USB 设备和所有 `video4linux` 设备触发
   udev 事件，再 `udevadm settle`；
3. 调用 `scripts/check_camera_bindings.sh --d435-only` 校验 D435 别名和 USB 权限（最多重试
   5 次）；若仍未生效，会提示重新插拔 D435 后再运行 `check_camera_bindings.sh`；
4. 最后报告 Sonix `/dev/soarm101-camera` 状态；**不会修改** Sonix 或电机串口的规则。

如果 Sonix 绑定缺失，单独安装它（属于 `real_bring_up`）：

```bash
sudo bash /home/nepenthe/zmf/Paper/paper_ws/src/real/bring_up/scripts/setup_camera_udev.sh
```

> 不需要改动内核模块或 DKMS；udev 规则与相机取流相互独立。`--dry-run` 会列出当前
> `/dev/d435-*`、`/dev/soarm101-camera` 状态和 D435 USB 节点权限。

### 5.4 检查绑定

```bash
cd /home/nepenthe/zmf/Paper/paper_ws/src/RealSense_D435
bash scripts/check_camera_bindings.sh            # 同时检查 D435 和 Sonix
bash scripts/check_camera_bindings.sh --d435-only
bash scripts/check_camera_bindings.sh --sonix-only
```

脚本是只读的，不需要 root。它解析每个符号链接，核对 `udevadm info` 的
vendor/product/serial、`ID_USB_INTERFACE_NUM`、V4L2 `index` 和 `:capture:` 能力，并检查：

- `/dev/d435-color` 与 `/dev/d435-camera` 指向同一个 RGB 采集节点（interface 03, index 0）；
- `/dev/d435-depth`（interface 00, index 0）与 `/dev/d435-ir`（interface 00, index 2）指向
  不同节点；三个采集别名互不重复；
- D435 的 USB 设备节点为 `mode=666`（或 `660`）且 group 为 `plugdev`；
- `/dev/soarm101-camera` 是 Sonix 的采集节点（vendor `05a3`、product `9230`、serial
  `USB2.0_CAM1`、index 0），且与 D435 节点不重叠。

本机在规则安装完成后已运行该检查，D435 与 Sonix 两部分全部 `PASS`。如果在一个全新环境里
尚未安装 D435 规则，D435 部分会报“别名不存在/USB 权限不符”，Sonix 部分应通过；先运行 5.3
的安装脚本即可。若 D435 仍失败，重新插拔 D435 再试。

### 5.5 规则细节与替换相机

- `udev/99-d435-camera.rules` 使用 `ID_VENDOR_ID=8086`、`ID_MODEL_ID=0b07`、
  `ID_SERIAL_SHORT=350623020061`（D435 的 USB/ASIC 序列号）以及
  `ID_USB_INTERFACE_NUM`（`00` = 深度/IR，`03` = RGB）和 `ATTR{index}`（深度 0、IR 2）匹配。
  它不依赖 USB 总线/端口号，因此换 USB 口后别名仍有效；也不依赖 `/dev/videoN` 序号。
- **注意两个序列号的区别**：`rs-enumerate-devices` / ROS 驱动显示的是 RealSense 序列号
  `254622070861`，而 sysfs/udev 的 `ID_SERIAL_SHORT` 是 `350623020061`。ROS launch 用前者，
  udev 规则用后者。
- **换一台 D435** 时需要同时更新两处：`d435.launch.py` 的 `serial_no` 默认值（或每次传
  `serial_no:=`），以及 `udev/99-d435-camera.rules` 里的 `ID_SERIAL_SHORT`，然后重新安装规则。
  新的 USB 序列号可用
  `udevadm info -q property -p /sys/class/video4linux/video0 | grep -E 'ID_SERIAL_SHORT|ID_MODEL_ID'`
  查询。
- Sonix 规则的 `ATTRS{serial}=="USB2.0_CAM1"` 是该型号的通用字符串，不是唯一序列号；只有一台
  Sonix 腕部相机时没有问题，多台同型号时需按 USB 端口规则选择（详见
  `../real/bring_up/udev/README-camera-binding.md`）。
- 规则匹配已先用 `udevadm test` 在私有挂载命名空间中核对（此时 `/dev` 只读，未真正创建
  链接）：video0 -> `d435-depth`、video2 -> `d435-ir`、video4 -> `d435-color` +
  `d435-camera`；metadata 节点（video1/3/5）不匹配。随后实际以 root 安装并触发 udev，
  上述别名均已创建并通过 `check_camera_bindings.sh` 校验。

## 6. 真机验证结果

### 6.1 一键校验

```bash
source /home/nepenthe/zmf/Paper/paper_ws/src/RealSense_D435/env.bash
bash /home/nepenthe/zmf/Paper/paper_ws/src/RealSense_D435/scripts/verify.sh
```

`verify.sh` 会：

1. 用 `rs-enumerate-devices` 确认 D435 在线并打印序列号/固件/USB 速率；
2. 在隔离的 `ROS_DOMAIN_ID=77`（`ROS_LOCALHOST_ONLY=1`）中启动
   `realsense_d435_bringup d435.launch.py`，不会干扰你当前运行的机器人节点；
3. 订阅并校验彩色、深度、对齐深度、点云四路话题的大小、编码、有效深度像素、帧率；
4. 自动关闭自己启动的进程组（`--domain-id` 可改域，`--timeout` 可改等待时间）。

> 该脚本需要能访问相机设备，请在你的普通桌面终端运行，不要在受限沙箱里运行。如果检测到
> 已有 `realsense2_camera_node` 进程占用相机，脚本会直接提示并退出，避免抢占。
>
> 设备绑定（`/dev/d435-*`、`/dev/soarm101-camera`）的只读检查使用第 5.4 节的
> `scripts/check_camera_bindings.sh`，它不启动相机进程、不依赖 ROS。

### 6.2 实测结果（2026-12-17 12:59，最终通过的校验）

```text
ROS_DISTRO=humble, ROS_DOMAIN_ID=77, workspace=/home/nepenthe/zmf/Paper/paper_ws
SDK 识别 RealSense D435: serial=254622070861, firmware=5.17.0.10, USB=3.2
彩色图像: 640x480 rgb8, frame=camera_color_optical_frame,
          RGB mean=[118.66, 113.33, 106.64], std=[61.8, 64.86, 67.38]
深度图像: 640x480 16UC1, valid=79.5%, median=441.0mm, p10=281.0mm, p90=1781.0mm
对齐深度: 640x480 16UC1, valid=85.34%, median=364.0mm, p10=285.0mm, p90=1220.0mm
点云: frame=camera_depth_optical_frame, points=105382x1, point_step=20,
      bytes=2107640, fields=['rgb','x','y','z']
彩色帧率: 30.03 Hz（6 s 窗口）
深度帧率: 29.86 Hz（6 s 窗口）
结果: PASS
```

- 上面的亮度/深度统计取决于相机当时的场景与光照，仅作“有真实数据”的证据。
- 该次校验使用 `d435.launch.py` 默认配置：serial 绑定 `254622070861`，点云带 `rgb` 字段
  （`verify.sh` 从本次起要求点云包含 `rgb`，以防纹理流配置回退）。
- 另在 2026-12-17 12:27 的独立 `rs_launch.py` 测试中，`ros2 topic hz` 测得彩色/深度均为
  约 29.98 Hz；随后的订阅测试收到有效的对齐深度与点云帧。
- 验证使用相机当前连接：USB Bus 6 Port 2，`Lsusb` 为 `8086:0b07`，USB 3.2 速率。

### 6.3 已知启动告警（不影响取流）

在该 D435（固件 `5.17.0.10`）上，同时启用彩色 + 深度时，**部分启动**约 2 秒后日志会出现
一次以下 WARN：

```text
[WARN] [camera]: XXX Hardware Notification:Depth stream start failure,1.79748e+12,Error,Hardware Error
[WARN] [camera]: Hardware Notification:Depth stream start failure,1.79748e+12,Error,Hardware Error
```

部分启动还会出现一条：

```text
ERROR ... (global_timestamp_reader.cpp:432) Error during time_diff_keeper polling: get_xu(ctrl=1) failed! Last Error: Device or resource busy
```

实测情况：仅深度或仅彩色启动（各观察 10 s）时**没有**出现上述告警；彩色+深度同时启动时，
多数运行会出现一次上述告警（有时伴随一次 `get_xu ... Device or resource busy` ERROR），
也有运行完全不出现（例如 12:43 的一次校验）。出现告警的运行中，彩色/深度仍稳定在约 30 Hz、
帧数据有效、`verify.sh` 通过（包括 12:59 的最终校验）。它们目前判断为该固件在彩色+深度
同时启动瞬间的启动通知/控制传输竞争，不构成功能故障。若你观察到告警**反复出现**、帧率
下降或话题中断，请按第 7 节检查 USB 供电/线缆/其他占用进程，并可尝试 `initial_reset:=true`
或更换 USB 3 口后重试。

### 6.4 双相机同时取流（短时验证）

在 D435 绑定规则安装完成、Sonix `/dev/soarm101-camera` 已生效后，同时启动：

- D435：`ros2 launch realsense_d435_bringup d435.launch.py`（serial `254622070861`）
- Sonix：`ros2 run real_bring_up real_camera --ros-args -p device:=/dev/soarm101-camera ...`

用 ROS 订阅同时检查 `/camera/color/image_raw`、`/camera/depth/image_rect_raw` 和
`/real_camera/image_raw`（约 5 s 窗口）：三路都持续收到有效帧，D435 彩色/深度约 30 Hz，
Sonix 腕部图像约 20 Hz。单独运行 `real_camera` 并用 `ros2 topic hz` 测量也约为 20.07 Hz，
说明该帧率是 Sonix/`real_camera` 当前本身的表现，不是双相机并发导致的；本次未做 Sonix
帧率调优。两路话题互不冲突，退出后无残留进程。未做长时间并发压力测试。

## 7. 故障排查

| 现象 | 处理 |
| --- | --- |
| `lsusb -d 8086:0b07` 无输出 | 检查 USB 线/口（必须 USB 3 口以获得完整带宽）；换线/重插；`dmesg` 或 `journalctl -k` 查看 USB 错误 |
| `rs-enumerate-devices` 找不到 D435 | 先 `source env.bash`；确认没有其他进程占用；`sudo bash scripts/install_udev_rules.sh` 后重插再试 |
| 启动时报 `Device or resource busy` / `xioctl(VIDIOC_S_FMT) failed` | 通常是有另一个 `realsense2_camera_node`、RealSense Viewer、相机预览等占用 D435。`pgrep -af realsense2_camera_node` 找到并关闭；确保同一时刻只有一个取流进程。多个残留节点会互相抢占，甚至导致相机反复重新枚举 |
| 启动时报 `Failed to start device` 或 `The device has been disconnected` | 先关闭其他占用者；再检查 USB 3 口/线缆/供电；可尝试 `initial_reset:=true`（需 USB 写权限，建议先装 udev 规则）；重新插拔 |
| `ros2 topic list` 没有 `/camera/*` | 确认已 `source env.bash`；确认 launch 仍在运行（没有提前退出）；用 `ros2 node list` 看 `/camera`；检查 `ROS_DOMAIN_ID` 与订阅端是否一致 |
| 帧率低或掉帧 | 用 `rs-enumerate-devices` 看 `Usb Type Descriptor` 是否为 3.x；确认插在 USB 3 口、使用合规线缆；关闭其他 USB 带宽大户；尝试降低分辨率或关闭点云/对齐 |
| 图像很暗 | D435 自动曝光需要几秒收敛，稍等再看；避免镜头遮挡/强光直射；检查曝光参数 |
| 画面上下颠倒/镜像 | 本驱动不做画面翻转；按实际安装方向在后续节点里处理，或修改 launch 参数/增加图像处理 |
| 启动后出现 `Hardware Notification:Depth stream start failure` | 见 6.3：单次出现且数据正常时可忽略；反复出现时按本表检查供电和占用 |
| `/dev/d435-color` 等别名不存在 | 先运行 `bash scripts/check_camera_bindings.sh`。若规则被移除或未安装，执行 `sudo bash scripts/install_udev_rules.sh`；安装后若仍缺失，重新插拔 D435，再运行一次检查。确认规则中的 `ID_SERIAL_SHORT=350623020061` 与当前相机一致（换过相机时需更新，见 5.5） |
| `/dev/soarm101-camera` 不存在 | 该绑定由 `real_bring_up` 管理：`sudo bash ../real/bring_up/scripts/setup_camera_udev.sh`；也可用 `bash scripts/check_camera_bindings.sh --sonix-only` 检查 |
| 启动 D435 时报找不到相机 serial `254622070861` | launch 的 `serial_no` 默认绑定这台 D435；换相机时传入新相机的 RealSense 序列号（`rs-enumerate-devices` 的 Serial Number）；同时更新 udev 规则中的 USB 序列号（见 5.5） |
| 想同时使用 D435 和 Sonix 腕部相机 | 两个相机是独立 USB 设备，可以同时运行；D435 用 `/camera/*`，Sonix 用 `/dev/soarm101-camera` 和 `/real_camera/*`。不要用同一个相机起两个取流进程 |
| 升级内核后深度打不开 | 本安装依赖内核 V4L2 的 D435 深度/元数据支持；可改用 RSUSB 后端（`-DFORCE_RSUSB_BACKEND=ON`）重新编译 librealsense，并安装 udev 规则 |
| 想重新构建 | `bash scripts/build.sh`；日志里的 `ldconfig`/`SetuptoolsDeprecationWarning` 提示无害 |

查看/清理相机进程时请只操作 RealSense 相关进程，不要误杀机器人其他节点：

```bash
pgrep -af realsense2_camera_node
ros2 node list | grep -E 'camera|realsense'
```

## 8. 未做 / 限制

- **udev 规则已安装，但重装/换相机仍需要 root**：2026-12-17 已通过系统密码框（pkexec）
  安装 `/etc/udev/rules.d/99-realsense-libusb.rules` 和 `99-d435-camera.rules`，并用
  `check_camera_bindings.sh` 验证 D435/Sonix 绑定；在别的机器或重装系统后需要重新执行
  `sudo bash scripts/install_udev_rules.sh`。
- **并发/长时间压力测试有限**：已做约 5 s 的双相机同时取流验证（D435 彩色/深度 + Sonix
  `/real_camera/image_raw` 均持续收到有效帧，D435 约 30 Hz、Sonix 约 20 Hz；Sonix 单独
  运行也约 20 Hz）；未做长时间稳定性、USB 带宽或 CPU 压力测试，也未针对 Sonix 做帧率
  调优。同时使用时的实际负载请在你的场景中确认。
- **未升级固件**：保持 `5.17.0.10`；未执行 `rs-fw-update`，以免引入风险。升级前请确认供电与
  USB 连接，并先安装 udev 规则。
- **IR 流未验证**：`enable_infra:=true` 未在本次会话中取流测试。
- **其他分辨率/帧率未逐一验证**：默认 640×480×30 已验证；`rs-enumerate-devices` 列出的
  其他 D435 profile 可用，但高分辨率/高帧率下的带宽与实际帧率需在你的场景中确认。
- **RViz RGBD 插件未构建**：`realsense2_rgbd_plugin` 被 `COLCON_IGNORE` 排除；直接使用
  `rviz2` 订阅 Image/PointCloud2 即可，如需该插件可单独移除忽略文件后构建。
- **未做相机内参/外参标定**：`camera_info` 使用出厂标定；用于测量/投影前建议按你的安装
  方式重新标定。
- **未修改原有机器人 launch**：`real_bring_up` 仍使用 Sonix 腕部相机；D435 作为独立的
  `/camera/*` 话题源，可按需在后续 launch 中接入。
- 本次测试使用了临时提权沙箱访问 `/dev` 和运行真机校验；在你的普通桌面终端中，权限来自
  桌面 ACL/udev，`verify.sh` 可直接运行。

## 9. 相关文件

- 启动文件：[`realsense_d435_bringup/launch/d435.launch.py`](realsense_d435_bringup/launch/d435.launch.py)
- 构建脚本：[`scripts/build.sh`](scripts/build.sh)
- 校验脚本：[`scripts/verify.sh`](scripts/verify.sh) / [`scripts/verify_d435.py`](scripts/verify_d435.py)
- 绑定检查脚本：[`scripts/check_camera_bindings.sh`](scripts/check_camera_bindings.sh)
- D435 别名规则：[`udev/99-d435-camera.rules`](udev/99-d435-camera.rules)
- RealSense USB 权限规则：[`udev/99-realsense-libusb.rules`](udev/99-realsense-libusb.rules)
- udev 安装脚本：[`scripts/install_udev_rules.sh`](scripts/install_udev_rules.sh)
- Sonix 腕部相机规则/说明：`../real/bring_up/udev/99-soarm101-camera.rules`、
  `../real/bring_up/udev/README-camera-binding.md`、`../real/bring_up/docs/CAMERA.md`
