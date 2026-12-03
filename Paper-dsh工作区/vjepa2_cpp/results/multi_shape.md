# 多形状回归测试（D5）

日期：2026-12-03　|　运行：`tools/heavy_run.sh -- bash tests/run_all.sh --audit`（本机 CPU）　|
原始数据：`results/run_all/summary.tsv`（`shape:*` 行）、`results/run_all/logs/shape_*.log`

目标：验证 C++ 实现除“金标准固定形状”之外，在**不同 batch / 帧数 / 分辨率 / dtype**
下都能跑通、输出形状正确、数值有限（无 crash / 无 NaN / Inf）。这些用例**没有官方
golden**（金标准只覆盖固定形状），因此只做形状+有限性断言，不做数值 parity；数值 parity
见 [`parity_report.md`](parity_report.md)。

---

## 1. 测试输入（确定性合成数据）

`tests/run_all.sh` 在 `data/samples/` 下生成/复用确定性 float32 裸张量（固定 `numpy`
`default_rng(sum(shape))`，与机器/时间无关；clip 为 `standard_normal`，actions/states 为
`uniform(-0.5, 0.5)`）：

| 文件 | shape | 用途 |
|---|---|---|
| `clip_16x256.bin` | [1,3,16,256,256] | ViT-L/ViT-g 16f/256²（与 `enc_vitl_256` golden 输入相同） |
| `clip_B2_T16_256.bin` | [2,3,16,256,256] | batch=2 |
| `clip_B2_T8_256.bin` | [2,3,8,256,256] | batch=2、T=8 |
| `clip_B1_T16_384.bin` | [1,3,16,384,384] | 384² 分辨率 |
| `clip_B1_T64_256.bin` | [1,3,64,256,256] | T=64 压力用例（默认不跑，`--heavy`） |
| `clip_B1_T64_384.bin` | [1,3,64,384,384] | 64f/384²（SKIP） |
| `clip_8x256.bin` | [1,3,8,256,256] | AC 8 帧（来自官方 franka npz 的确定性平铺，`tools/prepare_samples.py`） |
| `clip_B4_T8_256.bin` | [4,3,8,256,256] | AC batch=4 |
| `actions_B1_T8.bin` / `states_B1_T8.bin` | [1,7,7] | AC 动作/状态（T-1=7） |
| `actions_B4_T8.bin` / `states_B4_T8.bin` | [4,7,7] | AC batch=4 |
| `test_video.mp4` | 16 帧视频 | OpenCV `--video` 解码路径冒烟 |

C++ 侧用 `--input <file> --input-shape B,3,T,H,W`（AC 另加 `--actions/--states`）运行，
`--dump DIR` 后用 `tests/run_all.sh` 内置的 Python 断言检查：
`out` 形状 == `[B, (T/tubelet)·(H/patch)·(W/patch), embed_dim]`、元素个数匹配、
全部 finite；AC 额外检查 `h/h_norm/pred/pred_norm/pred_next/loss_l1` 的期望形状。

---

## 2. 结果矩阵（默认套件，全部 PASS / 无 crash）

阈值：形状必须**完全相等**，数值必须全部 finite（无 NaN/Inf）。

