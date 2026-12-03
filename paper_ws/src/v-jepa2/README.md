# V-JEPA 2 推理复现（C++ / LibTorch）

用 **C++ + LibTorch** 复现 Meta **V-JEPA 2** 的前向推理，并与**官方 PyTorch 参考实现**
（`facebookresearch/vjepa2` @ `204698b`）逐层对拍：

1. **编码器**（ViT-L / ViT-g / ViT-g-384，RoPE + 3D patch embed）；
2. **预训练 predictor**（12 层 / 384 维 / mask token，可选加分项）；
3. **V-JEPA 2-AC 世界模型**（冻结 ViT-g 编码器 + 24 层动作条件因果 predictor，
   teacher-forcing L1 损失）。

> **验证口径（必读）**：本机没有 NVIDIA 驱动/GPU。数值验证分两层：
>
> 1. **主验证（覆盖全部模型）**：官方 PyTorch **随机初始化权重**（seed=0，按官方
>    state_dict 键/shape 导出的 manifest）+ 官方 PyTorch 前向金标准，C++ 加载同一份
>    manifest 前向并逐张量比较。
> 2. **真实官方权重（仅 ViT-L）**：收尾阶段经 HF 官方镜像取得官方 **ViT-L 推理权重**
>    （EMA `target_encoder` + `predictor`，`data/weights/vitl_real.bin`），用
>    `tools/export_golden_real.py` 调官方 PyTorch 前向生成 `enc_vitl_real`（27 张量）/
>    `pred_vitl_real`（16 张量）金标准，C++ 对拍**全部 `max|Δ|=0`（bit-exact）**。
>
> 也就是说：**ViT-L 编码器 + 预训练 predictor 已用真实官方权重完成数值一致性验证**；
> 收尾阶段还通过 HF 社区镜像取得了**官方 V-JEPA 2-AC 权重**（`lucid-dl/vjepa2-ac-vitg`
> 的 `OFFICIAL/model.safetensors`，其 metadata 指向官方 `dl.fbaipublicfiles.com/.../vjepa2-ac-vitg.pt`），
> 导入为 `data/weights/ac_vitg_real.bin`（784/784 键，含真实 ViT-g 编码器 + AC predictor），
> 因此**阶段 2 的动作条件预测已可用真实权重做语义验收**。ViT-g / ViT-H 的独立预训练权重
> 仍未下载（其编码器权重已在 AC ckpt 内）。GPU/CUDA 路径**未实测**。
> 详见 [results/parity_report.md](results/parity_report.md) §4.4/§8.4、
> [results/weights_manifest.md](results/weights_manifest.md) §6。

---

## 目录位置（先看这里）

本仓库有**两份内容等价的代码树**：

| 位置 | 用途 |
|---|---|
| **`/home/nepenthe/zmf/Paper/paper_ws/src/v-jepa2`** | **最终交付目录（完全自包含，功能齐全）**：全部源码、头文件、CMake、`tools/`、`tests/`、`docs/`、`results/` 报告与图；**全部数据** `data/`（35 GB：所有权重 manifest、官方原始 ViT-L ckpt、金标准、测试样本、输出）、**Python 参考环境** `.venv/`（1.1 GB，torch 2.8.0+cpu）、**官方参考仓库** `third_party/vjepa2/`（只读 checkout @204698b）、已编译 `build/`。在这一个目录里即可完成**下载→编译→金标准生成→全量验收→两阶段演示** |
| `/home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2_cpp` | 开发工作区（源码与交付目录同步；其 `data/`、`.setup/venv`、`vjepa2/` 现在都是指向交付目录的**软链接**，不再有第二份大文件）；之前本文里 `cd vjepa2_cpp` 指这里，现在推荐直接用交付目录 |

在**交付目录**里最省事：

```bash
cd /home/nepenthe/zmf/Paper/paper_ws/src/v-jepa2
./run_demo.sh all                          # 两阶段 latent 空间正确性验收（自动找 .venv / data / build）
#   -> 打开 results/visual_acceptance.html（另有 visual_acceptance.pdf 可打印）
tools/heavy_run.sh -- bash tests/run_all.sh --audit   # 全量数值验收（36 项 + 独立复核）
```

`run_demo.sh` 会自动找 python / 权重 / 已编译二进制；缺二进制会现场 `cmake --build -j8`。
两个目录的 `src/ include/ tools/ tests/` 内容一致。

---

## 0. 结论速览

