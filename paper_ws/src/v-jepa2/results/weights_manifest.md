# V-JEPA 2 C++ 复现 —— 权重清单与导出报告

> 交付物 D2 前半（权重导出）。对应 `tools/export_weights.py` / `tools/verify_weights.py`、
> 冻结格式 `docs/SPEC.md` §2。Owner: weights-tool。生成/校验时间 2026-12-03 14:13–14:50 CST。
>
> **一句话结论**：`data/weights/` 下 4 份可复现随机初始化权重（vitl / vitg / vitg384 / ac_vitg）
> + 1 份真实官方权重（vitl_real）已就绪，`verify_weights.py` 全绿；真实 ViT-g / AC 官方权重
> 因网络与体积限制未取得（下载命令与格式支持均已就绪，见 §6）。

---

## 0. TL;DR

| 项 | 状态 |
|---|---|
| 随机初始化权重（本仓库全部金标准/parity 使用的就是这组） | ✅ `vitl` / `vitg` / `vitg384` / `ac_vitg`，seed=0，同 seed 可复现 |
| 导出工具 | ✅ `tools/export_weights.py`（`--random-init` 默认 / `--ckpt` 支持 official-pt 与 HF safetensors） |
| 校验工具 | ✅ `tools/verify_weights.py`（结构 + offset 连续无洞 + dtype + 闭式 schema + 参数数 + 数值有限性；可选 `--deep --build-model --check-values`） |
| 校验结果 | ✅ 5 份 manifest 全部 PASS（含 14:44 重启后的轻量复核） |
| 真实 ViT-L 官方权重 | ✅ 已从 HF 官方镜像取得原始 ckpt 并导出 `vitl_real.bin`（sha256 已记录）；**并已用其完成 C++ 真实权重 parity：`enc_vitl_real` 27/27、`pred_vitl_real` 16/16，全部 max\|Δ\|=0**（§6.5） |
| 真实 ViT-g / ViT-H / AC 官方权重 | ⚠️ **未取得**（ViT-g 16.46 GB 需 ~55 min、ViT-H 10.37 GB 需 ~35 min；AC 官方未在 HF 发布）——命令见 §6 |
| 本机内存安全 | ✅ 逐 tensor 流式写盘；ckpt 路径用 `torch.load(mmap=True)`；单进程峰值 ~5.5 GB（AC 导出），已串行执行 |

---

## 1. 环境与依据

| 项 | 值 |
|---|---|
| 参考仓库（只读） | `/home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2` @ `204698b`（2026-03-23, main） |
| Python | `/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/bin/python`（venv，无 pip） |
| torch / timm | `2.8.0+cpu` / `1.0.31`（CPU fp32；本机无 GPU、无 NVIDIA 驱动） |
| 机器 | 16 核 CPU，22 GiB RAM，2 GiB swap，磁盘可用 ~385 GiB |
| 参考模型构建 | `tools/vjepa2_ref.py`（`build_encoder` / `build_predictor` / `build_ac` / `VARIANTS`）；直接 import 官方 `src/models/*` |
| 格式契约 | `docs/SPEC.md` §2：小端 float32、C 顺序、manifest 顺序拼接；键名清洗 `module.`/`backbone.`，跳过 `*pos_embed*` |

随机初始化约定（与 `vjepa2_ref.py` 一致，决定可复现性）：

- `kind=pretrain`：`torch.manual_seed(seed)` → `build_encoder`；`torch.manual_seed(seed+1)` → `build_predictor`；
- `kind=ac`：`build_ac(..., seed=seed)` 内部 encoder 用 `seed`、AC predictor 用 `seed+1`；
- 官方 ckpt 里的权重前缀清洗规则：删除 `module.`、`backbone.`；`pos_embed` 一律跳过（模型用 RoPE，
  本批 ckpt 实际没有 `pos_embed` 键，跳过逻辑仍保留以兼容旧 ckpt）；加载后**不得**再 `_rescale_blocks()`。

---

## 2. 交付文件清单（`data/weights/`）

