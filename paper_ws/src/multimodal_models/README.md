# multimodal_models — Ollama + Qwen3-VL-8B 本地视觉识别环境

> 项目根目录：`/home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models/`
>
> 目标：在本机（RTX 5060 Ti 16GB / Ubuntu 22.04 / 用户 `nepenthe`，**无 sudo 密码**）以**纯用户级**方式部署 Ollama 0.40.24 与 **Qwen3-VL-8B**（`qwen3-vl:8b`），提供文本对话与图片物体识别（输出 `name` / `bbox` / `confidence` JSON），作为机械臂视觉感知基线。
>
> 原始任务文档：`docs/ollama-qwen3-vl8b-install-task.md`。本文档描述**实际落地路径**，与原始通用方案（系统级安装、sudo）的差异见 [§10](#10-无-sudo-说明与回滚)。

---

## 1. 关键信息速查

| 项目 | 实际值 |
|---|---|
| Ollama 运行时 | `/home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models/ollama/bin/ollama`（v0.40.24） |
| 模型目录（`OLLAMA_MODELS`） | `/home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models/models` |
| 模型 | `qwen3-vl:8b`（约 6.2 GB；8.19B Q4_K_M + 576M 视觉投影器；能力：vision / tools / thinking） |
| 服务地址 | `http://127.0.0.1:11434`（仅本机监听，**不要**改成 `0.0.0.0`） |
| 服务方式 | **用户级 systemd 服务** `ollama`（unit 源文件 `service/ollama.service`，安装到 `~/.config/systemd/user/ollama.service`） |
| 启停/日志 | `systemctl --user status|restart|stop ollama`；`journalctl --user -u ollama -f`（见 §5） |
| 识别脚本 | `scripts/qwen3vl_detect.py`（纯 Python 标准库；见 §7） |
| 验收脚本 | `scripts/run_acceptance.py`（纯 Python 标准库；见 §8） |
| 验收报告 | `results/acceptance_<YYYYmmdd-HHMMSS>.json` 与同名 `.md` |
| 摄像头脚本 | `scripts/camera_detect.py`（OpenCV 抓帧 + 调 `qwen3vl_detect.py`；见 §7.7） |
| 抓帧输出 | `captures/cam_<时间>.jpg`（`scripts/camera_detect.py` 自动保存） |
| 测试图片 | `test_images/test*.jpg`（当前 4 张：`test1.jpg`–`test4.jpg`；来源/场景/真值见 `test_images/README.md`、`test_images/ground_truth.json`） |
| GPU | NVIDIA RTX 5060 Ti 16GB；推理前建议空闲显存 ≥ 8 GB |
| 默认上下文 | `num_ctx = 8192`（脚本与 unit 的 `OLLAMA_CONTEXT_LENGTH` 一致；越大越占显存） |

---

## 2. 项目结构

```text
multimodal_models/
├── README.md                      # 本文档
├── ollama/                        # Ollama 0.40.24 运行时（从官方 tarball 解压）
│   ├── bin/ollama                 #   可执行文件（服务与 CLI 均用它）
│   └── lib/ollama/…               #   GPU 库等随包文件
├── models/                        # OLLAMA_MODELS：模型存储（内容寻址 blob + manifest）
│   ├── blobs/sha256-*             #   模型层文件（由预取脚本 / ollama pull 写入）
│   └── manifests/…                #   由 `ollama pull` 写入（registry.ollama.ai/...）
├── scripts/
│   ├── qwen3vl_detect.py          # 物体识别 CLI：单张图片 -> 严格 JSON（objects/name/bbox/confidence）
│   ├── camera_detect.py           # 摄像头抓帧 + 调用 qwen3vl_detect.py 识别（需 cv2）
│   ├── camera_detect_realsense.sh # RealSense 抓帧+识别包装（自动 source ROS 环境）
│   ├── start_realsense.sh         # 后台启动 RealSense D435 ROS 驱动（若未运行）
│   ├── run_acceptance.py          # 验收脚本：服务/模型/文本/图片/bbox/GPU -> results/ 报告
│   ├── install_user_service.sh    # 安装并启动用户级 systemd 服务（无需 sudo）
│   ├── parallel_download.py       # 分块并行、断点续传、多镜像回退下载器（标准库 + curl）
│   ├── download_ollama_runtime.sh # 下载 Ollama 0.40.24 运行时 tarball（1.61 GiB）
│   └── download_model_blobs.py    # 预取 qwen3-vl:8b 的 blob 到 models/blobs（供 pull 复用）
├── service/
│   └── ollama.service             # 用户级 systemd unit 源文件（ExecStart / OLLAMA_MODELS 等）
├── test_images/                   # 验收测试图（test*.jpg）、来源说明 README.md、真值 ground_truth.json
├── docs/
│   ├── ollama-qwen3-vl8b-install-task.md   # 原始安装与验证任务文档
│   └── execution-record.md                 # 本次实际执行与验收记录
├── captures/                      # 摄像头抓帧输出（自动创建）
├── results/                       # 验收报告输出目录（脚本自动创建）
├── logs/                          # 下载脚本日志（download_*.log）
├── .downloads/                    # 下载临时目录（分块 part 文件、待校验 blob；完成后可清理）
└── .staging/                      # 解压/安装临时目录（可清理）
```

---

## 3. 快速开始

以下命令默认在项目根目录执行：

```sh
cd /home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models
export PATH="$PWD/ollama/bin:$PATH"     # 可选：这样可以直接写 ollama 而不是 ./ollama/bin/ollama
```

```sh
# 1) 确认服务在运行（用户级 systemd；若尚未安装/启用见 §5）
systemctl --user status ollama --no-pager
curl -s http://127.0.0.1:11434/api/version        # 期望 {"version":"0.40.24"}

# 2) 确认模型已就绪（首次部署需先拉取，见 §6）
ollama list                                        # 期望看到 qwen3-vl:8b 约 6.2 GB
ollama show qwen3-vl:8b | grep -i -A5 capabilities # 期望包含 vision

# 3) 单张图片识别（相对路径示例，与原任务文档一致）
python3 scripts/qwen3vl_detect.py test_images/test1.jpg

# 4) 完整验收（生成 results/acceptance_<时间戳>.json 与 .md）
python3 scripts/run_acceptance.py
```

> 首次请求会加载 6.2 GB 模型，可能需要几十秒；unit 已设置 `OLLAMA_KEEP_ALIVE=30m`，30 分钟内再次请求无需重新加载。

---

## 4. 目录与文件说明

| 路径 | 说明 |
|---|---|
| `ollama/` | **Ollama 运行时**（0.40.24），非系统级安装：不在 `/usr/local/bin`、不写 `/etc`。服务与 CLI 都使用 `ollama/bin/ollama`。 |
| `models/` | **`OLLAMA_MODELS` 模型目录**。`ollama pull` 在此写入 `manifests/` 与 `blobs/`；`scripts/download_model_blobs.py` 预先下载的 `blobs/sha256-*` 会被 `ollama pull` 校验复用。 |
| `scripts/qwen3vl_detect.py` | 识别脚本：一张图 → `{"objects":[{"name","bbox","confidence"}]}`；stdout 打 JSON，stderr 打耗时/速度/越界提示。 |
| `scripts/run_acceptance.py` | 验收脚本：检查服务、模型、文本对话、图片识别、bbox 越界/归一化、GPU/显存/PROCESSOR，写 JSON+Markdown 报告并打印摘要。 |
| `scripts/install_user_service.sh` | 把 `service/ollama.service` 安装到 `~/.config/systemd/user/ollama.service` 并 `daemon-reload`、`enable --now ollama`（`--no-start` 只 enable 不启动）。 |
| `scripts/parallel_download.py` | 通用分块并行下载器（每块独立续传、镜像轮换重试、大小/SHA256 校验、进度日志）。 |
| `scripts/download_ollama_runtime.sh` | 下载 `ollama-linux-amd64-v0.40.24.tar.zst`（1,727,167,319 字节）到 `.downloads/`。 |
| `scripts/download_model_blobs.py` | 按 `.downloads/qwen3-vl-8b-manifest.json` 预取 5 个模型 blob（合计 6,190,971,699 字节 ≈ 5.77 GiB）到 `models/blobs/`。 |
| `service/ollama.service` | 用户级 systemd unit 源文件：`ExecStart=…/ollama/bin/ollama serve`，环境变量 `OLLAMA_HOST=127.0.0.1:11434`、`OLLAMA_MODELS=…/models`、`OLLAMA_KEEP_ALIVE=30m`、`OLLAMA_MAX_LOADED_MODELS=1`、`OLLAMA_NUM_PARALLEL=1`、`OLLAMA_CONTEXT_LENGTH=8192`。 |
| `test_images/` | 验收测试图 4 张（`test1.jpg`–`test4.jpg`，短边 823–960 px、76–352 KB）：`test1.jpg` 为真实机械臂腕部相机场景（绿色形状分类盒 + 橙色积木 + 夹爪），`test2.jpg` 办公桌平铺（笔电/线圈本/咖啡杯/手机/圆珠笔），`test3.jpg` 静物（猫/玻璃瓶/西瓜/葡萄），`test4.jpg` 木工工具平铺（锤/钳/螺丝刀/扳手/卷尺）。`ground_truth.json` 含 23 个物体的近似像素 bbox 真值；`README.md` 说明来源、坐标约定与人工评测判据。 |
| `docs/` | 原始任务文档；后续部署/执行记录可放这里。 |
| `results/` | 验收报告：`acceptance_<YYYYmmdd-HHMMSS>.json`（完整数据）与 `.md`（人类可读表格）。脚本自动创建。 |
| `logs/` | 下载脚本输出日志（`download_ollama_runtime.log`、`download_model_blobs.log`）。 |
| `.downloads/`、`.staging/` | 下载/解压临时目录，部署完成后可清理（清理不影响已安装的 `ollama/`、`models/`）。 |

---

## 5. 服务管理（用户级 systemd，无需 sudo）

服务单元**源文件**是 `service/ollama.service`，安装后位于 `~/.config/systemd/user/ollama.service`；以当前用户 `nepenthe` 运行，不使用系统级 `/etc/systemd/system`。

### 5.1 安装 / 启动

```sh
cd /home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models
bash scripts/install_user_service.sh            # 安装 unit + daemon-reload + enable --now + 打印状态
# 或只安装启用、暂不启动：
bash scripts/install_user_service.sh --no-start
```

脚本会检查 `ollama/bin/ollama` 是否存在且可执行；若不存在会提示先解压运行时（见 §6.1）。

手动等价步骤：

```sh
mkdir -p ~/.config/systemd/user
install -m 644 service/ollama.service ~/.config/systemd/user/ollama.service
systemctl --user daemon-reload
systemctl --user enable --now ollama
```

### 5.2 常用命令

```sh
systemctl --user status ollama --no-pager     # 查看状态（active / failed、PID、最近日志）
systemctl --user restart ollama               # 重启（改配置/改 unit 后）
systemctl --user stop ollama                  # 停止
systemctl --user start ollama                 # 启动
systemctl --user enable ollama                # 开机（用户登录后）自启
systemctl --user disable ollama               # 取消自启

journalctl --user -u ollama -f                # 实时日志
journalctl --user -u ollama -n 100 --no-pager # 最近 100 行
journalctl --user -u ollama -n 200 --no-pager | grep -iE 'cuda|gpu|nvidia|error'
```

修改配置：编辑 `service/ollama.service` → 重新执行 `bash scripts/install_user_service.sh`（或手动 `install` 覆盖 `~/.config/systemd/user/ollama.service` 后 `systemctl --user daemon-reload && systemctl --user restart ollama`）。**不要**用 `sudo systemctl edit ollama`（那是系统级服务，本项目不采用）。

### 5.3 关键环境变量（见 `service/ollama.service`）

| 变量 | 值 | 作用 |
|---|---|---|
| `OLLAMA_HOST` | `127.0.0.1:11434` | 仅监听本机回环地址（安全，勿改 `0.0.0.0`） |
| `OLLAMA_MODELS` | `…/multimodal_models/models` | 模型存储位置（全部在项目目录内） |
| `OLLAMA_KEEP_ALIVE` | `30m` | 模型加载后保活 30 分钟，避免每次重载 |
| `OLLAMA_MAX_LOADED_MODELS` | `1` | 同时只保留一个模型，节省 16GB 显存 |
| `OLLAMA_NUM_PARALLEL` | `1` | 单请求并发，避免显存翻倍 |
| `OLLAMA_CONTEXT_LENGTH` | `8192` | 默认上下文；与脚本 `--num-ctx 8192` 一致 |

### 5.4 开机自启说明

用户级服务默认在**用户登录后**启动。若希望未登录也常驻，可选执行 `loginctl enable-linger nepenthe`（不需要 sudo，但可能受系统策略限制；若提示需要授权可跳过）。不启用 linger 时，登录后执行 `systemctl --user start ollama` 即可。

### 5.5 临时前台启动（调试 / 服务未安装时的备选）

```sh
cd /home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models
OLLAMA_MODELS="$PWD/models" OLLAMA_HOST=127.0.0.1:11434 ./ollama/bin/ollama serve
# 或：OLLAMA_MODELS="$PWD/models" ./ollama/bin/ollama serve
```

另开终端即可执行 `ollama pull` / 识别脚本 / 验收脚本。排查完毕建议回到用户级服务方式（`Ctrl+C` 停止前台进程，避免与 systemd 服务争用 11434 端口）。

### 5.6 环境注意（受限 shell / 沙箱）

如果通过受限沙箱或非登录 shell 操作（例如本项目的代理执行环境使用 bwrap：`--ro-bind / /`，仅工作区可写、`/dev` 为最小设备集），可能遇到：

- `systemctl --user …` 报 `Failed to connect to bus`（沙箱内连不上用户总线）；
- `nvidia-smi` 报 `couldn't communicate with the NVIDIA driver`（`/dev/nvidia*` 未挂载，**并非驱动损坏**）；
- 向项目目录写文件报只读/权限错误。

这时请在**主机普通终端**（或具备完整权限的执行环境）中完成服务管理、模型拉取/查看与验收。验收脚本已考虑此情况：`nvidia-smi` 不可用时只记 `WARN` 并继续，以 `/api/ps` 的 `size_vram` 与 `ollama ps` 的 `PROCESSOR` 为主要判据（见 §8.4）。

---

## 6. 运行时与模型

### 6.1 获取/安装 Ollama 运行时（用户级）

官方 tarball 由脚本下载到 `.downloads/ollama-linux-amd64-v0.40.24.tar.zst`（1.61 GiB，分 4 块并行 + 多镜像；完整日志见 `logs/download_ollama_runtime.log`）。下载完成后解压到 `ollama/`：

```sh
cd /home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models
bash scripts/download_ollama_runtime.sh        # 若尚未下载/需续传（可重复执行，自动续传）
mkdir -p ollama
tar --zstd -xf .downloads/ollama-linux-amd64-v0.40.24.tar.zst -C ollama
# 若系统 tar 不支持 --zstd：zstd -dc .downloads/ollama-linux-amd64-v0.40.24.tar.zst | tar -xf - -C ollama
./ollama/bin/ollama --version                  # 期望: ollama version is 0.40.24
```

解压后应得到 `ollama/bin/ollama` 与 `ollama/lib/ollama/`（含 CUDA 库）。若压缩包布局不同，以是否得到可执行的 `ollama/bin/ollama` 为准。**不**执行 `curl -fsSL https://ollama.com/install.sh | sh`（该脚本需要 sudo 写系统目录，本机 `nepenthe` 无 sudo 密码）。

### 6.2 预取模型 blob（慢网络优化）

`qwen3-vl:8b` 共 5 个 blob，合计约 5.77 GiB（`ollama list` 显示约 6.2 GB）。官方 registry 单连接很慢，因此可先用脚本分块并行预取到 `models/blobs/`（SHA256 内容寻址，与 Ollama 布局一致）：

```sh
cd /home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models
python3 scripts/download_model_blobs.py            # 默认 4 分块；可重复执行，断点续传
# 可选：只补某个层 / 重新校验已有 blob
python3 scripts/download_model_blobs.py --only model
python3 scripts/download_model_blobs.py --verify-existing
```

下载日志：`logs/download_model_blobs.log`；临时文件在 `.downloads/blobs/`，完成后写入 `models/blobs/sha256-*`。即使预取未完全结束，后续 `ollama pull qwen3-vl:8b` 也会复用已校验的 blob，只补缺失部分。

### 6.3 拉取模型并验证

`ollama pull / list / show / ps` 等 CLI 命令连接**正在运行的服务**（默认 `http://127.0.0.1:11434`）；`OLLAMA_MODELS` 只对服务进程生效（已写入 `service/ollama.service`）。

```sh
cd /home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models
export PATH="$PWD/ollama/bin:$PATH"

# 确认用户级服务已启动（见 §5）
systemctl --user status ollama --no-pager

# 拉取（会复用 models/blobs 中已预取并通过校验的 blob；中断后重跑即可续传）
ollama pull qwen3-vl:8b

# 验证
ollama list                       # 期望: qwen3-vl:8b  约 6.2 GB
ollama show qwen3-vl:8b           # 期望 capabilities 包含 vision / tools / thinking
curl -s http://127.0.0.1:11434/api/tags | python3 -m json.tool
curl -s http://127.0.0.1:11434/api/version
```

> 若服务尚未启动而想直接开始拉取：可先按 §5.5 前台启动 `OLLAMA_MODELS="$PWD/models" ./ollama/bin/ollama serve`，再在另一终端执行 `./ollama/bin/ollama pull qwen3-vl:8b`。
>
> 只删除模型（释放约 6.2 GB）：`ollama rm qwen3-vl:8b`；查看运行中模型：`ollama ps`。

### 6.4 网络慢的已知情况

- **实测网速波动很大**：单连接/少连接约 0.3–0.7 MB/s，多连接并发可达 4–6 MB/s（还会短暂停滞/超时）。实际本次下载运行时 1.61 GiB 约 17 分钟、模型 6.2 GB 约 20–30 分钟（预取 + pull）。
- 下载脚本采用 4 分块并发 + 多镜像轮换（GitHub 代理镜像 / GitHub / ollama.com / registry.ollama.ai），每块独立断点续传，每 15 秒打印进度；失败会自动重试。**重复执行同一命令即可续传**，不会从头重下。
- 进度查看：`tail -f logs/download_ollama_runtime.log`、`tail -f logs/download_model_blobs.log`；临时目录 `.downloads/` 体积会增长，部署完成后可清理。
- 下载期间可继续准备测试图片与文档；**不要**在模型未齐时运行验收（会明确报模型未拉取/请求失败）。

---

## 7. 识别脚本：`scripts/qwen3vl_detect.py`

纯 Python 3 标准库，无第三方依赖。用本地 Ollama 的 `qwen3-vl:8b` 识别图片中适合抓取/操作的物体，强制输出严格 JSON：

```json
{
  "objects": [
    {"name": "白色杯子", "bbox": [214, 301, 398, 512], "confidence": 0.93},
    {"name": "红色盒子", "bbox": [520, 260, 700, 470], "confidence": 0.88}
  ]
}
```

- `bbox` 约定为**图片像素坐标**：原点左上角，`[x1, y1, x2, y2]` 分别为左上角与右下角，x 向右、y 向下。
- stdout 只输出 JSON（默认结构化；`--prompt` / `--raw` 时输出模型原文）；耗时、速度、越界提示全部写 **stderr**，方便管道解析。
- 请求使用 Ollama 的结构化输出 `format = <JSON schema>`（旧版 Ollama 返回 400/422 时自动降级为 `format="json"` 重试一次）。

> **实测坐标约定（重要）**：Ollama 的 `qwen3-vl:8b` 即使提示词要求“像素坐标”，实测返回的仍是 **0–1000 归一化坐标**（用 4 张测试图与真值逐个核对确认）。脚本现在按 0–1000 要求模型输出，并在输出前自动换算为像素坐标（`x_px = x/1000*宽`，`y_px = y/1000*高`）；stderr 会打印每次换算的原始值与像素值。若换用确实返回像素坐标的模型，可加 `--coord-mode pixel` 跳过换算。
>
> 实测耗时：默认（含模型内置 thinking）单张约 **30–95 秒**；`--no-think` 在 Ollama 0.40.24 下实测仍会返回 thinking，无法明显提速。后续若需实时闭环，建议用轻量检测器或更小模型。

### 7.1 用法

在项目根目录执行（支持相对路径）：

```sh
cd /home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models

python3 scripts/qwen3vl_detect.py test_images/test1.jpg
python3 scripts/qwen3vl_detect.py test_images/test1.jpg --num-ctx 8192
python3 scripts/qwen3vl_detect.py test_images/test1.jpg --prompt "图里有哪些物体？"
python3 scripts/qwen3vl_detect.py test_images/test1.jpg --raw
python3 scripts/qwen3vl_detect.py test_images/test1.jpg --save-json results/test1.objects.json
python3 scripts/qwen3vl_detect.py test_images/test1.jpg --model qwen3-vl:4b
```

### 7.2 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `image`（位置参数） | — | 图片路径（jpg / png） |
| `--model` | `qwen3-vl:8b` | Ollama 模型名 |
| `--host` | `http://127.0.0.1:11434` | 服务地址（可省略 `http://`） |
| `--num-ctx` | `8192` | 上下文长度（越大越占显存） |
| `--temperature` | `0.1` | 采样温度（识别任务建议低温） |
| `--timeout` | `600` | 单次请求超时秒数（首次加载模型较慢） |
| `--prompt` | 无 | 自定义提问；不指定则用内置物体识别 JSON 提示词。指定后按自由回答输出原文、不强制 JSON |
| `--raw` | 关 | 不强制 JSON（自由回答；配合 `--prompt`） |
| `--save-json PATH` | 无 | 把结果另存到 PATH（结构化模式存 JSON；`--prompt`/`--raw` 存原文；自动建父目录） |
| `--coord-mode` | `norm1000` | `norm1000`：把模型输出的 0–1000 归一化 bbox 换算为像素（默认，适配 `qwen3-vl:8b`）；`pixel`：模型输出即像素坐标、原样保留 |
| `--no-think` | 关 | 请求中带 `think: false`（实测 Ollama 0.40.24 的 `qwen3-vl:8b` 仍会返回 thinking；保留该参数兼容） |
| `--json-only` | 关 | 兼容保留；stdout 默认就只输出解析后的 JSON |

### 7.3 stderr 输出示例

```text
[信息] 图片: test_images/test1.jpg  尺寸: (1280, 720)  模型: qwen3-vl:8b  num_ctx: 8192  服务: http://127.0.0.1:11434  结构化: 是
[信息] 正在请求 Ollama（首次加载模型可能需要几十秒）...
[信息] 总耗时: 8.42s | 服务端 total: 8.31s | 加载模型: 2.10s
[信息] 生成: 46 tokens, 12.35 tok/s | 输入: 812 tokens (1.80s)
[信息] 识别到 2 个物体:
  - 白色杯子  bbox=[214, 301, 398, 512]  conf=0.93
  - 红色盒子  bbox=[520, 260, 700, 470]  conf=0.88
```

### 7.4 bbox 越界 / 归一化提示

脚本会按图片尺寸（读取 JPEG/PNG 头）校验 bbox，并在 stderr 提示（stdout 的 JSON 不变）：

- 所有 bbox 都在 `[0, 宽] × [0, 高]` 内 → 不提示（像素坐标正常）；
- bbox 越界（超出容差 `max(2px, 0.5% × 长边)`）但所有坐标 ∈ `[0, 1000]` → 提示“疑似 0–1000 归一化坐标”，并给出按 `x/1000*宽`、`y/1000*高` 换算后的像素 bbox；
- 所有坐标都 ≤ 1 → 提示“疑似 0–1 归一化坐标”（即使未越界），并给出按 `x*宽`、`y*高` 换算后的像素 bbox；
- 越界且不符合以上约定 → 提示无法判断，请检查提示词/输出；
- 另会提示 `confidence` 超出 `[0,1]`、bbox 顺序异常（`x1>x2`）等字段问题。

> 注意：当图片宽高均 ≥ 1000 时，0–1000 归一化的小坐标可能恰好落在像素范围内，无法与像素坐标区分；以 `run_acceptance.py` 的完整校验与多图结果为准。

### 7.5 退出码

| 退出码 | 含义 |
|---|---|
| `0` | 成功（`--prompt`/`--raw` 时只要成功收到回复即为 0） |
| `1` | 读图失败 / 连接失败 / HTTP 错误（含模型未拉取 404）/ 超时 / `--save-json` 写入失败 |
| `2` | 模型输出不是合法 JSON，或不符合 `{"objects": [...]}` 结构（原文会打印到 stderr） |

### 7.6 常见报错提示

- 连接失败：stderr 会提示 `systemctl --user status ollama`、`journalctl --user -u ollama -n 50 --no-pager`，以及临时前台启动命令（`OLLAMA_MODELS=…/models …/ollama/bin/ollama serve`）。
- HTTP 404 / `model … not found`：提示用 `…/ollama/bin/ollama pull qwen3-vl:8b` 拉取模型。
- 退出码 2：stderr 打印 `[原文]` 模型原始输出；可先用 `--raw` 观察模型回复，或检查服务/模型是否正常。

### 7.7 摄像头抓帧 + 识别：`scripts/camera_detect.py`

一条命令完成「抓摄像头一帧 → 调用 `qwen3vl_detect.py` → stdout JSON」：

```sh
cd /home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models
python3 scripts/camera_detect.py                 # 默认 /dev/video0，抓帧存 captures/cam_<时间>.jpg
python3 scripts/camera_detect.py --scan          # 扫描 /dev/video0..7 哪些能出帧（RealSense V4L2 节点会超时跳过）
python3 scripts/camera_detect.py --device 0 --out captures/scene.jpg
python3 scripts/camera_detect.py --raw --prompt "图里有哪些物体？"
```

- 依赖系统 `python3` 的 OpenCV（本机 4.5.4 已装）；识别脚本本身仍只依赖标准库。
- 本机实测 `/dev/video0`（ARC USB 相机，640×480）可抓帧。
- RealSense D435 的 V4L2 节点（`/dev/video2..7`）直接 OpenCV 打开会超时/读不到帧；应通过 ROS 2 驱动取流（本机已有驱动/launch，实测正常 30Hz）：
  ```sh
  # 最简（两条命令；脚本会自动 source ROS/workspace 环境）：
  bash scripts/start_realsense.sh                 # 后台启动 D435 驱动（已运行则跳过）
  bash scripts/camera_detect_realsense.sh         # 抓 /camera/color/image_raw 一帧并识别
  # 等价手动方式：
  #   source /opt/ros/humble/setup.bash && source /home/nepenthe/zmf/Paper/paper_ws/install/setup.bash
  #   ros2 launch realsense_d435_bringup d435.launch.py
  #   python3 scripts/camera_detect.py --ros-topic /camera/color/image_raw
  ```
  `--ros-topic` 抓帧实测正常（`captures/ros_test.jpg` 即 RealSense 640×480 画面）；它会等待 `/camera/color/image_raw`（rgb8）并自动转为 JPEG 再识别。
- 抓帧文件保存在 `captures/`，识别结果/耗时在 stdout/stderr，与 `qwen3vl_detect.py` 一致。

---

## 8. 验收脚本：`scripts/run_acceptance.py`

纯 Python 标准库；**模型就绪后运行一次**即可完成 T1–T4 的自动验收。脚本会直接 import `scripts/qwen3vl_detect.py` 复用同一套提示词、JSON schema、图片尺寸解析与 bbox 分析逻辑，保证识别脚本与验收口径一致。

### 8.1 用法

```sh
cd /home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models

python3 scripts/run_acceptance.py                         # 完整验收（默认自动发现 test_images/test*.jpg）
python3 scripts/run_acceptance.py --skip-text             # 跳过文本对话
python3 scripts/run_acceptance.py --images test1.jpg test2.jpg
python3 scripts/run_acceptance.py --images test1.jpg,test2.jpg
python3 scripts/run_acceptance.py --host http://127.0.0.1:11434 --model qwen3-vl:8b --num-ctx 8192
python3 scripts/run_acceptance.py --ollama-bin ollama/bin/ollama --nvidia-smi nvidia-smi
python3 scripts/run_acceptance.py --nvidia-smi none       # 关闭 nvidia-smi 采样（仅用 Ollama API/CLI 判断）
python3 scripts/run_acceptance.py --no-think              # 请求带 think=false
```

### 8.2 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--host` | `http://127.0.0.1:11434` | Ollama 服务地址 |
| `--model` | `qwen3-vl:8b` | 模型名 |
| `--num-ctx` | `8192` | 请求上下文长度 |
| `--temperature` | `0.1` | 采样温度 |
| `--timeout` | `600` | 单次模型请求超时秒数（文本与每张图片） |
| `--skip-text` | 关 | 跳过文本对话测试 |
| `--images` | 自动发现 `test_images/test*.jpg`（含 `.jpeg`/`.png`） | 只测指定图片：文件名（相对 `test_images/` 或当前目录）、相对/绝对路径、逗号分隔、可多个 |
| `--nvidia-smi` | `nvidia-smi` | nvidia-smi 命令或路径（支持带参数）；传 `none` 关闭 GPU 采样 |
| `--ollama-bin` | 优先 `<项目>/ollama/bin/ollama`，其次 `PATH` | ollama CLI 路径；传 `none` 跳过 CLI 检查（`--version`、`show`、`ps`、`list`） |
| `--results-dir` | `<项目>/results` | 报告输出目录（自动创建） |
| `--no-think` | 关 | 文本与图片请求中带 `think: false` |

### 8.3 检查内容

1. **服务与模型**
   - `GET /api/version`：记录版本，要求 ≥ `0.12.7`（qwen3-vl 要求），否则 `FAIL`；
   - `GET /api/tags`：确认 `qwen3-vl:8b` 已拉取，记录大小、digest、架构/参数量/量化；
   - `ollama --version`、`ollama show qwen3-vl:8b`（确认 `vision` 能力）、`ollama list`、`ollama ps`；
   - `GET /api/ps`：推理前记录是否已有模型驻留；推理后再查 `size` / `size_vram`。
2. **文本对话测试**：`POST /api/chat`（非流式，提示词 `用一句话介绍你自己`，`temperature=0.1`、`num_ctx=8192`），记录回复内容、客户端/服务端总耗时、加载耗时、输入/生成 token 数、生成 tok/s（`eval_count / eval_duration`）。
3. **图片识别测试**：对每张图调用 `POST /api/chat`（与 `qwen3vl_detect.py` 相同提示词/schema/参数），校验并记录：
   - 输出是否合法 JSON；是否为 `{"objects":[{name,bbox,confidence?}]}` 结构；
   - 每个对象的 `name`（非空字符串）、`bbox`（4 个数值）、`confidence`（可选，数值，建议 0–1）；
   - **bbox 是否在图片像素范围内**（容差 `max(2px, 0.5% × 长边)`，图片尺寸读自 JPEG/PNG 头）；
   - 若越界：自动判断是否疑似 **0–1** 或 **0–1000** 归一化坐标，并在报告中标注、给出换算后的像素 bbox；
   - 若未越界但所有坐标 ≤ 1：标注“疑似 0–1 归一化”；
   - 记录每张图的耗时/tok/s/输入输出 token。
4. **GPU / 显存 / 性能**
   - 推理前基线：`nvidia-smi --query-gpu=name,memory.used,memory.total,memory.free`；
   - 推理期间由后台线程约每秒采样：`nvidia-smi --query-gpu=memory.used,memory.total,memory.free`、`nvidia-smi --query-compute-apps=pid,process_name,used_memory`、`ollama ps`；记录峰值显存、最低空闲显存、相对基线增量、ollama 进程；
   - 推理后：`/api/ps` 的 `size_vram` / `size` 与占比、`ollama ps` 的 `PROCESSOR`（期望 `100% GPU`）、`ollama list`。
   - `nvidia-smi` 不可用时不中断：GPU 结论降级为 `WARN`，以 `/api/ps` 的 `size_vram` 与 `PROCESSOR` 为主判据。

### 8.4 判定规则与退出码

每项检查状态为 `PASS` / `WARN` / `FAIL` / `SKIP`：

- **PASS**：满足要求；
- **WARN**（不阻塞通过，报告会列出警告）：
  - bbox 越界但已识别为疑似归一化（0–1000 越界 / 0–1 未越界但坐标 ≤1）；
  - `objects` 为空（未识别到物体）、字段小警告（`confidence` 越界、bbox 顺序异常、容差内轻微越界）；
  - `nvidia-smi` 不可用、但 Ollama 报告模型在 GPU（`size_vram > 0` / `PROCESSOR` 含 GPU）；
  - 未找到 `ollama` CLI、`ollama show` 失败等非致命问题；
- **FAIL**（验收失败）：
  - 服务不可达、Ollama 版本 < 0.12.7、`qwen3-vl:8b` 未拉取；
  - 文本请求失败/空回复、图片请求失败、输出非法 JSON、结构不符；
  - bbox 越界且无法判断约定、对象间约定混合、图片尺寸未知导致无法校验；
  - `ollama ps` 的 `PROCESSOR` 不含 GPU（如 `100% CPU`）或 `/api/ps` 的 `size_vram = 0`（模型未驻留显存）；
  - 没有测试图片、指定的图片不存在；
- **SKIP**：按参数跳过（`--skip-text`、`--ollama-bin none`、`--nvidia-smi none` 等）。

**退出码**：

| 退出码 | 含义 |
|---|---|
| `0` | 全部检查通过（允许 `WARN`） |
| `1` | 存在 `FAIL` 检查项 |
| `2` | 无法执行验收：服务未启动 / 模型未拉取 / 报告写入失败 / 脚本未捕获异常（仍会尽量写出带错误信息的报告） |

**服务未启动 / 模型未拉取时的报错**（stderr 会给出排查与拉取命令）：

```text
[错误] 无法连接 Ollama 服务（http://127.0.0.1:11434）: 连接失败/超时: [Errno 111] Connection refused
[提示] 请确认用户级 Ollama 服务已启动：
        systemctl --user enable --now ollama
        systemctl --user status ollama
        journalctl --user -u ollama -n 50 --no-pager
[提示] 或临时前台启动：OLLAMA_MODELS=…/models …/ollama/bin/ollama serve
```

```text
[错误] 模型 qwen3-vl:8b 未拉取：/api/tags 中只有 [...]
[提示] 请先拉取模型：OLLAMA_MODELS=…/models …/ollama/bin/ollama pull qwen3-vl:8b
```

### 8.5 报告输出

- 文件：`results/acceptance_<YYYYmmdd-HHMMSS>.json` 与同名 `.md`（`results/` 不存在时自动创建；时间为本机本地时间）。
- **JSON**：完整结构化数据——每项检查、每个对象 bbox 分析（`within_image`、`in_0_1_range`、`in_0_1000_range`、`suspected_normalized`、`suggested_pixel_bbox`、`issues`）、模型原始输出 `raw_content`、thinking（如有）、耗时指标、nvidia-smi 采样序列、`ollama ps/list` 原始输出、`/api/ps` 数据、错误/警告清单。
- **Markdown**：人类可读报告，包含：
  - 总体结论与检查项汇总表；
  - 服务/模型信息（版本、模型条目、能力）；
  - 文本对话回复与耗时/tok/s；
  - 图片识别汇总表（尺寸、状态、物体数、JSON 合法、bbox 越界、坐标约定判定、耗时、tok/s）；
  - 每张图片明细表（名称、bbox、confidence、是否在图像范围内、疑似归一化、换算后像素 bbox、问题）与 `> ⚠️ bbox 越界/归一化标注` 提示；
  - GPU/显存：基线/峰值/采样序列表、compute-apps 进程表、`/api/ps` 表、`ollama ps`/`ollama list` 原文；
  - 结论与后续建议、失败/警告清单。
- **stdout**：检查项摘要 + 总体结论 + 两个报告文件路径。
- 脚本只读图片、请求本地 Ollama、执行只读 CLI 查询，并写 `results/`；**不会**自动拉取模型或修改系统/服务配置。
- 脚本**不自动比对** `test_images/ground_truth.json` 的真值物体名称/位置；识别准确性可结合 `test_images/README.md` §3 的判据人工复核（名称/别名命中；像素框与真值框 IoU ≥ 0.3 或中心点落入真值框外扩 25 px 内；每图至少命中 4/5 主物体，test1 为 4/4）。报告 4.2 的逐对象表格与 `JSON` 中的 `suggested_pixel_bbox` 可直接用于对照。

---

## 9. 验收结果

验收日期：2026-12-18（下载/安装）～ 2026-12-20（识别/摄像头）。详细记录见 [`docs/execution-record.md`](docs/execution-record.md)。

- **服务/模型**：`systemctl --user is-active ollama` = active；`/api/version` = 0.40.24；`ollama list` → `qwen3-vl:8b` 6.2GB（ID `9cf69da2b16d`）；`ollama show` 显示 vision / tools / thinking；启动日志 GPU：RTX 5060 Ti，CUDA 12.0，`cuda_v13`，driver 13.2。
- **文本**：`/api/chat` 正常回复，总耗时 57.1s，生成 614 tokens（41.7 tok/s）。
- **GPU**：`ollama ps` → 6.7GB，**100% GPU**，CONTEXT 8192；推理时 `nvidia-smi` 中 llama-server 占用 **7686 MiB**。
- **图片识别（`--no-think`，像素 bbox 已由 0–1000 归一化换算）**：

| 图片 | 耗时 | 物体数 | 与真值对比（名称 / 位置） |
|---|---:|---:|---|
| test1.jpg 真实机械臂 | 47.3s | 2 | 橙色积木/绿色盒子命中；漏夹爪；x 偏左 |
| test2.jpg 桌面办公 | 66.6s | 5 | 5 个主物体名称全中；x 方向偏左约 15–20% |
| test3.jpg 猫+瓶+水果 | 72.3s | 4 | 瓶子/西瓜/两串葡萄命中；漏猫；x 偏移明显 |
| test4.jpg 工具平铺 | 46.6s | 6 | 6 个工具名称与 bbox 均与真值高度吻合 |

- **摄像头**：`/dev/video0`（ARC USB）可抓帧；RealSense D435 通过 `bash scripts/start_realsense.sh` + `bash scripts/camera_detect_realsense.sh` 端到端跑通（抓 `/camera/color/image_raw` 并返回 JSON）。实测 RealSense 场景识别 72.1s，返回 2 个物体（鼠标/钥匙）；当前画面主体为机械臂/人/门，模型对小物体之外的大件场景识别有限。
- **已知限制**：`--no-think` 在 Ollama 0.40.24 下不能关闭 qwen3-vl:8b 的 thinking，单张约 30–95s；坐标采用 0–1000 归一化并在脚本中换算为像素；bbox 精度不稳定（x 方向尤甚），适合“看一眼”高层感知，不适合 30Hz 实时闭环。
- 结果文件：`results/test{1..4}.detect.json`、`results/ros_scene.detect.json`、`captures/*.jpg`；`scripts/run_acceptance.py`（离线自检通过）未作为本次验收依据，因其实测坐标判定未包含归一化换算。

## 10. 无 sudo 说明与回滚

### 10.1 为什么全部用户级

用户 `nepenthe` **没有 sudo 密码**，因此不使用官方 `install.sh`（需要 sudo：装到 `/usr/local/bin`、创建系统级 systemd 服务与 `ollama` 系统用户、模型默认放 `/usr/share/ollama/.ollama/models`）。本项目改为：

| 项目 | 原任务文档（通用方案） | 本项目实际（无 sudo） |
|---|---|---|
| 安装方式 | `curl -fsSL https://ollama.com/install.sh \| sh`（sudo） | 下载官方 tarball 解压到 `ollama/`（用户目录内） |
| 运行时路径 | `/usr/local/bin/ollama` | `ollama/bin/ollama`（或 `export PATH="$PWD/ollama/bin:$PATH"`） |
| 服务 | 系统级 `systemctl status ollama`（sudo） | **用户级** `systemctl --user status ollama` |
| 单元文件 | `/etc/systemd/system/ollama.service` | `~/.config/systemd/user/ollama.service`（源文件 `service/ollama.service`） |
| 日志 | `journalctl -u ollama` | `journalctl --user -u ollama` |
| 模型目录 | `/usr/share/ollama/.ollama/models` | `models/`（`OLLAMA_MODELS` 指向） |
| 修改配置 | `sudo systemctl edit ollama` | 编辑 `service/ollama.service` 后重装 unit（`install_user_service.sh`） |
| 测试图片 | `~/文档/deepseek-harness/default-workspace/test_images/` | 项目根目录 `test_images/` |
| 识别脚本 | `~/文档/.../scripts/qwen3vl_detect.py` | `scripts/qwen3vl_detect.py` |

不写 `/usr`、`/etc`、`/usr/share/ollama`，不创建系统用户，不修改 ROS / 机械臂代码 / 系统引导。所有产物都在项目目录与 `~/.config/systemd/user/` 下。

### 10.2 卸载 / 回滚（仅用户级）

```sh
cd /home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models

# 1) 停止并移除用户级服务（不会影响系统其他服务）
systemctl --user disable --now ollama
rm -f ~/.config/systemd/user/ollama.service
systemctl --user daemon-reload

# 2) 只删模型（释放约 6.2 GB；需服务在运行）：
./ollama/bin/ollama rm qwen3-vl:8b

# 3) 或彻底删除本项目产物（谨慎：会删模型/运行时/报告；脚本与文档可保留）
rm -rf ollama models .downloads .staging logs results/acceptance_*.json results/acceptance_*.md
```

> 卸载前可先 `systemctl --user cat ollama` 确认 unit 内容与路径，避免误删。不要执行原文档 §8 中的 `sudo systemctl ...` / `rm /usr/local/bin/ollama` 等系统级卸载命令（本项目未做系统级安装）。

---

## 11. 已知情况与故障排查

| 现象 | 可能原因 | 处理 |
|---|---|---|
| `systemctl --user` 报 `Failed to connect to bus` | 在受限沙箱/非登录 shell 中执行（用户总线不可达） | 在主机普通终端执行；或临时前台 `OLLAMA_MODELS="$PWD/models" ./ollama/bin/ollama serve`（见 §5.6） |
| `nvidia-smi` 报 `couldn't communicate with the NVIDIA driver` | 受限 shell（bwrap/容器）未挂载 `/dev/nvidia*`，或驱动未加载 | 在主机终端确认；`lspci \| grep -i nvidia`、驱动 `nvidia-smi`；验收脚本会自动降级为 WARN 并继续（见 §8.4） |
| 识别/验收脚本连接失败（Connection refused） | 用户级服务未启动 / 端口不对 | `systemctl --user status ollama`；`journalctl --user -u ollama -n 100 --no-pager`；`curl -s http://127.0.0.1:11434/api/version`；必要时 `systemctl --user restart ollama` |
| HTTP 404 / `model "qwen3-vl:8b" not found` | 模型未拉取，或 `OLLAMA_MODELS` 与服务不一致 | 确认 unit 中 `OLLAMA_MODELS=…/models`；`ollama pull qwen3-vl:8b`；`ollama list` |
| 拉取/下载很慢、停滞 | 网络实测约 0.5–0.7 MB/s，单连接更慢、偶发超时 | 见 §6.4；用并行/续传脚本，重复执行继续；`tail -f logs/*.log` 观察进度；避免中断 |
| `ollama ps` 显示 `100% CPU`、或 `nvidia-smi` 看不到 ollama 进程 | Ollama 未识别 CUDA/GPU，或显存不足退化 | `journalctl --user -u ollama -n 200 --no-pager \| grep -iE 'cuda\|gpu\|nvidia\|error'`；确认 `nvidia-smi` 正常且空闲显存 ≥ 8 GB；确认 `ollama/bin/ollama` 与 `ollama/lib/ollama`（CUDA 库）完整；`systemctl --user restart ollama`；Ollama 需较新版本支持 RTX 50 系（当前 0.40.24） |
| 显存不足 / 系统卡顿 / OOM | 同时开 Gazebo、浏览器；`num_ctx` 过大 | 关闭占显存程序；`--num-ctx 4096`；`OLLAMA_MAX_LOADED_MODELS=1` 已在 unit 中；改用 `qwen3-vl:4b` |
| 首次请求很慢（数十秒） | 首次加载 6.2 GB 模型 | 正常；`OLLAMA_KEEP_ALIVE=30m` 已保活；成功后自动验收的后续请求会明显变快 |
| 识别输出不是 JSON / 结构不符 | 图片不清晰、模型偶发输出解释文字、`--prompt` 与 `--raw` 用法 | 脚本退出码 2 并打印原文；可先 `--raw` 看原始回复；降低温度（默认 0.1）；确认 `ollama show` 有 vision；重试或换清晰图 |
| bbox 超出图片范围 | 模型返回归一化坐标（0–1 或 0–1000）而非像素坐标 | `run_acceptance.py` 会自动检测并在报告标注 + 给出换算像素 bbox；`qwen3vl_detect.py` 在 stderr 提示。后续抓取流程需按实测约定统一换算（详见报告 §4.2 与 §6） |
| 图片里看不到物体 / `objects: []` | 图片过暗/模糊/无适合抓取物体 | 换清晰图（短边 640–1280 px、<2 MB）；验收会记为 WARN |
| 端口 11434 被占用 | 旧实例/前台 serve 未退出 | `ss -ltnp \| grep 11434`；`systemctl --user restart ollama`；或给脚本加 `--host http://127.0.0.1:11435`（同时改服务端口） |
| `bad interpreter` / 动态库缺失（`ollama/bin/ollama` 无法运行） | 运行时解压不完整，或缺少 `ollama/lib/ollama` | 重新解压 tarball 到 `ollama/`，确认 `bin/` 与 `lib/` 均在；`./ollama/bin/ollama --version` |
| 脚本提示 `nvidia-smi 不可用` 但模型实际在 GPU | 在受限 shell 中运行验收 | 在主机终端/完整权限 shell 重跑验收即可得到完整显存数据 |

---

## 12. 与机械臂流程的衔接（后续）

```text
相机抓帧 (Gazebo / RealSense / USB) → scripts/qwen3vl_detect.py 或 /api/chat
        → JSON objects（name / bbox / confidence；像素坐标）
        → 后续：bbox + 深度/相机内参 → base_link 下 3D 坐标（TF: base_link ← camera_link）
        → 抓取规划（MoveIt 2 / IK）或 LeRobot ACT / SmolVLA → 控制 SO-101
```

- 当前识别一次通常数秒（8B 模型 + 图像编码），适合作“看一眼 → 决定抓什么/抓哪”的高层感知；30Hz 实时闭环后续用轻量检测器或策略模型。
- 本机 16GB 显存可同时跑 Gazebo + 桌面 + 8B 模型，但推理前建议确认空闲显存 ≥ 8 GB（`nvidia-smi`）。
- 更多背景、T3–T4 记录表与后续 Backlog 见 `docs/ollama-qwen3-vl8b-install-task.md`。
- 参考：Ollama 下载 <https://ollama.com/download>；Qwen3-VL 模型页 <https://ollama.com/library/qwen3-vl>；Ollama Vision 文档 <https://docs.ollama.com/capabilities/vision>；Ollama Chat API <https://docs.ollama.com/api/chat>。

---

_文档维护：`eval-harness`（脚本与 README）；验收结果章节由 Lead 验收后更新。若实际路径/配置有调整，请同步更新本 README 的 §1、§4、§5。_