| 模块 | 测试 | 结果 |
|---|---|---|
| 算子（RoPE/3D RoPE/AC 1D RoPE/SDPA bool mask/Conv3d/LayerNorm/GELU/MLP） | 9 用例 | **bit-exact**（`max|Δ|=0`，atol=1e-6） |
| ViT-L 编码器 16f/256² + 27 个逐层张量 | `enc_vitl_256` | **bit-exact** |
| ViT-L 编码器 128px 输入（非原生分辨率）+ 逐层 | `enc_vitl_128in` | **bit-exact** |
| ViT-L masked encoder（`apply_masks` + RoPE 全局 id） | `enc_vitl_masked` | **bit-exact** |
| ViT-L 4f/128² + 逐层 | `enc_vitl_small_layers` | **bit-exact** |
| ViT-L bf16 前向 | `enc_vitl_bf16` | **bit-exact** |
| ViT-g 编码器 16f/256² | `enc_vitg_256` | **bit-exact** |
| ViT-g-384 编码器 16f/384² | `enc_vitg_384_16f` | **bit-exact** |
| ViT-g 编码器 64f/256²（压力用例） | `enc_vitg_64f_256` | **bit-exact** |
| 预训练 predictor（ViT-L，mask_ctx/mask_tgt 50/50） | `pred_vitl` | **bit-exact**（16 张量） |
| AC 逐层（T=2/256px，33 张量含 h/h_norm/pred/pred_norm/loss_l1） | `ac_layers` | **bit-exact** |
| AC 8 帧 teacher-forcing（6 张量，loss_l1=1.135638） | `ac_vitg` | **bit-exact** |
| AC 端到端 `.npz` 轨迹路径（解码+预处理+动作构造+前向） | `--traj ... --frames 2` vs `ac_layers` | **bit-exact** |
| **真实官方权重**：ViT-L 编码器 16f/256² + 27 逐层张量 | `enc_vitl_real` | **bit-exact** |
| **真实官方权重**：ViT-L 预训练 predictor（16 张量） | `pred_vitl_real` | **bit-exact** |
| **真实图片/视频定性验证**（6 张真实图 + Kinetics 真实视频，ViT-L 官方权重） | `tools/visual_validation.py` | C++/PyTorch bit-exact；语义/时序结构合理（见下） |
| **两阶段 latent 空间正确性验收**：掩码 latent 预测 / 动作→未来 latent | `run_demo.sh` → `results/visual_acceptance.html` | 阶段1 PASS（cos 0.579 vs 0.331 基线，C++/PyTorch bit-exact）；阶段2 管线 PASS + franka 语义 PASS（cos/LN-L1 均优于 copy 基线） |

CPU（AMD Ryzen 7 7800X3D，8C/16T）上的性能与峰值 RSS 见
[results/perf.md](results/perf.md)；多形状回归见 [results/multi_shape.md](results/multi_shape.md)。
所有数字与阈值、命令都记录在 `results/` 下，可复现。

---

## 1. 环境

### 1.1 目标（GPU）环境（官方推荐，**本仓库未实测**）

| 组件 | 版本 |
|---|---|
| GPU | NVIDIA RTX 5060 Ti（sm_120 / Blackwell） |
| 驱动 | 595.99.02（`nvidia-driver-595-open`） |
| LibTorch | **2.8.0+cu128** 或 2.9.x cu128，**cxx11-abi** |
| Python 参考环境 | torch **2.8.0+cu128**（与 LibTorch 同版本） |
| CUDA Toolkit | 12.8（只跑推理可只装 cudart/cublas） |
| 编译器 / CMake | g++ 11.4 / CMake 3.22 |
| 其他 | OpenCV 4.5（仅 `--video` 路径需要）、ZLIB（`.npz` 解压） |

```bash
# LibTorch cu128（官方 zip）
wget https://download.pytorch.org/libtorch/cu128/libtorch-cxx11-abi-shared-with-deps-2.8.0%2Bcu128.zip
unzip libtorch-*.zip -d /opt/libtorch          # -> /opt/libtorch/libtorch
export TORCHROOT=/opt/libtorch/libtorch

# Python 参考环境（可选，仅生成权重/金标准与独立复核时需要）
uv venv ~/vjepa2-ref
uv pip install --python ~/vjepa2-ref/bin/python \
  torch==2.8.0 torchvision einops timm safetensors numpy scipy opencv-python \
  --index-url https://download.pytorch.org/whl/cu128
# 官方源不通时可用镜像：--index-url https://mirrors.aliyun.com/pytorch-wheels/cu128/
```

### 1.2 本机实际验证环境（CPU-only）

| 项 | 值 |
|---|---|
| 机器 | AMD Ryzen 7 7800X3D（8C/16T），22 GB RAM，**无 NVIDIA 驱动/GPU** |
| LibTorch | 直接复用 pip wheel 自带的 CPU 版：`.setup/venv/lib/python3.10/site-packages/torch`（torch **2.8.0+cpu**） |
| Python | 交付树内置 `.venv/bin/python`（torch **2.8.0+cpu**；本机由 `.setup/venv` 迁入；开发工作区 `.setup/venv` 为指向它的软链接）。依赖版本快照见 `requirements.txt` |
| 网络 | `download.pytorch.org`、`dl.fbaipublicfiles.com` 不通 → 无法下载官方 `.pt` |
| OpenCV | 系统 OpenCV 4.5.4（C++，`--video` 路径可用） |
| ZLIB | 有（`.npz` 解压可用） |

> GPU 上只需把 `TORCHROOT` 换成官方 cu128 LibTorch、重新 `cmake` 构建，运行加
> `--device cuda`；本仓库未在 GPU 上跑过，不背书 GPU 数值/性能。

### 1.3 环境自检

```bash
nvidia-smi                 # GPU 机器：应显示 RTX 5060 Ti
$PY -c "import torch; print(torch.__version__, torch.cuda.is_available())"
# 本机期望输出：2.8.0+cpu False
```

---

## 2. 构建