所有 `.bin` 均为小端 float32、C 顺序、按 manifest `tensors` 的 offset 从 0 连续拼接到 EOF。
`params` 为元素数（= `total_bytes/4`）。C++ 与金标准侧统一以 **`weights_mode=manifest`**
读取（即 `data/weights/<name>.bin` + 同名 `.json`），不使用 `.pt`。

| 文件 | 类型 contents | 字节数 | 键数 | 参数量 | `meta.source` | `seed` | `img_size` / `num_frames` | `sha256(.bin)` |
|---|---|---|---|---|---|---|---|---|
| `vitl.bin` + `vitl.json` | pretrain：`target_encoder.*`(292) + `predictor.*`(160) | 1,303,885,312 | 452 | 325,971,328 | `random-init` | 0 | 256 / 64 | `056664df67108233366feddf4daa1b419bd5924236a6ee295f551f82db0997bb` |
| `vitg.bin` + `vitg.json` | pretrain：`target_encoder.*`(484) + `predictor.*`(160) | 4,138,221,056 | 644 | 1,034,555,264 | `random-init` | 0 | 256 / 64 | `d500a4329a51aafa1ba20b81bdf494465d76fc1eaaf992c25847dbc1d0277381` |
| `vitg384.bin` + `vitg384.json` | pretrain：同 vitg，`img_size=384` | 4,138,221,056 | 644 | 1,034,555,264 | `random-init` | 0 | **384** / 64 | `d500a4329a51aafa1ba20b81bdf494465d76fc1eaaf992c25847dbc1d0277381` |
| `ac_vitg.bin` + `ac_vitg.json` | ac：`encoder.*`(484) + `predictor.*`(300) | 5,269,579,776 | 784 | 1,317,394,944 | `random-init` | 0 | 256 / 64 | `6eb27bc6b7db39f83fe4932ad9773ec3111932dfae9386154b69eda2b54a4ea0` |
| `vitl_real.bin` + `vitl_real.json` | pretrain：官方 ckpt 的 `target_encoder`(EMA) + `predictor` | 1,303,885,312 | 452 | 325,971,328 | `ckpt:/…/data/weights/_ckpt/vitl.pt` | -1 | 256 / 64 | `c6f6b7432807316d8ca42508afff47d8ac6e615769e146f5b8a15609bb23e96b` |

补充信息：

| 文件 | `.json` 字节 | `sha256(.json)` | meta 关键字段 |
|---|---|---|---|
| `vitl.json` | 59,673 | `5c372db3b178c7e63e27737c493ab46b31dca7ed432c9db05cdb21f9c7bb434d` | `format=vjepa2-cpp-weights-v1`, `kind=pretrain`, `variant=vitl`, `arch=vit_large`, `torch=2.8.0+cpu` |
| `vitg.json` | 84,820 | `e7f9e11c48f987962df8b7bae2042e09412a6d1ac02a380577c6d1c2a5509145` | `variant=vitg`, `arch=vit_giant_xformers` |
| `vitg384.json` | 84,826 | `b3b261dff60f8133a0fca7c640783a02890e4b39fc8924e0fcf3811ebcd3fb12` | `variant=vitg384`, `img_size=384` |
| `ac_vitg.json` | 100,544 | `a7a481e83d6039da56f24bf9fc7c1be4d7ea68237528d3f8d633b9b383f313b5` | `kind=ac`, `variant=ac` |
| `vitl_real.json` | 59,848 | `091c300e563cd4ea836940b1a2d15d711354795845869e110398f5d8160d9fff` | 另有 `ckpt_sha256=5346856e…1f7012`、`seed=-1` |

参数分项：

| 文件 | encoder | predictor |
|---|---|---|
| vitl | 292 keys / 303,885,312 params（1,215,541,248 B） | 160 keys / 22,086,016 params（88,344,064 B） |
| vitg / vitg384 | 484 keys / 1,012,173,952 params（4,048,695,808 B） | 160 keys / 22,381,312 params（89,525,248 B） |
| ac_vitg | 484 keys / 1,012,173,952 params（4,048,695,808 B） | 300 keys / 305,220,992 params（1,220,883,968 B） |
| vitl_real | 292 / 303,885,312 | 160 / 22,086,016 |

