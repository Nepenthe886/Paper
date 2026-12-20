# Ollama + Qwen3-VL-8B 安装与验证任务文档

- **目标机器**：nepenthe-pc（Ubuntu 22.04 / ROS 2 Humble / SO-101 机械臂）
- **文档日期**：2026-12-18（环境数据为当日实测）
- **任务性质**：本机部署 Ollama + 拉取 Qwen3-VL-8B + 物体识别验证（**不训练模型、不改机械臂代码**）
- **预计总耗时**：30–60 分钟（含 6.2GB 模型下载，取决于网速）
- **配套脚本**：`scripts/qwen3vl_detect.py`（本工作区，纯 Python 标准库，无第三方依赖）
- **文档位置**：`~/文档/deepseek-harness/default-workspace/docs/ollama-qwen3-vl8b-install-task.md`

---

## 1. 目标与范围

### 1.1 目标（本次要完成的事）

1. 安装 Ollama（本地模型运行平台），确认它以 systemd 服务运行并识别到 NVIDIA 显卡；
2. 拉取视觉语言模型 **Qwen3-VL-8B**（标签 `qwen3-vl:8b`）；
3. 验证文本对话、图片物体识别（输出物体名称 + 边界框 bbox + 置信度 JSON）；
4. 确认推理走 **GPU**，记录显存占用与响应速度，作为后续机械臂感知模块的基线。

### 1.2 不在本次范围（后续任务）

- 机械臂运动控制、抓取规划、MoveIt 2 / IK、LeRobot ACT/SmolVLA 训练；
- 深度估计 / 3D 定位（bbox → `base_link` 下 3D 坐标）；
- Gazebo 联调、相机标定；Qwen4-35B-A3B 部署。

---

## 2. 本机现状（2026-12-18 实测）

| 项目 | 现状 | 说明 |
|---|---|---|
| 系统 | Ubuntu 22.04（x86_64） | 已装 ROS 2 Humble |
| GPU | **NVIDIA RTX 5060 Ti 16GB**（16311 MiB） | 推理前空闲约 15.2GB；Blackwell 架构（sm_120） |
| 驱动 | NVIDIA **595.112.07**（open） | 已正常运行（`nvidia-smi` 可查） |
| CPU | AMD Ryzen 7 7800X3D（8 核 16 线程） | 足够 |
| 内存 | 22 GiB（当前可用约 18Gi），Swap 2G | 跑 8B 模型够用；同时跑 Gazebo 时注意余量 |
| 磁盘 | 剩余 373GB（NVMe） | 模型 6.2GB 毫无压力 |
| uv | 0.13.7（`~/.local/bin/uv`） | 可选，用于以后装 Python 依赖 |
| ROS | Humble（`/opt/ros/humble`） | 已有 Gazebo、`realsense2_camera` 等 |
| Ollama | **未安装** | 本次安装 |
| Docker | 未安装 | Open WebUI 可选，本次不装 |
| 端口 11434 / 3000 / 8080 | 均空闲 | 11434 为 Ollama 默认端口 |
| 网络 | `ollama.com/install.sh`、模型仓库均 HTTP 200 | 当前可直接下载 |

**模型信息（Ollama 官方，已核对）**

- 标签：`qwen3-vl:8b`，总大小约 **6.2GB**：
  - 主干 `qwen3vl`，**8.19B** 参数，量化 **Q4_K_M**，约 5.0GB；
  - 视觉投影器 `clip`，576M 参数，约 1.2GB。
- 能力：**vision（视觉）、tools（工具调用）、thinking（思考）**；
- 需要 **Ollama ≥ 0.12.7**；当前最新版本 **v0.40.24**（安装脚本会装最新版）。
- 同系列可选标签：`2b` / `4b` / `8b` / `30b` / `32b` / `235b`。本机选 8b；想要更快可换 `4b`；30b 及以上 16GB 卡需混合运行，不在本次范围。

**资源预算（预估）**

