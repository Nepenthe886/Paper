# V-JEPA 2 C++ 推理复现 —— 任务文档（交接版）

| 项 | 值 |
|---|---|
| 文档版本 | v1.0 |
| 更新日期 | 2026-12-03 |
| 当前状态 | 方案已定，**尚未开始编码** |
| 任务 Owner | 待指派（建议 1 人主体 + 1 人验证） |
| 参考仓库 | `facebookresearch/vjepa2` @ `204698b45b3712590f06245fbfba32d3be539812`（2026-03-23, main） |
| 论文 | arXiv:2506.09985（V-JEPA 2: Self-Supervised Video Models Enable Understanding, Prediction and Planning） |
| 代码许可 | MIT（权重许可需单独确认，见 §11） |

---

## 0. 一句话目标

用 **C++（LibTorch）** 复现两个模型的**前向推理**，加载官方预训练权重，并与 PyTorch 参考实现做数值一致性验证：

1. **V-JEPA 2 预训练编码器**（ViT-L 300M / ViT-g 1B）
2. **V-JEPA 2-AC**（冻结 ViT-g 编码器 + 300M 动作条件 predictor）

---

## 1. 范围（硬边界）

| 项 | 内容 | 状态 |
|---|---|---|
| ① | V-JEPA 2 编码器前向 + 特征输出 | ✅ 必做 |
| ② | V-JEPA 2-AC 前向：视频帧 + 状态/动作序列 → 预测 latent | ✅ 必做 |
| ③ | 预训练 predictor（12 层/384 维）+ mask token 掩码预测前向 | ⭕ 可选加分 |
| — | CEM / MPC 规划闭环 | ❌ **明确不做** |
| — | 任何训练（预训练 / AC 后训练 / 微调） | ❌ **明确不做** |
| — | 数据管线（DROID / VideoMix22M 下载与解码器训练） | ❌ 不做（仅需少量测试视频/轨迹） |

> 若后续要加规划，另开任务文档，不要在本任务里扩张范围。

---

## 2. 交付物

| ID | 交付物 | 形式 |
|---|---|---|
| D1 | C++ 工程（CMake + LibTorch cu128） | `vjepa2_cpp/` 可一键编译 |
| D2 | 权重导出 + 金标准导出脚本 | `tools/export_weights.py`、`tools/export_golden.py` |
| D3 | **逐层 parity 报告**（ViT-L / ViT-g / AC） | Markdown + 原始比对数据 |
| D4 | AC teacher-forcing L1 对照（C++ vs Python） | 数值 + 复现命令 |
| D5 | 多形状回归测试 + 性能/显存基准 | 测试用例 + 表格 |
| D6 | README：下载 → 编译 → 验收 全流程 | `README.md` |

---

## 3. 环境要求（版本必须匹配）

| 组件 | 要求 | 备注 |
|---|---|---|
| GPU | NVIDIA RTX 5060 Ti（**sm_120** / Blackwell） | 旧 CUDA 无对应 kernel |
| 驱动 | 595.99.02（`nvidia-driver-595-open`） | 参考机已装 |
| **LibTorch** | **2.8.0+cu128** 或 2.9.x cu128（cxx11-abi） | 必须 cu128+ |
| Python 参考环境 | torch **2.8.0+cu128**（与 LibTorch 同版本） | 减少算子差异 |
| CUDA Toolkit | 12.8（可选；不写 `.cu` 可只装 cudart/cublas） | 若 CMake 报缺 CUDAToolkit 再装 |
| 编译器 | g++ 11.4 / CMake 3.22.1 | 参考机已有 |
| OpenCV | 4.5（apt） | 视频解码 |
| OS | Ubuntu 22.04.5, kernel 6.8 | 参考机 |

### 3.1 安装命令

```bash
# LibTorch（cu128）
wget https://download.pytorch.org/libtorch/cu128/libtorch-cxx11-abi-shared-with-deps-2.8.0%2Bcu128.zip
unzip libtorch-*.zip -d /opt/libtorch          # → /opt/libtorch/libtorch

# Python 参考环境（参考机无 pip，用 uv）
uv venv ~/vjepa2-ref
uv pip install --python ~/vjepa2-ref/bin/python \
  torch==2.8.0 torchvision einops timm safetensors numpy opencv-python \
  --index-url https://download.pytorch.org/whl/cu128
# 若 pytorch 官方源不通：--index-url https://mirrors.aliyun.com/pytorch-wheels/cu128/

# OpenCV C++
sudo apt install -y libopencv-dev
```