> 说明：`vitg.bin` 与 `vitg384.bin` 的 **bin 字节完全相同**（sha256 相同）——这是正确行为，
> 不是复制错误：RoPE 模型没有 `pos_embed`，权重与 `img_size` 无关；只有 manifest 的
> `meta.encoder.img_size`（256 vs 384）不同。C++ 侧以 manifest 为准，**不要**用 bin 的 sha256 区分这两份权重。

> `vitl_real` 的 manifest 生成于 14:30（`ckpt_format`/`ckpt_encoder_key` 两个 meta 字段是其后才加入
> `export_weights.py` 的），因此其 meta 没有这两个字段；不影响 C++ 读取（只读 `kind`/`encoder`/`predictor`）。
> 如需补齐可重跑（值不变，见 §6.4）。

---

## 3. 生成命令（可复现）

```bash
PY=/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/bin/python
cd /home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2_cpp

# 随机初始化（--random-init 为默认值；--seed 默认 0；--num-frames 默认 64；img_size 默认 256）
$PY tools/export_weights.py --model vitl     --out data/weights/vitl
$PY tools/export_weights.py --model vitg     --out data/weights/vitg
$PY tools/export_weights.py --model vitg384  --out data/weights/vitg384      # img_size 自动取 384
$PY tools/export_weights.py --model ac       --out data/weights/ac_vitg       # 文件名 ac_vitg

# 真实官方 ckpt（vitl.pt 来自 HF 官方镜像，见 §6）
$PY tools/export_weights.py --model vitl --ckpt data/weights/_ckpt/vitl.pt \
    --out data/weights/vitl_real \
    --ckpt-sha256 5346856ec9df69487fe72a25bf2632aaa8112df33fb67708e3f7374edc1f7012 \
    --ckpt-repo facebook/vjepa2-vitl-fpc64-256
```

可复现性证据（均为重启前实测）：

| 证据 | 结果 |
|---|---|
| 同 seed 重复导出 vitl（不同输出目录） | sha256 均为 `056664df…`，逐字节相同 |
| 用"官方 ckpt 格式"的合成 ckpt（`module.backbone.` 前缀 + 假 `pos_embed`）导出 | 与随机初始化 `vitl.bin` 逐字节相同（`056664df…`），证明键清洗/跳过 `pos_embed`/写出逻辑正确 |
| 用 AC 合成 ckpt 导出 | 与 `ac_vitg.bin` 逐字节相同（`6eb27bc6…`），AC 的 `encoder.`/`predictor.` 路径验证通过 |
| HF `model.safetensors` → 官方键名转换后再导出 | 与 `vitl_real` 的 **predictor 160/160 键逐值相同**；encoder 292/292 与 `target_encoder(EMA)` 不同而与 `encoder(online)` 逐值相同（见 §6.3） |

---

## 4. 校验结果

### 4.1 重启后的轻量复核（2026-12-03 14:49，只读 manifest + 每 tensor 采样 48 B）

```bash
$PY tools/verify_weights.py vitl vitg ac_vitg vitg384 vitl_real
```