| 阶段 | 显存 / 内存 |
|---|---|
| 模型加载后（8K 上下文 + 视觉投影器） | 显存约 7–8GB；内存额外约 1–2GB |
| 同时运行 Gazebo + 桌面 | 另占 2–4GB 显存；本机 16GB 显存可同时跑，但推理前确认 `nvidia-smi` 空闲 ≥ 8GB |
| 磁盘 | 模型 6.2GB（默认在 `/usr/share/ollama/.ollama/models`） |

> 说明：识别一次通常需要数秒（8B 模型 + 图片编码）。这适合「看一眼 → 决定抓什么/抓哪」的高层感知；30Hz 实时控制闭环后续用 ACT/SmolVLA 或轻量检测器。

---

## 3. 任务总览

| 步骤 | 内容 | 预计 | 通过标准 |
|---|---|---|---|
| **T0** | 前置检查（显存/端口/网络） | 5 分钟 | 空闲显存 ≥ 8GB；11434 空闲 |
| **T1** | 安装 Ollama 并验证服务 | 5–10 分钟 | `ollama --version` ≥ 0.12.7；服务 active |
| **T2** | 拉取 `qwen3-vl:8b` | 5–15 分钟 | `ollama list` 显示约 6.2GB；`ollama show` 有 `vision` |
| **T3** | 文本 + 图片识别验证 | 10 分钟 | 文本正常；图片返回合法 JSON 物体列表 |
| **T4** | GPU / 显存 / 性能记录 | 5 分钟 | `ollama ps` 显示 100% GPU；记录 3 次测试数据 |
| **T5** | （可选）图形界面 Open WebUI | 可选 | 能网页上传图片对话 |
| **T6** | 验收、填写执行记录、回滚预案 | 5 分钟 | 验收清单全部勾选 |

---

## 4. 详细步骤

### T0 前置检查

```sh
# GPU 型号与空闲显存
nvidia-smi --query-gpu=name,memory.total,memory.free --format=csv

# 内存与磁盘
free -h
df -h /

# 端口是否空闲（应无输出）
ss -ltn | grep 11434 || echo "11434 空闲"

# 官网是否可达（应返回 HTTP 200）
curl -sI https://ollama.com/install.sh | head -1
```

**通过标准**：`memory.free` ≥ 8000 MiB；11434 无占用；HTTP 200。
若空闲显存不足：先关闭浏览器（Firefox）、Gazebo、Steam 等占显存的程序。

- [ ] T0 通过（记录：空闲显存 ______ MiB）

---

### T1 安装 Ollama

```sh
# 官方安装脚本：会检测 NVIDIA 驱动、自动安装并启动 systemd 服务，执行时需输入 sudo 密码
curl -fsSL https://ollama.com/install.sh | sh
```

**验证**

```sh
ollama --version                          # 期望 ≥ 0.12.7（当前最新 v0.40.24）
systemctl is-active ollama                # 期望 active
curl -s http://127.0.0.1:11434/api/version # 期望 {"version":"0.x.x"}
ollama list                               # 此时应为空表头
```

**模型存储位置（了解即可）**

- systemd 服务以 `ollama` 用户运行，模型通常存放在 `/usr/share/ollama/.ollama/models`；
  可用 `systemctl cat ollama | grep -i -E "OLLAMA|User"` 确认。
- 磁盘 373GB 充足，**不建议迁移**；如确需迁移：
  ```sh
  sudo systemctl edit ollama
  # 在 [Service] 下加：
  # Environment="OLLAMA_MODELS=/home/nepenthe/ollama-models"
  sudo systemctl daemon-reload && sudo systemctl restart ollama
  ```
- 安全：默认只监听 `127.0.0.1:11434`，**不要**改成 `0.0.0.0` 暴露到局域网。

**手动安装备选（仅当脚本失败时）**

```sh
curl -fL https://ollama.com/download/ollama-linux-amd64.tgz -o /tmp/ollama.tgz
sudo tar -C /usr -xzf /tmp/ollama.tgz
# 临时前台运行（不开机自启）：
OLLAMA_HOST=127.0.0.1:11434 ollama serve
# 或按官方脚本生成的 /etc/systemd/system/ollama.service 样式创建服务
```

- [ ] T1 通过（记录：`ollama --version` = ______）

---

### T2 拉取 Qwen3-VL-8B