```bash
cd vjepa2_cpp

# 方式 A：本机 CPU（pip wheel 自带 LibTorch，已验证）
TORCHROOT=.venv/lib/python3.10/site-packages/torch

# 方式 B：GPU 机器（官方 cu128 LibTorch）
# TORCHROOT=/opt/libtorch/libtorch

cmake -S . -B build -DCMAKE_PREFIX_PATH=$TORCHROOT -DCMAKE_BUILD_TYPE=Release
cmake --build build -j16
```

产物：

```
build/vjepa2_encode      # 编码器
build/vjepa2_predict     # 预训练 predictor
build/vjepa2_ac          # V-JEPA 2-AC
build/vjepa2_ops_test    # 算子单测
```

CMake 会把 LibTorch 的 `lib/` 写进 RPATH，一般无需 `LD_LIBRARY_PATH`；若运行时找不到
`libtorch*.so`，追加：

```bash
export LD_LIBRARY_PATH=$TORCHROOT/lib:$LD_LIBRARY_PATH
```

`OpenCV` 与 `ZLIB` 是可选依赖（`find_package(... QUIET)`）：缺 OpenCV 时 `--video` 会
报 “video backend not compiled in”，其余路径不受影响；缺 ZLIB 时 AC 的 `--traj .npz`
不可用，但仍可用 `--inputs-from` / `--input+--actions+--states`。

---

## 3. 权重导出（D2 前半）

官方权重：

- `dl.fbaipublicfiles.com` / `huggingface.co` 在本机**不可达**。
- **ViT-L 官方推理权重已取得**：2026-12-03 经 HF 官方镜像 `hf-mirror.com` 下载
  `facebook/vjepa2-vitl-fpc64-256` 的 `original/model.pth`（5.13 GB，sha256
  `5346856e…`，与 HF LFS oid 一致），缓存在 `data/weights/_ckpt/vitl.pt`，并已导出为
  `data/weights/vitl_real.bin`（`--ckpt` 路径；`meta.source=ckpt:...`）。
- **V-JEPA 2-AC 官方权重已取得**：经 HF 社区镜像 `lucid-dl/vjepa2-ac-vitg` 下载
  `OFFICIAL/model.safetensors`（5.27 GB，sha256 `67b4fac8…`），其文件元数据明确记录
  `source=https://dl.fbaipublicfiles.com/vjepa2/vjepa2-ac-vitg.pt`、license=MIT；
  用 `tools/import_official_ac.py` 转为 `data/weights/ac_vitg_real.bin|json`
  （784/784 键，`assign_manifest` 严格校验通过；patch-embed 键名做
  `patch_embed.{weight,bias} → patch_embed.proj.{weight,bias}` 重映射）。
- ViT-g（16.5 GB）/ ViT-H（10.4 GB）独立预训练权重未下载完；AC ckpt 内已含真实
  ViT-g 编码器权重。

GPU 机器上仍可按官方直链下载（本机不可达）：

```bash
wget https://dl.fbaipublicfiles.com/vjepa2/vitl.pt
wget https://dl.fbaipublicfiles.com/vjepa2/vitg.pt
wget https://dl.fbaipublicfiles.com/vjepa2/vitg-384.pt
wget https://dl.fbaipublicfiles.com/vjepa2/vjepa2-ac-vitg.pt
```

真实权重导出示例（本机已执行前两条）：

```bash
# 官方 ViT-L ckpt（含 target_encoder + predictor）
$PY tools/export_weights.py --model vitl --ckpt data/weights/_ckpt/vitl.pt --out data/weights/vitl_real
# 用真实权重生成 official-forward 金标准（新增，见 §4）
tools/heavy_run.sh -- $PY tools/export_golden_real.py
# 用真实权重对拍
tools/heavy_run.sh -- ./build/vjepa2_encode --weights data/weights/vitl_real.bin \
  --inputs-from data/golden/enc_vitl_real --compare data/golden/enc_vitl_real
tools/heavy_run.sh -- ./build/vjepa2_predict --weights data/weights/vitl_real.bin \
  --inputs-from data/golden/pred_vitl_real --compare data/golden/pred_vitl_real
```

导出成 C++ 读取的 `data/weights/<name>.bin + .json` manifest（键名按官方 state_dict
清洗：去掉 `module.`/`backbone.`、忽略 `pos_embed`，见 `docs/SPEC.md` §2）：

```bash
PY=.venv/bin/python

# 有官方 .pt（GPU 机器）：
$PY tools/export_weights.py --model vitl --ckpt /path/vitl.pt
$PY tools/export_weights.py --model vitg --ckpt /path/vitg.pt
$PY tools/export_weights.py --model vitg384 --ckpt /path/vitg-384.pt --img-size 384
$PY tools/export_weights.py --model ac   --ckpt /path/vjepa2-ac-vitg.pt

# 本机（无官方权重）：可复现的随机初始化导出 —— 本仓库的验证即使用这组权重
$PY tools/export_weights.py --model vitl     --random-init --seed 0
$PY tools/export_weights.py --model vitg     --random-init --seed 0
$PY tools/export_weights.py --model vitg384  --random-init --seed 0 --img-size 384
$PY tools/export_weights.py --model ac       --random-init --seed 0

# 校验 manifest（键/shape/数值；--build-model 会构建官方 PyTorch 模块对 key/shape）
$PY tools/verify_weights.py vitl vitg ac_vitg --deep --build-model
```