```
[verify] data/weights/vitl.json
    bin=vitl.bin kind=pretrain source=random-init keys=452 params=325,971,328 bytes=1,303,885,312 value_scan=10,848 floats (sampled)
    PASS
[verify] data/weights/vitg.json
    bin=vitg.bin kind=pretrain source=random-init keys=644 params=1,034,555,264 bytes=4,138,221,056 value_scan=15,456 floats (sampled)
    PASS
[verify] data/weights/ac_vitg.json
    bin=ac_vitg.bin kind=ac source=random-init keys=784 params=1,317,394,944 bytes=5,269,579,776 value_scan=18,816 floats (sampled)
    PASS
[verify] data/weights/vitg384.json
    bin=vitg384.bin kind=pretrain source=random-init keys=644 params=1,034,555,264 bytes=4,138,221,056 value_scan=15,456 floats (sampled)
    PASS
[verify] data/weights/vitl_real.json
    bin=vitl_real.bin kind=pretrain source=ckpt:… keys=452 params=325,971,328 bytes=1,303,885,312 value_scan=10,848 floats (sampled)
    PASS

[summary] 5 manifest(s) in 0.2s
  vitl       PASS  kind=pretrain keys=452   params=325,971,328      bytes=1,303,885,312
  vitg       PASS  kind=pretrain keys=644   params=1,034,555,264    bytes=4,138,221,056
  ac_vitg    PASS  kind=ac       keys=784   params=1,317,394,944    bytes=5,269,579,776
  vitg384    PASS  kind=pretrain keys=644   params=1,034,555,264    bytes=4,138,221,056
  vitl_real  PASS  kind=pretrain keys=452   params=325,971,328      bytes=1,303,885,312
[summary] ALL GREEN
```

### 4.2 重启前的完整校验（含深扫 + 构建参考模型 + 逐值对比，日志留存 `data/weights/_verify_all.log`）

```bash
$PY tools/verify_weights.py vitl vitg ac_vitg vitg384 --deep --build-model --check-values
# => 以上 4 份 ALL GREEN，58.8 s；每份均 value_check=<全部键>/<全部键> tensors bit-exact
```

`--deep` = 逐元素扫描 NaN/Inf（vitl/vitg/ac/vitg384 全量 325,971,328 / 1,034,555,264 /
1,317,394,944 / 1,034,555,264 个 float）；`--check-values` = 重新构建同 seed 参考模型并与
盘上权重逐 tensor 逐值比较，全部 bit-exact。

### 4.3 `vjepa2_ref.assign_manifest` 载回参考模型（验收要求）

| 权重 | 结果 |
|---|---|
| `vitl.bin`（pretrain，452 键） | `loaded=452/452, skipped=0, extra_in_manifest=0`（导出时自检，`mode=assign_manifest`） |
| `ac_vitg.bin`（ac，784 键） | `loaded=784/784, skipped=0, extra_in_manifest=0`（reference 模型 state_dict 条目数 784，相等） |
| `vitg` / `vitg384`（644 键，>2.5 GB） | 导出时改用**逐 tensor 流式 bit-exact 比较**（`mode=stream-bit-exact`，644/644 通过），避免再复制一份 4 GB 进内存 |

### 4.4 校验器覆盖的检查项

`tools/verify_weights.py` 对每份 manifest 检查：

1. `format == "vjepa2-cpp-weights-v1"`、`total_bytes == bin 实际大小`；
2. 每个 tensor：`shape` 正维、`dtype == float32`、`numel*4` 与 offset 一致；
3. **offset 从 0 开始严格连续、无洞、无重叠，最后一个 tensor 正好结束于 EOF**；
4. 键名前缀符合 `kind`（pretrain → `target_encoder.`/`predictor.`；ac → `encoder.`/`predictor.`），且无 `pos_embed`；
5. 与**闭式 schema**（由 `meta.encoder`/`meta.predictor` 推导的完整键集合与 shape，独立于 PyTorch 模块）逐键比对；
6. 参数总量与 `total_bytes` 一致；
7. 数值有限性：默认每 tensor 采样首/中/尾，`--deep` 全量扫 NaN/Inf；
8. 可选 `--build-model`：构建官方 PyTorch 模块比对真实 `state_dict` 的键集合与 shape；
9. 可选 `--check-values`：与同 seed 参考模型逐值 bit-exact 对比。

---

## 5. 导出实现要点（内存安全）

- **逐 tensor 流式写盘**：`tools/vjepa2_ref._write_bin_and_manifest` 每写一个 tensor 才做一次
  `t.numpy().tobytes()`，单 tensor 最大 34.6 MB（vitg `mlp.fc1` 6144×1408×4），**不会**出现
  "整份模型 `.numpy()` 复制"（那对 ViT-g 会再占 ~4 GB）。
