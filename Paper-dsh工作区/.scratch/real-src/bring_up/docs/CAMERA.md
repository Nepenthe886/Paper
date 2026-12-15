# 真机腕部相机替换仿真腕部相机（real_camera / udev / RViz）

本文说明 `real_bring_up` 中“关闭仿真手腕相机 + 在 RViz2 中显示真机相机画面”的实现。
对应需求：

> 把 RViz2 里的仿真机械臂手腕部位相机关闭；目前已经接入相机，请做串口绑定，
> 并且在 RViz2 中仿真摄像头画面对其进行替换。

## 1. 结果概览

| 项目 | 默认行为 |
| --- | --- |
| 仿真手腕相机（Gazebo sensor + `libgazebo_ros_camera.so`） | **关闭**：通过 real launch 启动时，仿真 URDF 的 `wrist_camera` sensor 块被移除；不再发布 `/wrist_camera/image_raw`、`/wrist_camera/camera_info` |
| 仿真手腕相机模型/安装座（`wrist_camera_link`、`wrist_camera_mount_link` 网格与 TF） | **保留**（只关闭相机传感器与画面，不改变机械臂外观/TF；如需要隐藏网格可另改） |
| 真机相机 | USB UVC 相机（Sonix `USB2.0_CAM1`，`05a3:9230`），udev 绑定到 `/dev/soarm101-camera` |
| 真机相机节点 | C++ `real_camera`（OpenCV V4L2 采集）→ `/real_camera/image_raw`（rgb8）+ `/real_camera/camera_info` |
| RViz2 | 由 `real_bring_up` 启动，使用 `config/so101_real.rviz`；左下角 “Real Wrist Camera” 面板显示 `/real_camera/image_raw`（原 “Wrist Camera” 面板被替换） |
| 仿真包 `bring_up` | **未修改**；直接运行仿真包自身 launch 时仍保留原仿真手腕相机 |

只改 real launch 的 URDF 副本：读安装目录的 `bring_up/robot/so101_new_calib_camera.urdf`，
正则匹配并删除**唯一**包含 `<sensor name="wrist_camera" type="camera">` 的
`<gazebo reference="wrist_camera_link">...</gazebo>` 块，写临时文件
`/tmp/so101_no_wrist_camera_<pid>.urdf`，通过 `urdf:=` 传给仿真包。若找不到唯一的该块，
launch 直接报错退出，避免“以为关了其实没关”。`wrist_camera_joint` 的
`preserveFixedJoint`、材质、相机安装座/相机外壳网格、TF 均保留。

## 2. 串口/设备绑定（udev → `/dev/soarm101-camera`）

> 注意：这是 USB **video4linux** 相机，不是 tty 串口；绑定方式与 `99-soarm101.rules`
> 里的 follower/leader 串口规则相同——用 udev 固定设备名，避免 `/dev/videoN` 编号漂移。

相机信息（本机 sysfs / udevadm 核对）：

- USB `05a3:9230`，Sonix `USB2.0_CAM1`，`ID_SERIAL_SHORT=USB2.0_CAM1`（**通用序列号**）。
- `/dev/video0` 为采集节点（`ATTR{index}=="0"`，`ID_V4L_CAPABILITIES=:capture:`）；
  `/dev/video1` 为 metadata 节点，不绑定。
- 当前 USB 路径 `1-1`，接口 `1.0`（`ID_PATH=pci-0000:0a:00.0-usb-0:1:1.0`）。

交付文件：

- `udev/99-soarm101-camera.rules`：主规则按 vendor/product/serial 匹配采集节点
  （`ATTR{index}=="0"`），`MODE="0666"`、`GROUP="video"`、`SYMLINK+="soarm101-camera"`；
  文件内附注释掉的 USB 端口备选规则（多台同型号相机时使用）。
- `scripts/setup_camera_udev.sh`：幂等 root 安装脚本（`--dry-run` 可预览不修改）；
  不改动现有 `/etc/udev/rules.d/99-soarm101.rules`。
- `udev/README-camera-binding.md`：更详细的绑定/验证/排查说明。

**本开发会话无法安装系统规则**（无 root、`/etc` 只读、`/dev` 无 video 节点），因此请在
宿主机执行一次：