```sh
ollama pull qwen3-vl:8b
```

- 约 6.2GB；中断后重新执行同一命令即可续传。
- 备选：`qwen3-vl:4b`（更快、更省显存，识别质量略降）。

**验证**

```sh
ollama list
# 期望看到 qwen3-vl:8b，SIZE 约 6.2 GB

ollama show qwen3-vl:8b
# 期望看到：
#   arch qwen3vl / parameters 8.19B
#   quantization Q4_K_M
#   Capabilities: vision, tools, thinking
```

- [ ] T2 通过（记录：`ollama list` 中 SIZE = ______）

---

### T3 文本 + 图片识别验证

#### T3.1 文本对话

```sh
ollama run qwen3-vl:8b "用一句话介绍你自己"
# 交互式使用：ollama run qwen3-vl:8b   （输入 /bye 或 Ctrl+D 退出）
```

- [ ] 文本回复正常

#### T3.2 准备测试图片

优先用**机械臂工作场景图**：手机拍一张桌面照片（杯子、瓶子、盒子、积木等 3–5 个物体），或 Gazebo 相机截图，保存到：

```
~/文档/deepseek-harness/default-workspace/test_images/test1.jpg
~/文档/deepseek-harness/default-workspace/test_images/test2.jpg
~/文档/deepseek-harness/default-workspace/test_images/test3.jpg
```

先用一张网络示例图确认链路也可以：

```sh
cd ~/文档/deepseek-harness/default-workspace
curl -L -o test_images/cat.jpg "https://upload.wikimedia.org/wikipedia/commons/3/3a/Cat03.jpg"
```

建议图片短边 640–1280 px、< 2MB，减少图像 token 和显存占用。

#### T3.3 CLI 快速识别

```sh
cd ~/文档/deepseek-harness/default-workspace
ollama run qwen3-vl:8b ./test_images/test1.jpg "图里有哪些物体？分别给出物体名称和大致位置"
```

> 语法：`ollama run <模型> <图片路径> <问题>`（来自 Ollama Vision 文档）。

#### T3.4 结构化识别（推荐：后续机械臂直接用）

配套脚本 `scripts/qwen3vl_detect.py` 会让模型输出严格 JSON，并把耗时/速度打印到 stderr：

```sh
cd ~/文档/deepseek-harness/default-workspace
python3 scripts/qwen3vl_detect.py test_images/test1.jpg

# 常用参数：
python3 scripts/qwen3vl_detect.py test_images/test1.jpg --num-ctx 8192
python3 scripts/qwen3vl_detect.py test_images/test1.jpg --prompt "图里有哪些物体？"
python3 scripts/qwen3vl_detect.py test_images/test1.jpg --raw        # 自由回答，不强制 JSON
python3 scripts/qwen3vl_detect.py test_images/test1.jpg --model qwen3-vl:4b
```

**stdout 输出示例**

```json
{
  "objects": [
    {"name": "白色杯子", "bbox": [214, 301, 398, 512], "confidence": 0.93},
    {"name": "红色盒子", "bbox": [520, 260, 700, 470], "confidence": 0.88}
  ]
}
```

**stderr 会打印**（供 T4 记录）：

```
[信息] 图片: ...  尺寸: (1280, 720)  模型: qwen3-vl:8b  num_ctx: 8192
[信息] 总耗时: 8.42s | 服务端 total: 8.31s | 加载模型: 2.10s
[信息] 生成: 46 tokens, 12.35 tok/s | 输入: 812 tokens (1.80s)
[信息] 识别到 2 个物体:
```

> **坐标约定提醒**：提示词要求 bbox 为**图片像素坐标**（原点左上角，`[x1,y1,x2,y2]`）。
> 首次测试请检查 bbox 是否落在 `[0, 宽] × [0, 高]` 内；若模型返回的是归一化坐标（0–1000 或 0–1），按实测换算并在后续流程统一。

**脚本退出码**：0 成功；1 连接/HTTP/读图错误；2 输出不是合法 JSON（此时把原文打印到 stderr）。

#### T3.5 原始 REST API（不使用脚本时）