- **随机初始化路径**：`flatten_state_dict` 对已是 fp32/CPU/contiguous 的参数只做引用（不复制）；
  进程峰值 ≈ 模型本身（vitg 4.0 GB / AC 5.4 GB / vitl 1.2 GB）。
- **官方 ckpt 路径**：`torch.load(mmap=True)` 把 5–17 GB 的 ckpt 按页 mmap，写盘时逐 tensor
  触发 page-in，避免一次性读入 16 GB RAM；本机 22 GB RAM 下这是唯一安全的做法。
- **导出后自检**：≤2.5 GB 走完整 `assign_manifest` 载回；更大的改用逐 tensor 流式 bit-exact 比较。
- **串行执行**：4 份随机权重导出在 14:15–14:20 依次完成（未并行），真实 vitl 导出 14:30；
  峰值单进程 ~5.5 GB。重启教训见 `results/freeze_postmortem.md`；此后所有 ≥1 GB 命令必须走
  `tools/heavy_run.sh`（flock 串行 + MemAvailable 看门狗）。

---

## 6. 真实官方权重可用性

### 6.1 网络实测（2026-12-03 14:13–14:16，`curl -sI`，重启前）

| 目标 | 结果 | 说明 |
|---|---|---|
| `https://dl.fbaipublicfiles.com/vjepa2/vitl.pt` | **000**（连接失败） | 官方直链不可达（任务文档已知） |
| `https://download.pytorch.org/...` | 200 | 可访问，但该站**只托管 PyTorch/LibTorch，没有 V-JEPA 2 权重** |
| `https://huggingface.co` | **000** | HF 主站不可达 |
| `https://github.com` | **000** | GitHub 不可达 |
| `https://pypi.org` | 200 | 可访问（据此取到 transformers wheel 作 HF 键映射依据） |
| **`https://hf-mirror.com`** | **200** | **HF 镜像可达**——真实权重即由此取得（见 6.2） |
| `https://www.modelscope.cn` | 200 | 可达（未使用） |

> 备注：Lead 恢复指令中"hf-mirror 也不可达"与实测不符：**14:13–14:38 期间 hf-mirror.com 可达**，
> 真实 vitl ckpt 就是从它下载成功的（5.13 GB，sha256 与 HF LFS oid 完全一致）。14:44 强制重启后
> 按恢复期"禁止下载"的要求**未重新测试**，当前连通性未知；如需确认，一条 `curl -sI` 即可。
> 同理，`README.md` §3 中"官方权重（本机不可达）"的表述对 HF 镜像并不成立（README 属 Lead
> 文件，本报告不修改，建议 Lead 按实测更新）。

### 6.2 官方 HF 镜像仓库（`facebook/*`，均带原始 checkpoint）

| repo | `original/model.pth` 字节数 | `model.safetensors` 字节数 | 状态 |
|---|---|---|---|
| `facebook/vjepa2-vitl-fpc64-256` | 5,127,726,842 | 1,303,947,864 | ✅ **已下载原 ckpt**：`_ckpt/vitl.pt`，sha256 `5346856e…1f7012`（== HF LFS oid）；safetensors 也已下载 `_ckpt/vitl_hf.safetensors`（sha256 `25466aef…b786b`） |
| `facebook/vjepa2-vith-fpc64-256` | 10,374,445,514 | — | ❌ 未下载（体积/时间） |
| `facebook/vjepa2-vitg-fpc64-256` | 16,464,208,210 | 4,138.3 MB | ❌ 未下载（14:43 下到 573 MB 时被重启中断，部分文件已删除） |
| `facebook/vjepa2-vitg-fpc64-384` | 16,464,301,382 | 预计 ≈4,138 MB（未下载） | ❌ 未下载 |
| AC（`vjepa2-ac-vitg`） | — | — | ❌ **Meta 未在 HF 发布 AC 权重**（HF 只有 pretrain encoder+predictor 的 transformers 版）；AC 官方权重只在 `dl.fbaipublicfiles.com`（不可达）→ **本机无法获得 AC 真实权重** |