### 3.2 环境自检（必须全部通过才开工）

```bash
nvidia-smi                       # 应显示 RTX 5060 Ti
# C++ 冒烟测试：cuda available=1，且 torch::ones({2,3}).cuda().sum() 正常
# 若报 "no kernel image available" → LibTorch 不是 cu128，换包
python -c "import torch; print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_capability())"
# 期望：2.8.0+cu128 True (12, 0)
```

---

## 4. 代码仓库与源码索引

参考仓库（只读，不要修改）：`vjepa2/`（按 commit `204698b` clone）

| 参考源码 | 行数 | 对应 C++ 模块 | 用途 |
|---|---|---|---|
| `src/models/vision_transformer.py` | 487 | `model/vision_transformer.*` | 编码器结构、ViT-L/H/g 配置 |
| `src/models/utils/patch_embed.py` | 52 | `model/patch_embed.*` | Conv3d patch embedding |
| `src/models/utils/modules.py` | 615 | `model/{attention,block,rope3d}.*` | RoPE、Attention、MLP、ACBlock、因果 mask |
| `src/models/predictor.py` | 261 | （可选）`model/predictor.*` | 预训练 predictor |
| `src/models/ac_predictor.py` | 200 | `model/ac_predictor.*` | AC predictor |
| `src/hub/backbones.py` | 339 | `io/weight_loader.*` | 权重键名/前缀清洗规则 |
| `app/vjepa_droid/transforms.py` | 156 | `io/video.*` | AC 预处理 |
| `configs/train/vitg16/droid-256px-8f.yaml` | 70 | — | AC 超参 |
| `configs/train/vitg16/pretrain-256px-16f.yaml` | — | — | 预训练超参 |
| `notebooks/utils/world_model_wrapper.py` | 75 | — | 单帧编码/tubelet 复制的调用范例 |
| `notebooks/energy_landscape_example.ipynb` | — | — | AC 验证范例（用自带轨迹） |
| `notebooks/utils/mpc_utils.py` | — | — | （本任务不用，供后续规划任务参考） |

---

## 5. 模型规格与前向契约

### 5.1 编码器配置

| 配置 | ViT-L | ViT-H | ViT-g |
|---|---|---|---|
| embed_dim | 1024 | 1280 | **1408** |
| depth | 24 | 32 | **40** |
| num_heads | 16 | 16 | **22** |
| mlp_ratio | 4 | 4 | **48/11** |
| head_dim | 64 | 80 | **64** |
| 参数量 | ~300M | ~630M | ~1B |
| 统一参数 | patch=16, tubelet=2, in_chans=3, qkv_bias=true, LayerNorm eps=1e-6, **RoPE**（无 cls token、无绝对位置编码） | | |

### 5.2 前向契约①（编码器）

```
输入   x      [B, 3, T, H, W]          例 [1,3,16,256,256] / [1,3,64,384,384]
PatchEmbed3D  Conv3d(3→D, k=(2,16,16), s=(2,16,16))，无 padding
tokens N = (T/2) × (H/16) × (W/16)     例: 16帧256² → 8×16×16 = 2048
输出   h      [B, N, D]                例: [1,2048,1408]
```

### 5.3 前向契约②（V-JEPA 2-AC）

```
Step1 编码（冻结、逐帧）：
  输入   [B,3,1,256,256]
  → 沿 tubelet 轴复制 2 次 → [B,3,2,256,256]
  → 编码器 → [B,256,1408]

Step2 predictor（24 层 / 1024 维 / 16 头）：
  x        [B, T, 256, 1408]       T 帧编码特征
  actions  [B, T, 7]               Δxyz(3) + Δ欧拉角(3, 弧度) + Δ夹爪(1)
  states   [B, T, 7]               末端位姿（xyz + 欧拉角 + 夹爪开度）
  predictor_embed: 1408 → 1024
  每帧 token 序列: [a_token, s_token, 256 个空间 token] → 长度 T×258
  注意力: 帧因果 block-causal（第 t 帧只能看 ≤ t 帧；bool mask，True=可见）
  predictor_norm + predictor_proj: 1024 → 1408
  输出     [B, T×256, 1408]       位置 t 的输出现象上对应 ẑ_{t+1}
```