```bash
cd /home/nepenthe/zmf/Paper/paper_ws/src/real/bring_up
bash scripts/setup_camera_udev.sh --dry-run          # 可选预览
sudo bash scripts/setup_camera_udev.sh               # 安装规则 + reload + trigger + 验证
ls -l /dev/soarm101-camera                           # 应指向 video0 之类采集节点
cat /sys/class/video4linux/$(basename $(readlink -f /dev/soarm101-camera))/index   # 应为 0
```

若暂时不想装 udev 规则，也可以直接传实际设备：

```bash
ros2 launch real_bring_up bring_up.launch.py camera_device:=/dev/video0
# 或 /dev/v4l/by-id/usb-Sonix_Technology_Co.__Ltd._USB2.0_CAM1_USB2.0_CAM1-video-index0
```

> 序列号 `USB2.0_CAM1` 不是唯一序列号；同一主机插两台同型号相机时会争用
> `/dev/soarm101-camera`。此时改用规则文件里的端口备选规则（`KERNELS=="1-1"`，或
> `ENV{ID_PATH}=="pci-0000:0a:00.0-usb-0:1:1.0"`），详见 `udev/README-camera-binding.md`。

## 3. `real_camera` 节点（C++）

- 源码：`src/real_camera.cpp`；可执行：`real_bring_up/real_camera`。
- 采集：OpenCV 4 V4L2 后端（与本地 UI camera_helper.py 相同的后端，已在该相机上工作）。
  打开设备后请求 `MJPG`、`width×height`、`fps`（默认 640×480@30）；若相机不支持 MJPG，
  OpenCV 会自动协商其它格式（如 YUYV）并解码为 BGR；启动日志打印实际生效的
  分辨率/FPS/像素格式。
- 输出：
  - `/real_camera/image_raw`：`sensor_msgs/Image`，`rgb8`，默认 640×480，系统时间戳。
  - `/real_camera/camera_info`：`sensor_msgs/CameraInfo`，`distortion_model=plumb_bob`，
    **未标定**（K/D 为 0；本工作区没有可靠的内参标定）；RViz Image 面板不需要它，
    但保留标准相机接口。若后续标定，可在此节点接入参数。
- `frame_id` 默认 `wrist_camera_link`（与仿真 wrist camera 同一手腕坐标系；真机与仿真
  follower 同姿态时便于后续把真机画面用于投影/检测）。节点不发布 TF，也不使用仿真时间。
- 方向：默认 `image_transform:=none`。如实际安装导致画面倒置/镜像，可用：
  `rotate_180`、`rotate_90_cw`、`rotate_90_ccw`、`flip_horizontal`、`flip_vertical`、
  `flip_both`（launch 参数 `camera_transform`）。
- 容错：设备不存在/无权限/被占用时，每 `reconnect_interval_s`（默认 1 s）重试并打印
  原因；不会让 launch 退出，仿真相机之外的流程照常运行。读帧失败或 OpenCV 异常时
  释放设备并重试。采集线程内不会让 `cv::Exception` 逃逸终止进程。
- 测试模式（**仅测试用**）：`mock_image:=<图像文件路径>`（launch 参数
  `camera_mock_image:=...`）时不打开相机，按 `fps` 循环发布该图片（缩放/变换到
  `width×height`）。用于无相机硬件时验证 ROS/RViz 图像链路；真实运行保持为空。
- 已实现但**本会话无法验证**：真实 V4L2/MJPG 采集、实际曝光/对焦、真实安装下的画面朝向、
  USB 带宽/帧率、设备热插拔重连。以上需在宿主机按第 5 节验证。

## 4. Launch 集成

`launch/bring_up.launch.py` 现在启动：

1. 现有仿真包 `bring_up`（`rviz:=false`、`urdf:=<去掉相机 sensor 的临时 URDF>`、
   `gzclient` 透传、`use_sim_time:=true`）：Gazebo + 仿真 follower + 仿真 RSP/TF。
2. `real_camera`：真机相机 → `/real_camera/*`。
3. `follower_bridge`：仿真 `/joint_states` → 真机 follower（与原功能相同）。
4. 本包自己的 RViz2（`rviz:=true` 时）：`-d config/so101_real.rviz`，订阅
   `/real_camera/image_raw`；仿真相机已关闭，所以 RViz 里不会再出现 `/wrist_camera` 画面。