实测带宽：单连接 ~5.3 MB/s；8 连接并行聚合仅 ~3.7 MB/s（镜像侧限速，并行无收益）。
按此估算 ViT-g 16.46 GB 需 ~55 min，ViT-H 10.37 GB 需 ~35 min，重启前未完成。

### 6.3 已完成的"真实权重"：`vitl_real`（官方 ViT-L 推理权重）

`_ckpt/vitl.pt` 结构（`torch.load(mmap=True)` 读取）：

| 顶层键 | 内容 | 说明 |
|---|---|---|
| `target_encoder` | 292 tensors / ~1.22 GB | **EMA target encoder**——官方 hub（`src/hub/backbones.py` 默认 `checkpoint_key="target_encoder"`）推理用这份 |
| `encoder` | 292 tensors / ~1.22 GB | online encoder（训练侧） |
| `predictor` | 160 tensors / ~0.09 GB | 预训练 predictor |
| `opt` / `scaler` | 优化器状态 / AMP scaler | 不导出 |
| `epoch=40, loss=0.5446, lr=5.25e-4, batch_size=12, world_size=256` | 训练元数据 | 说明这是完整训练 ckpt（5.13 GB 中包含 ~2.6 GB 优化器状态） |

所有键均带 `module.backbone.` 前缀（→ 清洗规则生效）。导出结果：

- `data/weights/vitl_real.bin|json`：452 tensors（`target_encoder`+`predictor`），schema 校验通过，
  ckpt→manifest 逐值 round-trip PASS，sha256(bin) = `c6f6b743…23e96b`；
- 数值合理性：真实 `target_encoder.norm.weight` 均值 ≈ 3.01、std ≈ 1.03（训练后），
  而随机初始化该权重恒为 1.0 —— 确认是训练权重而非初始化。

**HF `model.safetensors` → 官方键名转换（已实现并验证）**：`export_weights.py --ckpt x.safetensors`
自动识别 transformers 键名并做逆转换（`encoder.layer.N.attention.{query,key,value}` 按 q,k,v 顺序
拼接为 `attn.qkv`，`mask_tokens` 由 `(10,1,1,384)` 拆成 10 个 `(1,1,384)`，`layer`→`blocks`、
`layernorm`→`norm`、`predictor.embeddings.predictor_embeddings`→`predictor_embed` 等）。587→452
键的集合/shape 完全一致，与官方 ckpt 逐值对比结论：

| 对比 | 结果 |
|---|---|
| HF encoder vs ckpt `encoder`(online) | **292/292 逐值相同** |
| HF encoder vs ckpt `target_encoder`(EMA) | 292/292 不同，max\|Δ\| ≈ 0.036（block0 qkv 0.0153） |
| HF predictor vs ckpt `predictor` | 160/160 逐值相同 |

> ⚠️ 结论：**HF transformers 版权重对应 online encoder，而官方推理路径用 EMA `target_encoder`。**
> 因此 HF safetensors 路线虽然体积小 4 倍，导出的不是官方推理权重（差异很小但非零）。
> 真正与官方 hub 等价的 ViT-g 权重必须用 `original/model.pth` 的 `target_encoder`。
> `vitl_real` 用的正是 `target_encoder`，是官方推理权重。

### 6.5 真实权重闭环：C++ vs 官方前向（2026-12-03 收尾新增）

`vitl_real.bin` 不只是“能加载”：Lead 用 [`tools/export_golden_real.py`](../tools/export_golden_real.py)
把该 manifest **严格流式载入官方 PyTorch 模块**（`assign_manifest`，452/452），用官方前向生成
两组金标准，再让 C++ 加载同一份 manifest 对拍：

| run | 内容 | 张量数 | C++ parity | 原始数据 |
|---|---|---|---|---|
| `enc_vitl_real` | ViT-L 官方 `target_encoder`(EMA)，clip `[1,3,16,256,256]`（seed 2001） | 27（out + patch_embed + 24 blocks + norm） | **max\|Δ\|=0，cos=1.0** | `results/enc_vitl_real_parity.json` |
| `pred_vitl_real` | 官方 predictor + target_encoder，clip `[2,3,16,256,256]`（seed 2002，50/50 mask） | 16（out + embed + 12 blocks + norm + proj） | **max\|Δ\|=0，cos=1.0** | `results/pred_vitl_real_parity.json` |