### 5.4 预训练 predictor（可选③）

```
context tokens → predictor_embed(1408→384) → 拼接可学习 mask token（10 个）
→ 12 层 / 384 维 / 12 头 → 只取 mask 位置输出，与 target encoder 特征比较
```

---

## 6. 权重与数据

### 6.1 权重

| 文件 | 内容 | 用途 |
|---|---|---|
| `vitl.pt` | `target_encoder.*` + `predictor.*` | 编码器用 `target_encoder` |
| `vith.pt` | 同上 | 可选 |
| `vitg.pt` | 同上（1B） | 编码器用 `target_encoder` |
| `vitg-384.pt` | 384 分辨率版 | 可选 |
| `vjepa2-ac-vitg.pt` | `encoder.*` + `predictor.*` | AC 用 |

来源：`https://dl.fbaipublicfiles.com/vjepa2/<文件名>`；HF 备选集合 `facebook/v-jepa-2-...`（注意 HF 键名不同，不建议直接迁）。

**键名规则（`src/hub/backbones.py`）**：
- 删除前缀 `module.`、`backbone.`；
- `pos_embed` 加载时忽略（模型用 RoPE）；
- **加载后禁止再执行 `_rescale_blocks()`**（初始化专用，重复会毁权重）。

### 6.2 权重导出格式（接口冻结）

```
data/weights/<name>.bin      所有 tensor 顺序拼接（小端 float32，或 bf16 可选）
data/weights/<name>.json     manifest:
{
  "tensors": {
    "<key>": {"offset": 0, "shape": [1408,3,2,16,16], "dtype": "float32"},
    ...
  },
  "total_bytes": 1234567890
}
```

### 6.3 金标准格式（接口冻结）

```
data/golden/<run>/index.json     { "name": {"file":"xxx.bin","shape":[...],"dtype":"float32"} }
data/golden/<run>/<name>.bin     原始 tensor（小端 float32，C 顺序）
data/golden/<run>/inputs.bin     输入张量（便于复算）
```

---

## 7. 接口冻结（并行开发必须遵守）

### 7.1 命令行

```bash
# ① 编码器
./vjepa2_encode \
  --weights data/weights/vitg_encoder.bin \
  --video data/samples/test.mp4 --frames 16 --res 256 \
  --dtype fp32 --dump data/out/enc_cpp --compare data/golden/enc_vitg

# ② AC
./vjepa2_ac \
  --ckpt data/weights/vjepa2-ac-vitg.bin \
  --traj data/samples/franka_example_traj.npz --frames 8 \
  --dtype fp32 --dump data/out/ac_cpp --compare data/golden/ac_vitg \
  --teacher-forcing-loss 1
```

### 7.2 退出码

| 码 | 含义 |
|---|---|
| 0 | 成功且 parity 通过 |
| 1 | 运行错误（文件/形状/显存） |
| 2 | parity 超阈值（打印超差 tensor 名与差值） |

### 7.3 目录约定

| 目录 | 内容 | 是否入库 |
|---|---|---|
| `src/` | C++ 源码 | ✅ |
| `tools/` | Python 导出脚本 | ✅ |
| `tests/` | 测试 | ✅ |
| `data/weights/` | 权重（~10GB） | ❌ .gitignore |
| `data/golden/` | 金标准（~数 GB） | ❌ |
| `data/samples/` | 测试视频/轨迹 | ⭕ 小文件可入库 |
| `results/` | 报告/图表 | ✅ |

---

## 8. 实现要点（必须逐条落实）