每个 manifest 的 `meta` 记录 `source`（`random-init` 或 `ckpt:<path>`）、`seed`、
`kind`（`pretrain`/`ac`）、`keys_loaded`/`keys_expected`/`extra_in_manifest`、模型
config、torch 版本等。`extra_in_manifest` 表示 manifest 里存在但该次运行未加载的键
（例如编码器测试不需要 `predictor.*`），属正常现象。

---

## 4. 金标准生成（D2 后半）

金标准由**官方 PyTorch 参考实现**（只读 checkout `../vjepa2`，commit `204698b`）在
CPU fp32 上实际前向产生，随机输入全部用固定 seed 的 `torch.Generator`：

```bash
$PY tools/prepare_samples.py                 # data/samples 小样本 + 预处理自检
$PY tools/export_golden.py                   # 重新生成 data/golden/**（需第 3 步的权重）
$PY tools/export_golden.py --only enc_vitl_256   # 只重生成单个 run
$PY tools/export_golden.py --verify          # 重载权重复算，断言 max|Δ|<1e-6
$PY tools/export_golden.py --manifest-md results/golden_manifest.md
$PY tools/export_golden.py --list            # 列出全部 run

# 真实官方 ViT-L 权重（vitl_real.bin）对应的 official-forward 金标准：
tools/heavy_run.sh -- $PY tools/export_golden_real.py
# -> data/golden/enc_vitl_real（27 张量）与 data/golden/pred_vitl_real（16 张量）
```

格式契约（`docs/SPEC.md` §3）：`data/golden/<run>/{index.json,inputs.json,inputs.bin,<tensor>.bin}`。
每个 run 的完整张量清单/用途见 [`data/golden/README.md`](data/golden/README.md)。

---

## 5. 命令行用法（D6）

通用约定：

- **退出码**：`0` 成功且 parity 通过；`2` parity 超阈值；`1` 运行错误。
- **parity 阈值**（可用 `--atol/--min-cos` 覆盖）：fp32 `max|Δ|<1e-5 且 cos>0.99999`；
  bf16 `max|Δ|<1e-2 且 cos>0.999`；算子单测 `max|Δ|<1e-6`。
- `--dump DIR`：把本次输出按金标准容器格式（float32）写出，供 Python 侧独立复核。
- `--dump-layers`：额外输出中间层（名字见 `docs/SPEC.md` §5）。
- `--parity-json FILE`：把逐张量 parity 结果写成 JSON（便于汇总/报告）。

### 5.1 编码器 `vjepa2_encode`

```bash
# (a) 与金标准严格对拍（--inputs-from 读 golden 的 inputs.bin）
./build/vjepa2_encode --weights data/weights/vitl.bin \
  --inputs-from data/golden/enc_vitl_256 --compare data/golden/enc_vitl_256 \
  --dump data/out/enc_vitl_256 --dump-layers --parity-json /tmp/enc.json

# (b) 裸 float32 clip：--input file.bin --input-shape B,3,T,H,W
./build/vjepa2_encode --weights data/weights/vitl.bin \
  --input data/samples/clip_16x256.bin --input-shape 1,3,16,256,256

# (c) mp4 视频（需编译期找到 OpenCV）：抽 16 帧、缩放到 256
./build/vjepa2_encode --weights data/weights/vitl.bin \
  --video data/samples/test_video.mp4 --frames 16 --res 256

# 其他参数：--dtype fp32|bf16  --device cpu|cuda  --batch B
#          --prefix target_encoder|encoder|<none>  --atol/--min-cos
```

输出 `out`：`[B, (T/tubelet)·(H/patch)·(W/patch), D]`，例如 ViT-L 16f/256² →
`[1, 2048, 1024]`；`--dump-layers` 时为 `tr.patch_embed`、`tr.block.00…NN`、`tr.norm`、`out`。

### 5.2 预训练 predictor `vjepa2_predict`

```bash
# (a) 金标准模式（x_ctx/mask_ctx/mask_tgt/mask_index 全从 golden inputs.bin 读）
./build/vjepa2_predict --weights data/weights/vitl.bin \
  --inputs-from data/golden/pred_vitl --compare data/golden/pred_vitl \
  --dump data/out/pred_vitl --parity-json /tmp/pred.json

# (b) 手工输入：context 编码特征 + 两组 token 索引
./build/vjepa2_predict --weights data/weights/vitl.bin \
  --input x_ctx.bin --input-shape 2,1024,1024 \
  --mask-ctx mask_ctx.bin --mask-ctx-shape 2,1024 \
  --mask-tgt mask_tgt.bin --mask-tgt-shape 2,1024 --mask-index 1
```

输出 `out [B,K_tgt,D]`；`--dump-layers`：`pred.predictor_embed`、`pred.block.00…11`、
`pred.norm`、`pred.proj`、`out`。

> 说明：`--prefix` 默认按权重 `kind` 推断（pretrain → `target_encoder`）；predictor 权重
> 实际在 `predictor.` 前缀下，程序探测失败后会自动回退到 `predictor` 并打印一行
> `note: prefix 'target_encoder' has no predictor weights; using 'predictor'`。这是**预期
> 行为**，不是错误；也可显式传 `--prefix predictor` 消除提示。

### 5.3 V-JEPA 2-AC `vjepa2_ac`