复现（全部经 `tools/heavy_run.sh`）：

```bash
tools/heavy_run.sh -- $PY tools/export_golden_real.py
tools/heavy_run.sh -- ./build/vjepa2_encode --weights data/weights/vitl_real.bin \
  --inputs-from data/golden/enc_vitl_real --compare data/golden/enc_vitl_real
tools/heavy_run.sh -- ./build/vjepa2_predict --weights data/weights/vitl_real.bin \
  --inputs-from data/golden/pred_vitl_real --compare data/golden/pred_vitl_real
```

⚠️ 边界：只有 ViT-L 有真实权重闭环；ViT-g / ViT-H / AC 的真实权重本机未取得，
它们的 parity 仍是 random-init（见 `results/parity_report.md` §0/§8.4）。

### 6.4 拿到权重后的完整导出命令（后续在一台能联网/GPU 的机器上执行）

```bash
PY=/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/bin/python
cd /home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2_cpp

# ── A. 官方直链（最权威；需要能访问 dl.fbaipublicfiles.com）──────────────
wget https://dl.fbaipublicfiles.com/vjepa2/vitl.pt
wget https://dl.fbaipublicfiles.com/vjepa2/vitg.pt
wget https://dl.fbaipublicfiles.com/vjepa2/vitg-384.pt
wget https://dl.fbaipublicfiles.com/vjepa2/vjepa2-ac-vitg.pt
$PY tools/export_weights.py --model vitl    --ckpt /path/vitl.pt        --out data/weights/vitl_real
$PY tools/export_weights.py --model vitg    --ckpt /path/vitg.pt        --out data/weights/vitg_real
$PY tools/export_weights.py --model vitg384 --ckpt /path/vitg-384.pt    --out data/weights/vitg384_real
$PY tools/export_weights.py --model ac      --ckpt /path/vjepa2-ac-vitg.pt --out data/weights/ac_vitg_real

# ── B. HF 镜像（本机实测可达；注意 B 的 encoder 是 online，不是 EMA target）──
# B1: original/model.pth（= 原始 ckpt，含 target_encoder；体积 5.1/10.4/16.5 GB）
curl -L --retry 5 -C - -o data/weights/_ckpt/vitg.pt \
  https://hf-mirror.com/facebook/vjepa2-vitg-fpc64-256/resolve/main/original/model.pth
sha256sum data/weights/_ckpt/vitg.pt    # 应等于 HF LFS oid: 67129f011434e605d894e69f2c8e13d9db118deabe59d54bf6e0fa62c2c5cb8e
$PY tools/export_weights.py --model vitg --ckpt data/weights/_ckpt/vitg.pt \
    --out data/weights/vitg_real --ckpt-sha256 <上一步 sha256> \
    --ckpt-repo facebook/vjepa2-vitg-fpc64-256

# B2: model.safetensors（小 4 倍；HF 键名，需转换；⚠️ encoder 为 online 版）
curl -L --retry 5 -C - -o data/weights/_ckpt/vitg_hf.safetensors \
  https://hf-mirror.com/facebook/vjepa2-vitg-fpc64-256/resolve/main/model.safetensors
$PY tools/export_weights.py --model vitg --ckpt data/weights/_ckpt/vitg_hf.safetensors \
    --out data/weights/vitg_hf_real --ckpt-repo facebook/vjepa2-vitg-fpc64-256

# ── C. 导出后用校验器确认（--build-model 只用 key/shape，不会把整份权重再读进内存）──
$PY tools/verify_weights.py --dir data/weights vitg_real --deep --build-model
```

