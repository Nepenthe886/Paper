# Ollama + Qwen3-VL-8B 实际执行与验收记录

- 日期：2026-12-18（下载/安装）～ 2026-12-20（识别与摄像头验证）
- 机器：nepenthe-pc（Ubuntu 22.04 / kernel 6.8.0-149 / RTX 5060 Ti 16GB / driver 595.112.07 / 22GiB RAM）
- 目录：`/home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models/`
  - 模型文件：`models/`（`OLLAMA_MODELS`）
  - Ollama 运行时：`ollama/`（官方 tarball 解压，`ollama/bin/ollama`）
  - 其余脚本/文档/测试图/结果：`scripts/`、`docs/`、`test_images/`、`results/`、`captures/`

## T0 前置与约束

- GPU 空闲显存约 15.4GB；端口 11434 空闲；磁盘剩余 370GB+。
- 用户 `nepenthe` 无 sudo 密码，故不做系统级安装；改为项目内运行时 + **用户级 systemd 服务**（`~/.config/systemd/user/ollama.service`，`systemctl --user`），并已 `loginctl enable-linger nepenthe`（Linger=yes）。
- 网络：WiFi `NUDT-WLAN-SS`，实测单连接 0.3–0.7MB/s，多连接可达 4–6MB/s，且长连接会降速/超时。
- 摄像头：ARC USB 相机 `/dev/video0` 可用（OpenCV 640×480）；RealSense D435 的 V4L2 节点直接用 OpenCV 打不开，需经 ROS 2 驱动取 `/camera/color/image_raw`（本机 workspace 已装 `realsense2_camera` / `realsense_d435_bringup`，实测 30Hz）。

## T1 安装 Ollama 0.40.24

- 下载：官方 `ollama-linux-amd64.tar.zst`（1,727,167,319 字节），SHA256 `0c19ca9dd31b1c942442ddbe2eb901a9961ee55d127e3d0828f34cb4beef2245`，`zstd -t` 通过。
- 解压到 `ollama/`；`ollama/bin/ollama --version` → 0.40.24；`~/.local/bin/ollama` 已建软链。
- 服务：`service/ollama.service` → 安装到 `~/.config/systemd/user/ollama.service`，`systemctl --user enable --now ollama`，状态 active。
- 服务环境：`OLLAMA_HOST=127.0.0.1:11434`、`OLLAMA_MODELS=.../models`、`OLLAMA_CONTEXT_LENGTH=8192`、`OLLAMA_KEEP_ALIVE=30m`、`OLLAMA_MAX_LOADED_MODELS=1`、`OLLAMA_NUM_PARALLEL=1`。
- GPU 识别（启动日志）：`CUDA0` / `NVIDIA GeForce RTX 5060 Ti` / compute 12.0 / `libdirs=ollama,cuda_v13` / driver 13.2 / 15.5GiB。
- API：`http://127.0.0.1:11434/api/version` → `{"version":"0.40.24"}`。

## T2 拉取 qwen3-vl:8b

- 先预取 blob（`scripts/download_model_blobs.py`，10 分块并行、每 6 分钟重连刷新；逐块 SHA256 校验）：
  - model 5,028,391,424 B（sha256 `9c3e4853...`）
  - projector 1,162,568,672 B（sha256 `9a424173...`）
  - license 11,355 B、params 42 B、config 206 B
  - 合计 6,190,971,699 B（约 6.2GB），落在 `models/blobs/sha256-*`
- `ollama pull qwen3-vl:8b`：复用预取 blob，2.2s 完成；`ollama list` → `qwen3-vl:8b` 6.2GB（ID `9cf69da2b16d`）。
- `ollama show qwen3-vl:8b`：architecture qwen3vl、parameters 8.2B、quantization Q4_K_M、context 262144、projector clip 576.39M；capabilities: completion / **vision** / tools / thinking（default true）。
- 下载耗时：运行时 19:03–19:19:55（约 17 分钟）；模型 blob 19:03–20:19:13（中途 19:21 改为 10 并发重下；约 58 分钟）。

## T3 文本与图片识别验证

### 文本
`/api/chat`（think=false）：回复“我是通义千问，由通义实验室研发的大型语言模型，能够回答问题、创作文字和编程。”
- 加载 31.76s，总耗时 57.08s，生成 614 tokens，41.67 tok/s。

### GPU / 显存
- `ollama ps`：`qwen3-vl:8b` 6.7GB，**100% GPU**，CONTEXT 8192。
- 推理时 `nvidia-smi`：`llama-server` 进程占用 **7686 MiB**；GPU 总占用 8202 MiB / 空闲 7646 MiB。

### 图片识别（`scripts/qwen3vl_detect.py --no-think`）