```bash
# (a) 金标准模式 + teacher-forcing L1（报告 D4 的复现命令）
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
  --inputs-from data/golden/ac_vitg --compare data/golden/ac_vitg \
  --teacher-forcing-loss 1 --dump data/out/ac_vitg --parity-json /tmp/ac.json

# (b) 端到端 .npz 轨迹：C++ 自己读 npz → 预处理 → 构造 actions → 前向
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
  --traj ../vjepa2/notebooks/franka_example_traj.npz --frames 2 \
  --compare data/golden/ac_layers --dump-layers --parity-json /tmp/ac_npz.json

# (c) 裸张量：clip + actions + states
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
  --input data/samples/clip_8x256.bin --input-shape 1,3,8,256,256 \
  --actions data/samples/actions.bin --states data/samples/states.bin \
  --teacher-forcing-loss 1
```

输出：`h [B,T·HW,D]`（逐帧编码，未归一化）、`h_norm`、`pred [B,(T-1)·HW,D]`、
`pred_norm`、`loss_l1 [1]`、`pred_next [B,HW,D]`；`--dump-layers` 额外输出
`enc.block.NN`（可选）、`ac.predictor_embed`、`ac.block.00…23`、`ac.norm`、`ac.proj`。
`--dump-inputs DIR` 可把预处理后的 clip/actions/states 写成金标准输入格式，便于排查。

> 任务文档写 “franka 轨迹 8 帧”，但官方 `notebooks/franka_example_traj.npz` **实际只有
> 2 帧**；本仓库的 T=8 用例用确定性平铺规则 `frame t ← 源帧 t % 2` 构造，manifest 与
> 报告中均已注明（见 `data/golden/README.md` 与 `docs/SPEC.md` §9）。

### 5.4 退出码语义（写进 CI/脚本时）

```bash
./build/vjepa2_encode --weights W.bin --inputs-from G --compare G ; echo $?
# 0 = 通过；2 = 超阈值（打印逐张量表）；1 = 运行错误（缺文件/坏权重等）
```

---

## 6. 验收（D3/D4/D5）

### 6.1 一键验收 `tests/run_all.sh`

```bash
# !! 重负载：必须经 tools/heavy_run.sh 串行 + 内存看门狗（见 §8 第 10 条）
tools/heavy_run.sh -- bash tests/run_all.sh             # 默认：算子 + 编码器/predictor/AC parity + 多形状
tools/heavy_run.sh -- bash tests/run_all.sh --audit     # 追加独立复核（NumPy float64 vs C++ --dump）
tools/heavy_run.sh -- bash tests/run_all.sh --perf      # 追加性能/峰值 RSS 矩阵（tools/bench.py）
tools/heavy_run.sh -- bash tests/run_all.sh --quick     # 跳过 ViT-g（省时间）
tools/heavy_run.sh -- bash tests/run_all.sh --heavy     # 额外尝试 ViT-g T=64 / 384px 重形状
```

产物：`results/run_all/summary.{tsv,md}` 汇总表、`results/run_all/logs/*.log`、
`results/run_all/parity/*.json`。退出码：无 FAIL 即 0（SKIP 允许）。
默认套件已包含**真实官方 ViT-L 权重**的两条用例 `enc_vitl_real` / `pred_vitl_real`
（`vitl_real.bin` 与对应 golden 存在时自动启用，否则标 SKIP）。

### 6.2 独立复核 `tools/check_dump.py`

**不复用 C++ 的 `--compare` 判据**：直接读 C++ `--dump` 写出的原始张量与 golden，
用 NumPy **float64** 重新计算 `max|Δ|`、`cos`，并检查 **shape 完全一致**、无 NaN/Inf。

```bash
# 1) 先跑 C++ 把 dump 写出来（--dump-layers 视 golden 而定）
./build/vjepa2_encode --weights data/weights/vitl.bin \
  --inputs-from data/golden/enc_vitl_256 --dump data/out/enc_vitl_256 --dump-layers

# 2) 独立复核（退出码同 0/2/1；--json 落盘逐张量结果）
python3 tools/check_dump.py --golden data/golden/enc_vitl_256 \
  --dump data/out/enc_vitl_256 --json results/audit/enc_vitl_256.json
```

bf16 golden（`meta.dtype=bf16`）会自动采用 bf16 阈值；`--atol/--min-cos` 可覆盖。

### 6.3 性能/显存基准 `tools/bench.py`

CPU-only 机器没有显存概念，报告 **wall time + 峰值 RSS**（`/usr/bin/time -v`）。

```bash
export TORCHROOT=.../site-packages/torch

# 单条
tools/heavy_run.sh -- python3 tools/bench.py run --label my_case \
  --json results/bench_raw.json -- \
  ./build/vjepa2_encode --weights data/weights/vitl.bin \
  --input data/samples/clip_16x256.bin --input-shape 1,3,16,256,256

# 整个矩阵（串行、带内存看门狗）
tools/heavy_run.sh -- python3 tools/bench.py matrix \
  --file results/bench_matrix.json --json results/bench_raw.json \
  --md results/bench_summary.md [--only vitg]
```