`export_weights.py --ckpt` 行为：自动识别 `.pt` / `.safetensors`（HF 键名自动转换）、清洗
`module.`/`backbone.`、跳过 `pos_embed`、写出前先用**闭式 schema** 校验键集合与 shape（不一致直接
拒绝写盘，`exit 3`）、逐 tensor 写盘、写出后做 ckpt→manifest 逐值 round-trip、记录 `meta.source`/
`ckpt_sha256`/`ckpt_format`/`ckpt_repo`。大模型请务必经 `tools/heavy_run.sh` 运行。

---

## 7. model → 权重文件 → C++ 使用方式对照

| model | 权重文件 | `kind` | C++ 用法 |
|---|---|---|---|
| ViT-L 编码器 + 预训练 predictor | `data/weights/vitl.bin` (+json) | pretrain | `vjepa2_encode --weights data/weights/vitl.bin`（默认 `--prefix target_encoder`）；`vjepa2_predict --weights data/weights/vitl.bin`（读 `predictor.*`） |
| ViT-g 编码器 + 预训练 predictor | `data/weights/vitg.bin` | pretrain | `vjepa2_encode --weights data/weights/vitg.bin` |
| ViT-g 384 输入 | `data/weights/vitg384.bin` | pretrain | `vjepa2_encode --weights data/weights/vitg384.bin`（manifest `img_size=384`） |
| V-JEPA 2-AC（冻结 ViT-g + AC predictor） | `data/weights/ac_vitg.bin` | ac | `vjepa2_ac --ckpt data/weights/ac_vitg.bin`（读 `encoder.*` + `predictor.*`） |
| 真实官方 ViT-L | `data/weights/vitl_real.bin` | pretrain | 同上；`target_encoder` 为官方 hub 使用的 EMA 推理权重 |

> `export_weights.py` 还支持 `--model vith`（ViT-H 1280/32/16，mlp 4）；本机未生成该文件，但命令
> 与其他 variant 相同（`$PY tools/export_weights.py --model vith`），体积约 2.6 GB（630M 参数）。

金标准引用（见 `results/golden_manifest.md`）：`enc_vitl_256`/`enc_vitl_128in`/`enc_vitl_masked`/
`enc_vitl_small_layers`/`enc_vitl_bf16`/`pred_vitl` 用 `vitl.bin`（加载 452 键）；
`enc_vitg_256`/`enc_vitg_64f_256` 用 `vitg.bin`（加载 484 键，即 `target_encoder.*` 部分）；
`enc_vitg_384_16f` 用 `vitg384.bin`；`ac_vitg`/`ac_layers` 用 `ac_vitg.bin`（加载 784 键）；
`enc_vitl_real`/`pred_vitl_real` 用 `vitl_real.bin`（官方真实权重，加载 452 键，见 §6.5）。

---

## 8. 附注

1. `data/weights/smoke.bin/json`、`smoke_ac.bin/json`、`smoke_pred.bin/json` 是 **teammate 的
   加载/冒烟自测产物，不属于本任务交付**，可随时删除；本报告所有结论不依赖它们。
2. `data/weights/_ckpt/`（约 6.4 GB，非交付）：`vitl.pt`（真实官方 ckpt，已记录 sha256）、
   `vitl_hf.safetensors`（HF 格式真实 vitl，用于验证键转换）、`_hf_modeling_vjepa2.py` /
   `_hf_config_vjepa2.py`（HF 转换映射的参考源码副本）、`transformers.whl.tmp`。
   14:43 中断的 `vitg_hf.safetensors` 部分文件（573,841,408 B，不完整、不可用）已删除。
3. `data/weights/_test/vitl_hf_check.bin|json`（1.3 GB，非交付）：HF safetensors → 官方键名的
   转换验证产物（online encoder 版真实 ViT-L），保留作 §6.3 的证据；不需要可删除。
4. `data/weights/_verify_all.log`：重启前 `--deep --build-model --check-values` 的完整校验输出。
5. 14:39 整机卡死/14:44 强制重启对权重交付的影响：**无**——重启前后所有 `.bin` 大小一致、
   manifest 校验全绿（§4.1），未出现写坏或截断；只有真实 ViT-g 下载被中断（未交付）。