**重要实测结论**：Ollama 的 `qwen3-vl:8b` 返回的是 **0–1000 归一化 bbox**（与真值比对确认；如 test4 的 6 个工具、test3 的瓶子/西瓜在换算后与真值很接近）。脚本已按 0–1000 要求模型输出，并自动换算为像素：`x_px=x/1000*宽`、`y_px=y/1000*高`（stderr 打印换算过程；可用 `--coord-mode pixel` 关闭）。

| 图片 | 耗时 | 生成 | 识别物体（像素 bbox） | 评价 |
|---|---:|---:|---|---|
| test1.jpg（真实机械臂腕部场景） | 47.3s | 2653 tok, 57.4 tok/s | 橙色立方体 [400,450,580,750]；绿色带孔块 [0,200,300,900] | 抓到 2 个积木/盒子；漏掉夹爪两指；x 定位偏左 |
| test2.jpg（桌面办公） | 66.6s | 3937 tok, 59.6 tok/s | 螺旋笔记本 [315,155,719,780]；咖啡杯 [740,80,922,355]；智能手机 [805,375,975,745]；笔 [561,730,785,895]；笔帽 [440,810,536,870] | 5 个主物体名称全中；x 方向整体偏左约 15–20% |
| test3.jpg（猫+瓶+水果） | 72.3s | 4253 tok, 59.3 tok/s | 蓝色瓶子 [451,100,550,600]；西瓜 [600,500,800,700]；葡萄 [381,700,550,823]；葡萄 [780,720,881,823] | 漏掉猫；x 偏移较明显 |
| test4.jpg（工具平铺） | 46.6s | 2630 tok, 58.1 tok/s | 螺丝批头组 [77,221,307,518]；锤子 [358,134,858,816]；钳子 [166,374,499,912]；卷尺 [499,634,678,816]；扳手 [730,413,1075,710]；螺丝刀 [627,48,1178,461] | 6 个物体名称与 bbox 均与真值高度吻合 |

> 结果文件：`results/test{1..4}.detect.json` / `.stderr`；真值：`test_images/ground_truth.json`。
> `--no-think` 实测不能关闭该模型的 thinking（直连 API 传 `think:false` 仍返回 thinking），单张耗时 30–95s。若需更快，需换更小模型（如 qwen3-vl:4b）或轻量检测器。

## 摄像头接入与端到端验证

- USB 相机：`python3 scripts/camera_detect.py --device 0` → 抓 `/dev/video0` 640×480 帧并识别；`--scan` 可列设备（RealSense V4L2 节点会超时跳过）。
- RealSense D435（ROS 2）：
  - `bash scripts/start_realsense.sh`：未运行时后台启动 `ros2 launch realsense_d435_bringup d435.launch.py`；已运行时跳过。
  - `bash scripts/camera_detect_realsense.sh`：自动 source ROS 环境，抓 `/camera/color/image_raw`（640×480 rgb8）并调用识别。
  - 实测：抓帧成功（`captures/ros_test.jpg`、`captures/ros_scene.jpg`）；场景识别 72.1s，返回 2 个物体：鼠标 [550,150,600,200]、钥匙 [600,200,640,300]（当前画面为机械臂+桌面/人/门，模型偏好可抓取小物体且名称/定位不够准，说明该提示词对“机器人自身/大件背景”感知有限）。
  - 结论：**摄像头→识别→JSON 链路可用**；识别质量受模型/提示词影响，后续用于抓取时建议配合 YOLO/深度或调提示词。

## 验收清单（对照原始任务文档）

- [x] T0 前置检查（显存、端口、网络已测；无 sudo，改为用户级安装）
- [x] T1 Ollama 0.40.24 安装、用户级 systemd 服务 active、`/api/version` 正常
- [x] T2 `ollama list` 有 `qwen3-vl:8b`（6.2GB），`ollama show` 显示 vision/tools/thinking；模型存于 `models/`
- [x] T3 文本回复正常；图片识别输出合法 JSON（objects/name/bbox/confidence）
- [x] T3 真实机械臂场景图（test1）识别成功，bbox 在图像范围内（已换算为像素）
- [x] T4 `ollama ps` 100% GPU；`nvidia-smi` 可见 llama-server；记录显存与性能
- [x] 摄像头接入：USB 相机与 RealSense ROS 话题均可抓帧并端到端识别
- [ ] 3 次标准性能记录表（R1–R3）：已用上方 4 图实测数据替代；未单独跑原始表格
- [ ] Open WebUI（可选）：未安装

## 回滚

```sh
systemctl --user disable --now ollama
rm -f ~/.config/systemd/user/ollama.service && systemctl --user daemon-reload
# 只删模型： ollama rm qwen3-vl:8b
# 或删项目产物： rm -rf ollama models .downloads
```
