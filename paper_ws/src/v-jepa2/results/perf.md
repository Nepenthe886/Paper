# 性能与内存基准（CPU-only 参考机）

> 数据由 `tools/bench.py matrix`（`/usr/bin/time -v` 采集 wall time 与 **峰值 RSS**）生成，
> 原始数据：`results/bench_raw.json` / `results/bench_matrix.json` / `results/bench_run.log`。
> 复现：
>
> ```bash
> cd vjepa2_cpp
> tools/heavy_run.sh -- /home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/bin/python \
>     tools/bench.py matrix --file results/bench_matrix.json \
>     --json results/bench_raw.json --md results/bench_summary.md
> ```
>
> **必须经 `tools/heavy_run.sh` 运行**：本机 22 GiB RAM + 2 GiB swap，bench 与其它大模型进程
> 并行会打爆内存导致整机卡死（见 [`freeze_postmortem.md`](freeze_postmortem.md)）。

## 1. 环境

| 项 | 值 |
|---|---|
| CPU | AMD Ryzen 7 7800X3D，8C/16T（`nproc=16`） |
| RAM | 22 GiB（`MemTotal ≈ 23180 MB`）+ 2 GiB swap |
| GPU | **无**（无 NVIDIA 驱动，`nvidia-smi` 失败；全部为 CPU fp32/bf16 前向） |
| LibTorch | 2.8.0+cpu（pip wheel），Release，`-O3` |
| 线程 | 默认 OpenMP/ATen 线程（CPU% 列 >100% 即多线程并行） |
| 计时 | `/usr/bin/time -v`："Elapsed (wall clock)"、"Maximum resident set size" |
| 并发 | **串行**（bench.py 顺序执行；外层 `tools/heavy_run.sh` 加锁） |

## 2. 结果（generated 2026-12-03 14:50:56）

| label | status | wall (s) | peak RSS (MB) | CPU % | tokens/s | exit |
|---|---|---|---|---|---|---|
| ops_test_9cases（9 算子单测） | PASS | 0.25 | 114 | 112 | – | 0 |
| enc_vitl_b1_t16_256 | PASS | 4.15 | 1582 | 661 | 494 | 0 |
| enc_vitl_b2_t16_256 | PASS | 7.11 | 1779 | 687 | 576 | 0 |
| enc_vitl_b1_t64_256 | PASS | 21.36 | 2010 | 705 | 384 | 0 |
| enc_vitl_b1_t16_384 | PASS | 9.31 | 1834 | 699 | 495 | 0 |
| enc_vitl_b1_t16_256_bf16 | PASS | **2.42** | **1097** | 696 | 846 | 0 |
| enc_vitg_b1_t16_256 | PASS | 13.45 | 4468 | 551 | 152 | 0 |
| enc_vitg_b1_t16_384 | PASS | 29.41 | 4864 | 621 | 157 | 0 |
| enc_vitg_b1_t64_256 | PASS | 59.26 | 4898 | 669 | 138 | 0 |
| enc_vitg_b1_t64_384 | SKIP | – | – | – | – | – |
| pred_vitl（ViT-L 12 层 predictor, 2048 token） | PASS | 1.01 | 385 | 663 | 2028 | 0 |
| ac_vitg_8f_teacher_forcing | PASS | 16.15 | 5694 | 553 | 112 | 0 |
| ac_layers_t2（含逐层 dump） | PASS | 6.29 | 5857 | 465 | 41 | 0 |
| ac_b4_t8_256（B=4 8 帧） | PASS | 48.90 | 6247 | 649 | 148 | 0 |
| video_encode_vitl_16f_256（OpenCV 解码 + 预处理） | PASS | 3.79 | 1592 | 692 | 540 | 0 |

（"tokens/s" 是 bench matrix 里 `meta.tokens` 对 wall time 的折算，仅作相对比较。）

## 3. 观察

1. **bf16 在 CPU 上也有明显收益**：ViT-L 16f/256² 从 4.15 s → 2.42 s（约 1.7×），
   ViT-g 也基本线性和权重带宽受限；bf16 与官方 bf16 前向仍 bit-exact（见 parity_report）。
2. **内存由权重规模主导**：ViT-L 约 1.6 GB；ViT-g 约 4.5–4.9 GB；AC（1B encoder + 300M
   predictor）峰值约 5.7–6.2 GB（B=4 时 6.2 GB）。`WeightLoader` 逐 tensor 流式读取，
   峰值不会出现 "权重文件 + 整份 state_dict" 的双份拷贝。
3. **64f/384² 是明确的 CPU 禁区**：ViT-g 64 帧 384² → N=18432 token，fp32 朴素注意力
   ≈ 22 heads × 18432² × 4 B ≈ **30 GB**（> 22 GB RAM），且 CPU 预计 >10 min；本报告按任务
   文档允许的 SKIP 处理。16f/384² 与 64f/256² 已在 CPU 上实测通过（且有 bit-exact golden）。
4. **真实 GPU（sm_120 / cu128）未实测**：本机没有驱动/GPU；换官方 cu128 LibTorch 重新 cmake
   即走同一份代码，预期显存需求：ViT-g 推理 ≥8 GB（含激活），AC 8 帧 ≥12 GB，建议 ≥16 GB 显存；
   该数字为估算，非实测，勿当结论引用。

## 4. 复现单个 case

```bash
cd vjepa2_cpp
# 例：ViT-g 16f/256²
tools/heavy_run.sh -- /usr/bin/time -v ./build/vjepa2_encode \
  --weights data/weights/vitg.bin \
  --input data/samples/clip_16x256.bin --input-shape 1,3,16,256,256
# 例：AC 8 帧 teacher-forcing
tools/heavy_run.sh -- /usr/bin/time -v ./build/vjepa2_ac \
  --ckpt data/weights/ac_vitg.bin \
  --inputs-from data/golden/ac_vitg --teacher-forcing-loss 1
```