| # | 要点 | 说明 |
|---|---|---|
| 1 | **RoPE 的"已知 bug"必须复刻** | `src/models/utils/modules.py:26` 的 `rotate_queries_or_keys` 用 `.repeat(1,1,1,2)` 造成 `[s0..s9, s0..s9]` 重复；代码注释明确说明**不能修**，否则权重不兼容 |
| 2 | RoPE 维度切分 | head_dim=64 → d/h/w 各 **20** 维（共 60），最后 **4 维不旋转** |
| 3 | RoPE 位置缩放 | `h *= grid_size/H`、`w *= grid_size/W`（如 384 输入 H=24、grid=16 → ×16/24） |
| 4 | SDPA mask 语义 | PyTorch `scaled_dot_product_attention` 的 **bool mask：True=可见**；`zeros` 后按"允许块"置 True |
| 5 | patch 展平顺序 | `(d, h, w)`，对齐 `flatten(2).transpose(1,2)`；h/w 反了会全错 |
| 6 | 单帧 tubelet 复制 | AC 编码单帧必须复制成 2 帧，否则 Conv3d 维度不足 |
| 7 | GELU 用 exact | `erf` 版本，不可用 tanh 近似 |
| 8 | LayerNorm eps | 1e-6 |
| 9 | bf16 容差 | parity 用 fp32；上 bf16 后阈值放宽到 1e-2 / cos 0.999 |
| 10 | 大输入注意力 | 64帧384² = 18432 token，fp32 朴素注意力需 30TB 显存 → **必须用 SDPA（flash/mem-efficient）** |
| 11 | 禁用梯度 | `torch::NoGradGuard` / `torch::InferenceMode` |
| 12 | 权重前缀清洗 | 见 §6.1；AC ckpt 顶层键是 `encoder` / `predictor` |

---

## 9. 验收标准

### 9.1 数值阈值

| 测试 | 阈值 |
|---|---|
| 算子单测（fp32） | `max|Δ| < 1e-6` |
| 逐层前向（fp32） | `max|Δ| < 1e-5`，`cos > 0.99999` |
| 端到端编码器特征（真实视频，fp32） | `cos > 0.9999` |
| bf16 路径 | `max|Δ| < 1e-2`，`cos > 0.999` |
| AC teacher-forcing L1（相对误差） | `< 1e-3` |
| 多形状回归 | 全部形状通过，无 crash |

### 9.2 测试矩阵

| 模型 | B | T | 分辨率 | dtype |
|---|---|---|---|---|
| ViT-L | 1, 2 | 16 | 256 | fp32 |
| ViT-g | 1 | 16, 64 | 256, 384 | fp32 / bf16 |
| AC 编码 | 1, 4 | 1（复制为 2） | 256 | fp32 |
| AC predictor | 1, 4, 8 | 8, 16 | — | fp32 |

### 9.3 AC 专项验收（无需机器人）

用参考仓库自带 `notebooks/franka_example_traj.npz`（含 observations 与 states）：

1. 预处理后编码 8 帧；
2. 用 states 差分构造 7 维动作；
3. teacher-forcing 计算 L1 损失；
4. 与 Python 结果对比，相对误差 < 1e-3。

---

## 10. 里程碑（7 周）

| 周 | 任务 | 验收物 |
|---|---|---|
| W1 | 环境自检、权重导出、金标准导出 | 冒烟测试通过；manifest 与 state_dict 逐键 shape 一致 |
| W2 | 算子层 + 单测 | 算子测试全绿（1e-6） |
| W3 | PatchEmbed + RoPE + Block + ViT-L | ViT-L parity 报告 |
| W4 | ViT-g + 多形状回归 | ViT-g parity 报告 + 性能初测 |
| W5 | AC 编码器路径 + AC predictor | AC parity 报告 |
| W6 | AC 端到端 teacher-forcing 对照 | 误差 < 1e-3 |
| W7 | 性能优化（bf16/batch/显存）+ 文档 | D5、D6 完成 |

---

## 11. 风险与兜底

| 风险 | 影响 | 兜底 |
|---|---|---|
| LibTorch 非 cu128 | sm_120 无 kernel，直接跑不起来 | 只用 cu128；先跑冒烟测试 |
| 权重下载不通（dl.fbaipublicfiles.com） | 无法开工 | 代理下载 / HF 镜像转储（注意键名） |
| CMake 找不到 CUDAToolkit | 编译失败 | 装 `cuda-toolkit-12-8` 或设 `CUDAToolkit_ROOT` |
| RoPE/位置缩放对齐失败 | 特征全错 | 先单 block、单层定位；对照 `modules.py:26-60` 逐行翻译 |
| 16GB 显存不足（大 batch/大分辨率） | OOM | 降 batch、用 SDPA、bf16 |
| 权重商用许可不明 | 合规风险 | 代码 MIT；**权重许可需单独确认**，正式对外产物前必须核实 |
| 帧数矛盾（论文 16 帧 vs AC 配置 8 帧） | 验证对不上 | 以 checkpoint 实测 shape 为准，在报告中注明 |