```sh
IMG=$(base64 -w0 test_images/test1.jpg)
curl -s http://127.0.0.1:11434/api/chat -d "{
  \"model\": \"qwen3-vl:8b\",
  \"messages\": [{\"role\": \"user\", \"content\": \"描述这张图片\", \"images\": [\"$IMG\"]}],
  \"stream\": false,
  \"options\": {\"num_ctx\": 8192}
}" | python3 -m json.tool
```

> REST API 的 `images` 必须是 base64 字符串；Python/JS SDK 可直接传本地路径或 URL（SDK 自动编码）。

#### T3.6 Python SDK（以后机械臂程序里用）

```sh
cd ~/文档/deepseek-harness/default-workspace
uv run --with ollama python - <<'EOF'
import ollama
r = ollama.chat(model='qwen3-vl:8b', messages=[{
    'role': 'user',
    'content': '图里有哪些物体？',
    'images': ['test_images/test1.jpg'],
}])
print(r['message']['content'])
EOF
```

- [ ] T3 通过（至少 1 张真实场景图返回合法 JSON；记录正确/错误案例）

---

### T4 GPU / 显存 / 性能记录

另开一个终端，在运行识别时观察：

```sh
# 推理时看显存与 ollama runner 进程
nvidia-smi

# 查看模型加载在 GPU 还是 CPU（PROCESSOR 应为 100% GPU）
ollama ps
```

也可以连续观察：

```sh
watch -n 1 'nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv'
```

**期望**

- `ollama ps` 的 `PROCESSOR` 为 `100% GPU`；
- `nvidia-smi` 中 `ollama runner` 进程显存占用约 7–8GB（含 8K 上下文 KV cache 与视觉投影器，估）；
- 16GB 显存留 ≥ 5GB 给桌面/Gazebo，系统不卡顿。

**可选调优**（systemd 服务环境变量）

```sh
sudo systemctl edit ollama
# [Service]
# Environment="OLLAMA_KEEP_ALIVE=30m"        # 模型 30 分钟不卸载，避免每次重新加载
# Environment="OLLAMA_MAX_LOADED_MODELS=1"   # 只保留一个模型，省显存
# Environment="OLLAMA_NUM_PARALLEL=1"
sudo systemctl daemon-reload && sudo systemctl restart ollama
```

**记录表**（填写实测值）

| 编号 | 图片 | 尺寸 | 模型 / num_ctx | 识别物体数 | 正确数 | 总耗时(s) | 生成 tok/s | 显存峰值(GB) | 备注 |
|---|---|---|---|---|---|---|---|---|---|
| R1 | test1.jpg | | qwen3-vl:8b / 8192 | | | | | | |
| R2 | test2.jpg | | qwen3-vl:8b / 8192 | | | | | | |
| R3 | test3.jpg | | qwen3-vl:8b / 8192 | | | | | | |

- [ ] T4 通过（`ollama ps` = 100% GPU；记录表已填）

---

### T5（可选）图形界面：Open WebUI

本次不装 Docker。如想要「浏览器里上传图片聊天」的界面：

```sh
# 1) 安装 Docker（任选一种）
sudo apt update && sudo apt install -y docker.io
# 或官方脚本：curl -fsSL https://get.docker.com | sh

# 2) 启动 Open WebUI（映射 3000 端口）
sudo docker run -d -p 3000:8080 \
  --add-host=host.docker.internal:host-gateway \
  -v open-webui:/app/backend/data \
  --name open-webui --restart always \
  ghcr.io/open-webui/open-webui:main

# 3) 浏览器打开 http://localhost:3000
#    → 选择模型 qwen3-vl:8b → 聊天框上传图片
```

> 不装 Docker 也完全不影响本任务：用 `ollama run` 或 `scripts/qwen3vl_detect.py` 即可。
> 需要网页版时也可用 `uv tool install open-webui`（Python 3.11+），但依赖较多，不推荐新手。

- [ ] T5（可选）完成 / 跳过

---

## 5. 验收清单