新增 launch 参数：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `camera_device` | `/dev/soarm101-camera` | 相机 V4L2 设备（udev 稳定名；也可传 `/dev/video0` 等） |
| `camera_width` | `640` | 请求采集宽度 |
| `camera_height` | `480` | 请求采集高度 |
| `camera_fps` | `30.0` | 请求采集/发布帧率 |
| `camera_frame_id` | `wrist_camera_link` | 图像/CameraInfo 的 `frame_id` |
| `camera_transform` | `none` | 画面旋转/镜像（见上） |
| `camera_mock_image` | `""` | 测试模式：图片路径（不打开相机） |
| `sim_urdf` | 安装的 `bring_up/robot/so101_new_calib_camera.urdf` | 生成去相机 URDF 的源文件（一般不用改） |

`rviz` 参数现在控制**本包启动的 RViz2**（使用 `config/so101_real.rviz`），仿真 include 始终
`rviz:=false`。其余 follower 参数与默认值不变。

## 5. 快速验证

### 5.1 无相机硬件（本会话验证过的方式）

```bash
# 生成/准备一张 640x480 测试图，例如 quadrants 图片
ros2 launch real_bring_up bring_up.launch.py \
    camera_mock_image:=/abs/path/mock.jpg
# 或 rviz:=false 仅检查话题
```

检查：`ros2 topic list | grep -E 'real_camera|wrist_camera'` 应只看到 `/real_camera/*`；
`ros2 topic hz /real_camera/image_raw` 约 30 Hz；RViz 左下 “Real Wrist Camera” 显示测试图。

### 5.2 真机相机（宿主机）

1. 关闭本地 UI 的相机预览/标定（同一相机不能被两个进程同时打开），安装 udev 规则
   （第 2 节），确认 `/dev/soarm101-camera` 存在且 `index=0`。
2. 启动：
   ```bash
   ros2 launch real_bring_up bring_up.launch.py
   ```
   日志应出现 `[real_camera] opened /dev/soarm101-camera: 640x480 @ 30.0 fps, pixel format 'MJPG' ...`
   与 `[real_camera] first frame published...`。
3. RViz “Real Wrist Camera” 应显示真机画面；`ros2 topic list` 中不应有 `/wrist_camera/*`。
4. 若画面上下颠倒/镜像，按第 3 节传 `camera_transform:=rotate_180` 等；若帧率低/花屏，
   先排查 USB 带宽（换 USB 3 口/缩短线）、关闭 UI 相机，再尝试降低 `camera_fps`。
5. 直接运行仿真包自身 launch（`ros2 launch bring_up bring_up.launch.py`）时仍会有
   `/wrist_camera/*`（原仿真相机）；只有在 `real_bring_up` launch 里才被关闭。

## 6. 已知限制 / 待真机确认

- 本会话没有 `/dev/video*`，**真实 V4L2 采集未验证**；已验证的是节点逻辑、mock 图片发布、
  RGB 通道顺序、30 Hz 发布、话题/启动集成、RViz 显示、仿真相机确实关闭、缺失设备重试。
- udev 规则只能由用户在宿主机用 `sudo` 安装；本会话只做了 `bash -n`、`--dry-run`、
  `udevadm test` 匹配验证，未真正写入 `/etc` 或创建 `/dev/soarm101-camera`。
- `camera_info` 未标定（K/D=0）；如需用于视觉测量/投影，需要另行标定并扩展节点/配置。
- 真机相机的实际安装朝向可能需要在 launch 里设置 `camera_transform`；默认按正向处理。
- 仿真手腕相机的**模型网格/安装座**仍保留在 RViz 模型中（只关闭传感器与画面），
  如果也希望在 RViz 中隐藏这两个 link 的显示，可在 `config/so101_real.rviz` 的 RobotModel
  Links 里把 `wrist_camera_link` / `wrist_camera_mount_link` 的 `Value` 设为 `false`。
- 同一主机有两台同型号 `USB2.0_CAM1` 相机时会争用 `/dev/soarm101-camera`，需改用端口规则。
- 如果本地 UI 的相机流正在运行，`real_camera` 打开设备会失败/被占用；请只保留一个相机使用者。