---

## 12. 协作约定（多工作台对接）

### 12.1 第一次接手时的 5 步

```bash
# 1) 拿到参考仓库（固定 commit）
git clone https://github.com/facebookresearch/vjepa2.git && cd vjepa2
git checkout 204698b45b3712590f06245fbfba32d3be539812

# 2) 环境自检（§3.2）
# 3) 下载权重到 data/weights/
# 4) 跑 tools/export_weights.py + tools/export_golden.py
# 5) 编译 C++ 工程并跑 tests/
```

### 12.2 分工建议（并行不冲突）

| 模块 | 负责内容 | 依赖 |
|---|---|---|
| A. 基础设施 | CMake、weight_loader、golden 工具、CI | 无 |
| B. 算子 + ViT | patch_embed / rope3d / attention / block / ViT-L | A 的加载接口 |
| C. AC predictor | action/state 编码、因果 mask、AC 前向 | B 的 ViT 组件 |
| D. 验证 | 测试矩阵、报告、性能基准 | B、C |

接口（§6.2/§6.3/§7）先冻结，再并行开发。

### 12.3 代码约定

- 分支：`feat/<模块名>`；合并前必须过 `tests/` 全部用例；
- 提交信息：`<模块>: <动作>`，如 `rope3d: 复刻 repeat 频率 bug`；
- 参考仓库 `vjepa2/` **只读**，不要改；
- 大文件（权重/golden）不入库，统一放 `data/`（已 .gitignore）。

### 12.4 交接检查表

- [ ] 环境自检通过（sm_120 + cu128）
- [ ] 权重下载并校验（记录 SHA256）
- [ ] 金标准生成并可复现（固定 seed）
- [ ] `tests/` 全绿
- [ ] parity 报告三份齐全
- [ ] AC teacher-forcing 对照通过
- [ ] 性能/显存表完成
- [ ] README 可在干净环境复现

---

## 13. 当前进度

| 项 | 状态 |
|---|---|
| 方案论证（三层复现范围） | ✅ 完成 |
| 参考仓库拉取 + 论文解析 | ✅ 完成（`vjepa2/` @ 204698b） |
| 关键实现细节提取（RoPE bug / mask 语义 / 预处理 / 权重键名） | ✅ 完成 |
| 环境准备（LibTorch/CUDA） | ⬜ 未开始 |
| 权重下载 | ⬜ 未开始 |
| C++ 编码 | ⬜ 未开始 |

**下一步（建议）**：先做 W1 —— 环境自检 + 权重导出 + 金标准导出，再进入算子实现。

---

## 附录 A：关键超参数速查

| 参数 | 预训练编码器 | AC predictor |
|---|---|---|
| 输入 | 16 帧 256²（冷却 64 帧 384²） | 8 帧 256²（论文写 16 帧） |
| 帧率 | — | 4 fps |
| batch | 有效 batch 256 | 8/GPU × 32 GPU |
| 精度 | bf16 | bf16 |
| 优化器 | AdamW，wd 0.04 | AdamW，lr 4.25e-4，wd 0.04 |
| 迭代/轮次 | 252K 迭代 | 315 epochs × 300 iter |
| 损失 | L1（latent，mask 位置） | L1 teacher-forcing + 2 步 rollout |
| EMA | 0.99925 | 无（编码器冻结） |
| 参考硬件 | 128×H100 | 4 节点×8 卡 |

## 附录 B：环境自检清单

| 检查 | 命令 | 期望 |
|---|---|---|
| GPU 识别 | `nvidia-smi` | 显示 RTX 5060 Ti |
| CUDA 可用 | C++ 冒烟程序 | `cuda available: 1` |
| 算力版本 | `torch.cuda.get_device_capability()` | `(12, 0)` |
| PyTorch 版本 | `python -c "import torch; print(torch.__version__)"` | `2.8.0+cu128` |
| OpenCV | `pkg-config --modversion opencv4` | `4.5.x` |
| 磁盘 | `df -h` | 权重+数据 ≥ 50GB 可用 |