- [ ] T0：启动前空闲显存 ≥ 8GB；端口 11434 空闲
- [ ] T1：`ollama --version` ≥ 0.12.7；`systemctl is-active ollama` 为 active；`/api/version` 正常返回
- [ ] T2：`ollama list` 有 `qwen3-vl:8b`（约 6.2GB）；`ollama show` 显示 `vision`
- [ ] T3：文本回复正常；CLI 图片识别正常
- [ ] T3：脚本 `scripts/qwen3vl_detect.py` 输出合法 JSON（`objects` 数组）
- [ ] T3：至少 1 张真实机械臂场景图识别成功，bbox 在图像范围内（或已确认坐标换算方式）
- [ ] T4：`ollama ps` 显示 100% GPU；`nvidia-smi` 可见 ollama 进程
- [ ] T4：记录表已填写 3 次测试数据
- [ ] 执行记录（§9）已填写

---

## 6. 与机械臂流程的衔接（验收后进入下一阶段）

```
相机抓帧 → qwen3vl_detect.py / API → JSON objects（name/bbox/confidence）
        → 后续：bbox + 深度/相机内参 → base_link 下的 3D 点 → 抓取位姿
        → MoveIt2 / IK（TCP = gripper_frame_link）或 LeRobot ACT/SmolVLA → 控制 SO-101
```

**抓帧方式（后续任务）**

- **Gazebo 仿真**：`ros2 topic list | grep -E "image|camera"` 找到相机话题；可用 `rqt_image_view` 查看并保存截图；或写一个订阅 `sensor_msgs/Image` 的节点保存 jpg/png。
- **实机**：USB 相机用 `v4l2-ctl --list-devices` 找设备，OpenCV 抓帧。
- 图片统一存到 `test_images/`（或后续改为 `data/frames/`）。

**后续可叠加的模块**

- 轻量检测器：YOLO（自训练，实时 bbox）、Grounding DINO（开放词汇）；
- 深度：Depth Anything V2；分割：SAM 2；
- 坐标变换：ROS 2 TF（`base_link ← camera_link`）；
- 动作策略：LeRobot + SO-101，ACT（单任务，先做）→ SmolVLA（语言指令/多任务）。

---

## 7. 故障排查

| 现象 | 可能原因 | 处理 |
|---|---|---|
| 安装脚本失败 / 无法访问 ollama.com | 网络/代理 | 重试；或用手动 tarball（T1 备选）；确认 `curl -sI https://ollama.com/install.sh` 为 200 |
| `ollama --version` < 0.12.7 | 版本过旧 | 重新执行安装脚本装最新版（qwen3-vl 要求 ≥ 0.12.7） |
| `ollama ps` 显示 CPU，或 `nvidia-smi` 看不到 ollama 进程 | 未识别 CUDA/GPU | `journalctl -u ollama -n 100 --no-pager \| grep -iE "cuda\|gpu\|nvidia\|error"`；确认 `nvidia-smi` 正常；`sudo systemctl restart ollama`；确认 Ollama 为最新版（RTX 50 系需新版 CUDA 支持） |
| 显存不足 / 系统卡顿 / 进程被 OOM | 同时开了 Gazebo/浏览器；上下文过大 | 关闭占显存程序；`--num-ctx 4096`；改用 `qwen3-vl:4b`；设置 `OLLAMA_MAX_LOADED_MODELS=1`；`dmesg \| grep -i oom` 查看 |
| 服务未启动 | 安装异常 | `systemctl status ollama --no-pager`；`sudo systemctl enable --now ollama`；看 `journalctl -u ollama -n 50` |
| 端口 11434 被占用 | 其他进程/旧实例 | `ss -ltnp \| grep 11434`；改用 `OLLAMA_HOST=127.0.0.1:11435` 并给脚本加 `--host http://127.0.0.1:11435` |
| 图片识别不到物体 / 输出不是 JSON | 图片不清晰/路径错/模型无 vision | 确认 `ollama show qwen3-vl:8b` 有 `vision`；换清晰图；脚本带 JSON schema，仍失败可先 `--raw` 看原文；降低温度（默认 0.1） |
| bbox 超出图片范围 | 坐标约定不同（归一化 0–1000 或 0–1） | 首次测试时确认；按 `x_px = x/1000*宽` 或 `x_px = x*宽` 换算，并在后续代码统一 |
| 下载慢 / 中断 | 网络波动 | 重新执行 `ollama pull qwen3-vl:8b`（续传）；换时段 |
| 第一次请求很慢 | 首次加载 6.2GB 模型 | 正常（数十秒）；之后请求会快；可设 `OLLAMA_KEEP_ALIVE=30m` 保持加载 |
| 模型“失忆”/答非所问 | 上下文/提示词问题 | 检查 `--num-ctx`；提示词简化；识别任务用低温度 |