> **重负载必须串行**：本机 22 GiB RAM + 仅 2 GiB swap。ViT-g（~4 GB 权重）、AC（~11 GB
> 峰值）等前向、`tests/run_all.sh`、`tools/bench.py`、大模型导出/编译**必须**经
> [`tools/heavy_run.sh`](tools/heavy_run.sh) 运行（`flock` 串行 + `MemAvailable` 看门狗，
> 低于阈值 kill 进程组）。2026-12-03 曾因多进程并行重负载把整机打到 swap thrash 卡死，
> 复盘见 [`results/freeze_postmortem.md`](results/freeze_postmortem.md)。

### 6.4 真实图片 / 视频验证（定性 + 语义）

数值 parity 之外，用**真实照片**与**真实视频**跑 C++ 前向，检查（a）与官方 PyTorch 是否
bit-exact，（b）真实权重下的表征是否有语义/时序结构：

```bash
tools/heavy_run.sh -- .setup/venv/bin/python tools/visual_validation.py
# -> results/visual_validation.md + results/visual_validation/*.png
```

数据：6 张真实图片（4 张 Ubuntu 壁纸 + 官方 franka 轨迹的 2 帧真实机器人观测）、
Kinetics-mini 的 “bowling” 真实视频（15 fps / 480×270 / 150 帧，采样 16 帧；官方 demo 同款）。
预处理按官方 eval transform（短边 292 → 中心裁剪 256 → ImageNet 归一化）。

| 检查 | 结果 |
|---|---|
| 图片 batch `[6,3,2,256,256]` C++ vs PyTorch | `max\|Δ\|=0`，cos=1.000000000000 |
| 视频 `[1,3,16,256,256]` C++ vs PyTorch | `max\|Δ\|=0`，cos=1.000000000000 |
| 同场景不同配色（jj_light vs jj_dark） | cos **0.961** |
| 相邻真实机器人帧（franka 0 vs 1） | cos **0.969** |
| 无关场景（jj_light vs 花卉 / franka vs 风景） | cos 0.616 / 0.516 |
| 视频相邻 tubelet step 平均 cos | **0.907**（远端 step 仍 0.78+，因该片段场景较静态） |
| 预训练 predictor（前一半 token → 后一半） | C++ vs PyTorch `max\|Δ\|=0`；预测 vs 真实 latent 平均 cos **0.449**（随机权重应≈0） |

图：`results/visual_validation/images_similarity.png`（输入图 + 相似度热力图）、
`video_frames.png`（采样帧）、`video_temporal.png`（时序一致性 + 预测器）。完整数字与复现命令：
[results/visual_validation.md](results/visual_validation.md)。

### 6.5 两阶段 **latent 空间正确性验收**（`run_demo.sh` → `results/visual_acceptance.html`）

JEPA 的训练目标是**预测被掩码区域的表征**（latent），不是重建像素，所以验收也应在 latent 空间做。
本启动器跑通两个阶段（数值全走 C++，参考值来自官方 PyTorch），生成一个**纯 latent 指标**的
自包含 HTML 验收页：

```bash
cd /home/nepenthe/zmf/Paper/paper_ws/src/v-jepa2
./run_demo.sh all        # 两阶段 + 生成 results/visual_acceptance.html / .pdf / stage_demo.md
./run_demo.sh pretrain   # 只跑阶段 1
./run_demo.sh ac         # 只跑阶段 2
# 可调：--num-images 5  --action "0.05,0,0,0,0,0,-0.5"  --ac-weights <bin>
```

页面内容（**全部为 latent 指标，像素图仅作补充、不作判据**）：

- **latent / latent 空间解释**：latent = 编码器对每个 16×16 patch（或时空 tubelet）输出的高维向量
  （ViT-L 1024 维、AC 的 ViT-g 1408 维）；latent 空间 = 所有这些向量的空间，用余弦/距离度量；
  JEPA 让 predictor 输出接近 target-encoder 输出（L1 损失），因此“预测是否正确”用 latent 空间度量。
- **阶段 1（5 张真实图片，masked latent prediction，ViT-L 官方真实权重）**：
  每张图 8×8 patch 块掩码（64/256 token），比较 predictor 输出与 target-encoder latent，并给出
  4 组基线：上下文最近邻复制、上下文 latent 均值、其他图片同位置 latent、以及 C++/PyTorch parity。
- **阶段 2（V-JEPA 2-AC，官方真实权重）**：5 张图片 + 固定动作的未来 latent；报告相对当前帧的漂移；
  对唯一有真实未来 latent 的官方 franka 两帧转移，比较 predictor 与 copy-current 基线。

实测结果（2026-12-03，本机）：

| 阶段 | 关键 latent 指标 |
|---|---|
| 1 预训练（ViT-L 官方真实权重） | C++ vs PyTorch **bit-exact**；预测 vs 真实 target cos **0.579**（NN-copy 0.470 / ctx-mean 0.556 / 其他图片 0.331）；L1 **0.567**（ctx-mean 0.580 / NN-copy 0.726）→ **PASS**（明显优于其他图片基线；ctx-mean 是强平凡基线，如实标注） |
| 2 AC（官方真实权重） | C++ vs PyTorch：h 逐元素一致、pred rel-L2 **2.4e-6** → 管线 **PASS**；franka 真实转移：预测 vs 真实下一帧 cos **0.708**（copy-current 0.611）、LN 空间 L1 **0.4375**（copy-current 0.5288）→ 语义 **PASS** |