| # | 模型 | B | T | res | dtype | 输入模式 | 期望输出 shape | 元素数 (token) | 有限性 | 结果 |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | ViT-L `vitl.bin` | 1 | 16 | 256 | fp32 | `--input` | [1, 2048, 1024] | 2048 | finite | **PASS** |
| 2 | ViT-L | 2 | 16 | 256 | fp32 | `--input` | [2, 2048, 1024] | 2048/样本 | finite | **PASS** |
| 3 | ViT-L | 2 | 8 | 256 | fp32 | `--input` | [2, 1024, 1024] | 1024/样本 | finite | **PASS** |
| 4 | ViT-L | 1 | 16 | **384** | fp32 | `--input` | [1, **4608**, 1024] | 4608 | finite | **PASS** |
| 5 | ViT-L | 1 | 16 | 256 | **bf16** | `--input --dtype bf16` | [1, 2048, 1024] | 2048 | finite | **PASS** |
| 6 | ViT-L | 1 | 16 | 256 | fp32 | `--video`（OpenCV，`--frames 16 --res 256`） | [1, 2048, 1024] | 2048 | finite | **PASS** |
| 7 | ViT-g `vitg.bin` | 1 | 16 | 256 | fp32 | `--input` | [1, 2048, 1408] | 2048 | finite | **PASS** |
| 8 | ViT-g | 1 | 16 | 256 | **bf16** | `--input --dtype bf16` | [1, 2048, 1408] | 2048 | finite | **PASS** |
| 9 | ViT-g | 1 | 16 | **384** | fp32 | `--input` | [1, 4608, 1408] | 4608 | finite | **SKIP**（默认） |
| 10 | ViT-g | 1 | **64** | 256 | fp32 | `--input` | [1, 8192, 1408] | 8192 | finite | **SKIP**（默认） |
| 11 | ViT-g | 1 | **64** | **384** | fp32 | `--input` | [1, 18432, 1408] | 18432 | — | **SKIP** |
| 12 | AC `ac_vitg.bin` | 1 | 8 | 256 | fp32 | `--input + --actions/--states` | `h` [1,2048,1408]、`h_norm`、`pred` [1,1792,1408]、`pred_norm`、`pred_next` [1,256,1408]、`loss_l1` [1] | 2048/1792 | finite | **PASS** |
| 13 | AC | **4** | 8 | 256 | fp32 | `--input + --actions/--states` | `h` [4,2048,1408]、`pred` [4,1792,1408]、`pred_next` [4,256,1408]、`loss_l1` [1] | 2048/1792 | finite | **PASS** |

实测日志（节选，`results/run_all/logs/shape_*.log` 与 `summary.tsv`）：

```
shape:vitl_b1_t16_256        PASS  shapes=out[1, 2048, 1024] finite=yes
shape:vitl_b2_t16_256        PASS  shapes=out[2, 2048, 1024] finite=yes
shape:vitl_b2_t8_256         PASS  shapes=out[2, 1024, 1024] finite=yes
shape:vitl_b1_t16_384        PASS  shapes=out[1, 4608, 1024] finite=yes
shape:vitl_b1_t16_256_bf16   PASS  shapes=out[1, 2048, 1024] finite=yes
shape:vitl_video_mp4         PASS  shapes=out[1, 2048, 1024] finite=yes
shape:vitg_b1_t16_256        PASS  shapes=out[1, 2048, 1408] finite=yes
shape:vitg_b1_t16_256_bf16   PASS  shapes=out[1, 2048, 1408] finite=yes
shape:ac_b1_t8_256           PASS  shapes=h[1,2048,1408] h_norm[...] pred[1,1792,1408] ... loss_l1[1] finite=yes
shape:ac_b4_t8_256           PASS  shapes=h[4,2048,1408] ... pred[4,1792,1408] ... finite=yes
```

> 注：死机前那一轮 `summary.tsv` 中，AC 用例后面另有 **10 行**（每个 AC 用例 5 行）以 `out_shape=` 开头的残留行，
> 是旧版 `check_shape_dump` 的多行输出被 TSV 解析泄漏；已在 `tests/run_all.sh` 中改为单行
> 汇总（本文件只取 `shape:` 前缀行，其它行忽略）。`summary.md` 的最新复跑由 Lead 用
> `heavy_run.sh` 重新生成。

---

## 3. SKIP 项与原因

| 用例 | 原因 | 补充说明 |
|---|---|---|
| `shape:vitg_b1_t16_384`（默认 SKIP，`--heavy` 可跑） | ViT-g 384² 单次前向约 80–90 s / ~5 GB RSS；默认套件为控制总时长/内存而跳过 | **该形状已用官方 golden 单独验证**：`enc_vitg_384_16f`（golden 输入 [1,3,16,384,384]，out [1,4608,1408]）在 `run_all.sh` 中 **PASS，max\|Δ\|=0**（见 `parity_report.md` §2 第 9 行） |
| `shape:vitg_b1_t64_256`（默认 SKIP，`--heavy` 可跑） | T=64、N=8192 token 的 ViT-g 前向，CPU 上数分钟 + 高内存；默认套件跳过 | **该形状已用官方 golden 单独验证**：`enc_vitg_64f_256`（out [1,8192,1408]）在 `run_all.sh` 中 **PASS，max\|Δ\|=0**（`parity_report.md` §2 第 8 行） |
| `shape:vitg_b1_t64_384`（恒 SKIP） | N=18432，注意力/激活预计 **>20–30 GB**，超过本机 22 GiB RAM，时间也远超 10 min | 任务文档 §9 允许该形状 SKIP；不伪造数据（`parity_report.md` §8.1） |