---

## 8. 回滚 / 卸载

```sh
# 只删模型（释放约 6.2GB）：
ollama rm qwen3-vl:8b

# 完全卸载 Ollama：
sudo systemctl stop ollama
sudo systemctl disable ollama
sudo rm -f /etc/systemd/system/ollama.service
sudo rm -f "$(command -v ollama)"        # 通常为 /usr/local/bin/ollama，先确认真实路径
sudo rm -rf /usr/share/ollama /usr/lib/ollama
sudo userdel ollama 2>/dev/null || true
sudo systemctl daemon-reload
```

> 卸载前先 `systemctl cat ollama` 确认服务文件和路径，避免误删。
> 本任务不修改 ROS、机械臂代码和系统引导；卸载 Ollama 不产生其他副作用。

---

## 9. 执行记录

| 日期 | 执行项 | 结果 | 备注 |
|---|---|---|---|
| 2026-12-18 | T0 前置检查 | ✅ 通过 | RTX 5060 Ti 16GB（空闲 ~15.2GB）、内存 22Gi（可用 ~18Gi）、磁盘 373GB、11434 空闲、ollama.com 可访问 |
| 2026-12-18 | T1 安装 Ollama | ⬜ 待执行 | 计划：`curl -fsSL https://ollama.com/install.sh \| sh` |
| 2026-12-18 | T2 拉取模型 | ⬜ 待执行 | `ollama pull qwen3-vl:8b`（6.2GB） |
| 2026-12-18 | T3 文本+图片验证 | ⬜ 待执行 | 脚本：`scripts/qwen3vl_detect.py` |
| 2026-12-18 | T4 GPU/性能 | ⬜ 待执行 | 记录表见 T4 |
| 2026-12-18 | T5（可选）WebUI | ⬜ 跳过/待定 | 需要时再装 Docker |

---

## 10. 后续任务（Backlog）

- [ ] **T-A** 相机抓帧：Gazebo 相机话题 / 实机 USB 相机 → 保存到 `test_images/`
- [ ] **T-B** 物体 bbox + 深度/相机内参 → `base_link` 下 3D 坐标（TF `base_link ← camera_link`）
- [ ] **T-C** 抓取规划与执行：MoveIt 2 / IK（TCP = `gripper_frame_link`）或 LeRobot 策略
- [ ] **T-D** 建 LeRobot 环境（uv，`--extra feetech --extra training`），SO-101 录 50 条 demo → 训 ACT
- [ ] **T-E** 需要更强推理时：Qwen4-35B-A3B 3-bit + mmproj（llama.cpp/Unsloth，离线使用）
- [ ] **T-F** 内存升级 22GB → 32GB（跑大模型 + Gazebo 同时更从容）

---

## 11. 参考资料

- Ollama 下载/安装脚本：<https://ollama.com/download>、<https://ollama.com/install.sh>
- Qwen3-VL-8B 模型页：<https://ollama.com/library/qwen3-vl>（`qwen3-vl:8b`：6.2GB，8.19B Q4_K_M + 576M 视觉投影器）
- Ollama Vision 文档：<https://docs.ollama.com/capabilities/vision>
- Ollama Chat API：<https://docs.ollama.com/api/chat>
- Qwen3-VL 官方博客：<https://qwen.ai/blog?id=b550154aa5ba6b812cdebba2b9dc1156c4369d40>
- LeRobot（SO-101 模仿学习，后续）：<https://github.com/huggingface/lerobot>、<https://github.com/huggingface/lerobot/blob/main/AGENT_GUIDE.md>
- Unsloth Qwen4 本地运行（后续）：<https://unsloth.ai/docs/models/qwen4.md>