补充材料（不是验收判据）：`results/stage_demo/pretrain.png`、`ac.png` 是真实 patch 检索的
图像化展示（无像素解码器，块状属正常）；`results/decoder/README.md` 是自训练像素解码器实验
（即使输入真实 latent，重建 PSNR 也只有 ~2.6 dB，说明 JEPA 特征不保像素细节）。

输出：`results/visual_acceptance.html` / `.pdf`、`results/stage_demo.md`、
`results/stage_demo/{pretrain,ac}_latent_panel.png`、`results/stage_demo/{pretrain,ac}.json`
（含逐图/逐行 latent 指标与基线）。

### 6.6 结果索引

| 文件 | 内容 |
|---|---|
| [results/parity_report.md](results/parity_report.md) | D3：逐模型/逐层 parity 表（max|Δ|/cos/阈值/退出码）、权重与 golden 口径 |
| [results/ac_teacher_forcing.md](results/ac_teacher_forcing.md) | D4：AC h/h_norm/pred/pred_norm/loss_l1 误差、npz 端到端证据、复现命令 |
| [results/perf.md](results/perf.md) | D5：编码器/predictor/AC 的 wall time、峰值 RSS、bf16、SKIP 原因 |
| [results/multi_shape.md](results/multi_shape.md) | D5：多形状回归矩阵（B/T/res/dtype × vitl/vitg/AC） |
| [results/visual_validation.md](results/visual_validation.md) | 真实图片/视频验证：C++/PyTorch bit-exact + 语义/时序一致性（ViT-L 官方权重） |
| [results/visual_acceptance.html](results/visual_acceptance.html) | **两阶段 latent 空间正确性验收页**（自包含 HTML；latent 指标表/柱状图/基线对比/判据） |
| `results/visual_acceptance.pdf` | 同上，可打印/离线查看 |
| [results/stage_demo.md](results/stage_demo.md) | latent 验收文字报告；图与原始数字在 `results/stage_demo/` |
| `results/run_all/summary.md` | 最近一次 `tests/run_all.sh` 的 PASS/FAIL/SKIP 汇总 |
| `results/run_all/parity/*.json` | C++ `--parity-json` 原始逐张量数据 |
| `results/enc_vitl_real_parity.json`、`results/pred_vitl_real_parity.json` | **真实官方 ViT-L 权重**的逐张量 parity（全部 max\|Δ\|=0） |
| `results/audit/*.json`、`results/run_all/recheck_*.json` | check_dump.py 独立复核原始数据 |

---

## 7. 目录结构

```
vjepa2_cpp/
├── CMakeLists.txt
├── README.md
├── docs/SPEC.md                 # 冻结的接口契约（格式/命名/数值要点）
├── include/vjepa2/              # 头文件
├── src/
│   ├── main_{encode,predict,ac}.cpp
│   ├── common/json/io/weight_loader/golden/nn/...   # 基础设施
│   └── model/                   # rope3d, attention, ac_attention, block, ac_block,
│                                # patch_embed, encoder, predictor, ac_predictor, ac_model
├── tests/
│   ├── test_ops.cpp             # 算子单测（对照 data/golden/ops/**）
│   └── run_all.sh               # 一键验收
├── tools/
│   ├── vjepa2_ref.py            # 官方模块包装（权重加载/金标准前向）
│   ├── export_weights.py        # state_dict -> .bin/.json manifest
│   ├── verify_weights.py        # manifest 校验
│   ├── export_golden.py         # 官方 PyTorch 金标准导出（--verify/--list/--manifest-md）
│   ├── prepare_samples.py       # data/samples 构造 + 预处理自检
│   ├── check_dump.py            # 独立复核（NumPy float64）
│   └── bench.py                 # wall time / 峰值 RSS 基准
├── data/
│   ├── weights/                 # *.bin + *.json（本机为 random-init，见 §3）
│   ├── golden/                  # 官方 PyTorch 金标准（见 data/golden/README.md）
│   ├── samples/                 # 小样本 / 合成确定性输入（多形状回归用）
│   └── out/                     # --dump 输出（临时）
├── results/                     # 报告 + 原始 parity JSON + 日志
└── build/                       # CMake 产物
```

---

## 8. 已知限制与未验证项

1. **无 GPU**：本仓库所有数值/性能均在 CPU（torch 2.8.0+cpu）上完成。`--device cuda`
   与官方 cu128 LibTorch 构建路径**未实测**；GPU 数值一致性、显存占用均无数据。
2. **官方预训练权重：ViT-L 与 V-JEPA 2-AC 已闭环**。ViT-L（官方 HF
   `original/model.pth`，EMA `target_encoder`）导出为 `vitl_real.bin`，有 official-forward
   金标准（`enc_vitl_real` 27 张量、`pred_vitl_real` 16 张量），C++ 对拍 **bit-exact**；
   V-JEPA 2-AC 官方 ckpt（含真实 ViT-g 编码器 + AC predictor）经社区镜像导入为
   `ac_vitg_real.bin`，C++ vs PyTorch `h` 一致、`pred` rel-L2 **2.4e-6**，并用于
   `results/visual_acceptance.html` 的真实动作条件预测验收。ViT-g / ViT-H 的**独立预训练**
   权重仍未取得（不影响 AC，因为 AC ckpt 已含 ViT-g 编码器）。