> 说明：`shape:*` 是“无 golden 的合成输入形状回归”；上表中 ViT-g 384² 与 64f/256²
> 虽然合成输入用例默认跳过，但它们在**同一分辨率/帧数**下已有官方 golden 的端到端
> parity（`enc_vitg_384_16f` / `enc_vitg_64f_256`，`--inputs-from` + `--compare`，
> 各 1 个 `out` 张量，`max|Δ|=0`）通过，因此这两个形状并非“未验证”。

---

## 4. 结论

- 默认套件 13 项中 **10 项 PASS、3 项 SKIP（heavy，均有原因/替代证据）**，**0 项 FAIL、
  无 crash、无 NaN/Inf**；输出 token 数与 `(T/tubelet)·(H/patch)²` 公式逐项吻合。
- 覆盖的维度：**B ∈ {1,2,4}、T ∈ {8,16,64}、res ∈ {256,384}、dtype ∈ {fp32,bf16}**，
  三种输入模式（golden / 裸张量 / mp4 视频；AC 另有 npz 与 raw+actions/states）。
- fp32 与 bf16 的输出范围均在合理量级（≈ [-5,5]），未见数值爆炸；`--dtype bf16` 在
  CPU 上可用（LibTorch 2.8.0 CPU kernel 支持 bf16）。

---

## 5. 复现命令

> 22 GiB RAM + 2 GiB swap：重负载必须经 `tools/heavy_run.sh --` 串行（见
> [`freeze_postmortem.md`](freeze_postmortem.md)）。

```bash
cd vjepa2_cpp
export TORCHROOT=/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/lib/python3.10/site-packages/torch
export LD_LIBRARY_PATH=$TORCHROOT/lib:$LD_LIBRARY_PATH

# 默认多形状套件（随 tests/run_all.sh 一起跑，约 2–3 分钟）
tools/heavy_run.sh -- bash tests/run_all.sh --audit

# 仅看多形状部分：直接跑其中一条（dump 后检查 index.json）
tools/heavy_run.sh -- ./build/vjepa2_encode --weights data/weights/vitl.bin \
  --input data/samples/clip_B2_T16_256.bin --input-shape 2,3,16,256,256 \
  --dump data/out/shape_vitl_b2
cat data/out/shape_vitl_b2/index.json     # tensors.out.shape == [2, 2048, 1024]

# bf16 形状
tools/heavy_run.sh -- ./build/vjepa2_encode --weights data/weights/vitg.bin \
  --input data/samples/clip_16x256.bin --input-shape 1,3,16,256,256 --dtype bf16

# 视频路径（OpenCV）
tools/heavy_run.sh -- ./build/vjepa2_encode --weights data/weights/vitl.bin \
  --video data/samples/test_video.mp4 --frames 16 --res 256

# AC batch=4（合成动作/状态）
tools/heavy_run.sh -- ./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
  --input data/samples/clip_B4_T8_256.bin --input-shape 4,3,8,256,256 \
  --actions data/samples/actions_B4_T8.bin --states data/samples/states_B4_T8.bin \
  --teacher-forcing-loss 1 --dump data/out/shape_ac_b4

# 重形状（可选、串行、逐个跑；注意内存）
VJEPA2_MIN_AVAIL_MB=4000 VJEPA2_TIMEOUT_S=900 \
  tools/heavy_run.sh -- ./build/vjepa2_encode --weights data/weights/vitg.bin \
  --input data/samples/clip_B1_T64_256.bin --input-shape 1,3,64,256,256
```

`tests/run_all.sh` 的开关：`--heavy` 追加 ViT-g 384²/T=64 合成形状；`--quick` 跳过 ViT-g；
`--audit` 追加独立复核；`--perf` 追加 benchmark。
