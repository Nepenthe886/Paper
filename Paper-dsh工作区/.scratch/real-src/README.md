# real — 真机 SO-101 follower + 真机腕部相机 + 逆运动学（IK）接入 ROS 2 仿真

本目录把真实 SO-101 设备接入 `/home/nepenthe/zmf/Paper/paper_ws/src/simulation`
的 Gazebo/RViz2 仿真：

1. **真机 follower 跟随 RViz2 中的仿真 follower**：`follower_bridge` 订阅仿真
   `/joint_states`，按 2026-12-15 follower 端点标定换算成舵机目标计数并驱动真机
   （`/dev/soarm101-follower`）。
2. **真机腕部相机替换仿真腕部相机画面**：通过本包 launch 启动时，仿真 URDF 的
   `wrist_camera` sensor 被移除（无 `/wrist_camera/*` 话题）；C++ `real_camera`
   节点采集 USB 相机（udev 绑定 `/dev/soarm101-camera`）→ `/real_camera/image_raw`，
   RViz2 的 “Real Wrist Camera” 面板显示真机画面。
3. **逆运动学控制**：C++ `ik_node`（KDL + Eigen 阻尼最小二乘）读取
   `base_link → gripper_frame_link` 的 5 个臂关节链；`/ik/solve` 提供纯求解服务，
   `/ik_target` 接收 `base_link` 下的目标位姿并平滑发布 `/joint_commands`，仿真 follower
   运动并由 `follower_bridge` 镜像到真机。SO-101 为 5DOF，默认 `position` 模式只保证 XYZ，
   `pose` 模式仅对可达姿态成功（详见 `bring_up/docs/IK.md`）。

- **功能包**：[`bring_up/`](bring_up)（包名 `real_bring_up`；launch 文件
  `bring_up/launch/bring_up.launch.py`）。生产代码：C++ 节点 `follower_bridge`、
  `real_camera`、`ik_solver`/`ik_node`、`follower_bus`、`follower_calibration`；仅 launch 文件使用 Python。
  仿真包 `bring_up` 保持不改动并直接复用。
- **首次使用相机**：在宿主机安装一次 udev 绑定（本开发会话无 root，无法代为安装）：
  ```bash
  cd /home/nepenthe/zmf/Paper/paper_ws/src/real/bring_up
  sudo bash scripts/setup_camera_udev.sh
  ls -l /dev/soarm101-camera
  ```
  也可临时用 `camera_device:=/dev/video0` 指定实际设备，或在无相机时用
  `camera_mock_image:=<图片绝对路径>` 验证 RViz 画面链路。
- **启动**：
  ```bash
  cd /home/nepenthe/zmf/Paper/paper_ws
  source /opt/ros/humble/setup.bash
  colcon build --symlink-install --packages-select bring_up real_bring_up
  source install/setup.bash
  ros2 launch real_bring_up bring_up.launch.py
  ```
  默认启动 Gazebo（无仿真腕部相机）+ 真机 follower 桥接 + 真机相机节点 + 本包 RViz2
  （仿真 follower + Real Wrist Camera）。follower 串口 `/dev/soarm101-follower`，
  相机设备 `/dev/soarm101-camera`。
- **文档**：
  - follower 用法/参数/安全/上真机步骤：`bring_up/README.md`
  - follower 标定与方向风险：`bring_up/docs/CALIBRATION.md`
  - 相机替换、udev、旋转/排查：`bring_up/docs/CAMERA.md` 与
    `bring_up/udev/README-camera-binding.md`
  - 逆运动学（`base_link`、5DOF、`/ik/solve`、`/ik_target`、参数与限制）：`bring_up/docs/IK.md`
  - 独立验证（PTY follower/相机 mock/Gazebo/Xvfb）：`test/README.md`
    （`./run_all.sh --with-gui`）
- **实机方向修正（2026-12-15 22:18）**：真机单关节检查发现 M2（shoulder_lift）、M3
  （elbow_flex）在原 `signs=-1` 下与 RViz 转向相反，已改为 `+1`（现六关节全部 `+1`）；
  fixture、GTest、文档已同步更新。M1/M4/M5 方向以及零位/比例仍需按 README 在真机确认。
- **未在真实硬件上验证（本开发环境）**：除上述实机方向观察外，本会话看不到
  `/dev/ttyACM*` 与 `/dev/video*`，真机零位/比例、真实相机 V4L2 采集、udev 安装需按
  README 在宿主机确认。

关键文件：

| 文件 | 作用 |
| --- | --- |
| `bring_up/launch/bring_up.launch.py` | Python 启动文件：仿真（去相机 URDF）+ follower_bridge + real_camera + ik_node + RViz2 |
| `bring_up/src/follower_bridge.cpp` | 订阅 `/joint_states`，换算目标，预检/同步/回读 |
| `bring_up/src/follower_bus.cpp` | STS3215 串口读写驱动（写白名单，CH343 flush） |
| `bring_up/src/follower_calibration.cpp` | 仿真角 ↔ follower 计数映射 |
| `bring_up/src/real_camera.cpp` | 真机 USB 相机节点（OpenCV V4L2，`/real_camera/*`） |
| `bring_up/src/ik_solver.cpp` | KDL + Eigen 阻尼最小二乘 IK 求解库（C++） |
| `bring_up/src/ik_node.cpp` | IK 节点：`/ik/solve` 服务 + `/ik_target` 平滑执行 |
| `bring_up/srv/SolveIK.srv` | IK 求解服务接口定义 |
| `bring_up/config/follower_calibration.yaml` | follower 标定参数（ROS 2 参数文件） |
| `bring_up/config/so101_real.rviz` | RViz2 配置：仿真 follower + Real Wrist Camera |
| `bring_up/udev/99-soarm101-camera.rules` | 相机 udev 绑定 `/dev/soarm101-camera` |
| `bring_up/scripts/setup_camera_udev.sh` | 相机 udev 规则安装脚本（sudo） |
| `bring_up/docs/CALIBRATION.md` / `docs/CAMERA.md` / `docs/IK.md` | follower 标定 / 相机替换 / IK 手册 |
| `test/` | 独立 E2E：PTY follower 模拟器、相机 mock、Gazebo 全链路断言、fixture 交叉验证 |