3. **bf16 覆盖有限**：官方 bf16 golden 只有 `enc_vitl_bf16`。predictor 的 bf16 由实现者
   与官方 bf16 前向做过逐张量比对（bit-exact），但该 golden 未随仓库分发；AC bf16 只有
   冒烟级用例，**没有**与官方 golden 的逐张量 parity 证据。
4. **AC 帧数**：官方 franka 轨迹只有 2 帧（任务文档写 8 帧为笔误）；T=8 用例为确定性
   平铺构造，不代表真实 8 帧轨迹。
5. **ViT-g 64f/384² 未跑完**：CPU 上预计 >10 min（且注意力激活内存极大），按任务约定
   标 SKIP，原因见 `results/perf.md`。ViT-g 64f/256² 的实际耗时/内存见同文件。
6. **LibTorch 版本**：仅在 torch 2.8.0（pip CPU wheel）上构建/运行过；官方要求
   cu128 2.8.0/2.9.x。版本不匹配（尤其 cxx11 ABI）可能导致链接或数值差异。
7. **`--video` 依赖 OpenCV**、`--traj .npz` 依赖 ZLIB；无这两个依赖时对应输入路径不可用，
   其余路径不受影响。mp4 路径只做了“能跑通 + 输出形状正确”的冒烟，未与 Python 预处理
   的逐像素 golden 对拍（视频解码器实现差异）。
8. **峰值 RSS** 是 CPU 进程内存，不等于 GPU 显存；GPU 显存需求未测。
9. 本仓库不包含训练/微调/CEM-MPC 规划（任务范围明确排除）。
9b. **真实图片/视频的语义结论只适用于 ViT-L**：本机只有 ViT-L 官方真实权重；ViT-g/AC 权重为
   随机初始化，`tools/visual_validation.py` 与 `tools/run_stage_demo.py --stage ac` 的语义结论
   不能外推到它们（数值 parity / 管线正确性仍有效）；阶段 2 要得到有意义的“未来帧”，需
   官方 AC 权重（`--ac-weights`）。
10. **内存/重负载约束**：本机 22 GiB RAM + 2 GiB swap；多进程并行重负载（多个 ≥4 GB 模型
    进程 + `-j16` 编译）会把整机打进 swap thrash（2026-12-03 实际发生过一次，整机卡死）。
    所有重负载必须经 [`tools/heavy_run.sh`](tools/heavy_run.sh) **串行**执行（`flock` +
    `MemAvailable` 看门狗，阈值默认 1500 MB，可用 `VJEPA2_MIN_AVAIL_MB` 提高）；编译建议
    `-j8` 且不要与模型前向并行。事件复盘见
    [`results/freeze_postmortem.md`](results/freeze_postmortem.md)。
11. **性能数据**：CPU-only 的 wall time / 峰值 RSS 见
    [`results/perf.md`](results/perf.md)（由 `tools/bench.py` + `tools/heavy_run.sh` 产生；
    被打断的 benchmark 由 Lead 在恢复阶段用同一 guard 串行重跑）。

---

## 9. 从零复现（无官方权重/无网络时的本机流程）

```bash
cd vjepa2_cpp
export TORCHROOT=.venv/lib/python3.10/site-packages/torch
PY=.venv/bin/python

# 1) 编译（-j8；编译也不要和模型前向同时跑）
tools/heavy_run.sh -- cmake -S . -B build -DCMAKE_PREFIX_PATH=$TORCHROOT -DCMAKE_BUILD_TYPE=Release
tools/heavy_run.sh -- cmake --build build -j8

# 2) 随机初始化权重 manifest（本仓库金标准/parity 用的就是这组，seed=0）
for m in vitl vitg ac; do
  tools/heavy_run.sh -- $PY tools/export_weights.py --model $m --random-init --seed 0
done
tools/heavy_run.sh -- $PY tools/export_weights.py --model vitg384 --random-init --seed 0 --img-size 384

# 3) 小样本 + 官方 PyTorch 金标准（需要 ../vjepa2 官方 checkout，只读）
$PY tools/prepare_samples.py
tools/heavy_run.sh -- $PY tools/export_golden.py            # 全部 golden
tools/heavy_run.sh -- $PY tools/export_golden.py --verify   # 可选：权重/前向自检 max|Δ|<1e-6

# 4) 一键验收（默认 + 独立复核）
tools/heavy_run.sh -- bash tests/run_all.sh --audit

# 5) 性能矩阵（可选）
tools/heavy_run.sh -- bash tests/run_all.sh --perf
```

> 有官方 `.pt` 时，只需要把第 2 步换成 `--ckpt`（见 §3），金标准与 C++ 代码均不用改
> （本机已用 HF 官方镜像取得的 ViT-L 权重验证过 `--ckpt` 导出路径，见
> [results/weights_manifest.md](results/weights_manifest.md) §6）。

---

## 10. 参考与许可

- 论文：V-JEPA 2, arXiv:[2506.09985](https://arxiv.org/abs/2506.09985)
- 代码：`facebookresearch/vjepa2` @ `204698b45b3712590f06245fbfba32d3be539812`（MIT）
- 本仓库仅用于复现/研究；官方**权重许可需单独确认**，不随仓库分发。
- 本机验证数据中所有“官方 PyTorch”数值均由 `../vjepa2` 只读 checkout 生成；
  C++ 侧实现见 `src/`，接口契约见 `docs/SPEC.md`。
