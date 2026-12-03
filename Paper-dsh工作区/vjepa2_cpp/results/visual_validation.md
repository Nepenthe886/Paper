# 真实图片 / 视频验证（ViT-L 官方真实权重）

> 数值 parity 见 [`parity_report.md`](parity_report.md)；本页是**定性/语义**验证：
> 用真实照片与真实视频跑 C++ 前向，先与官方 PyTorch 逐元素比对（应 bit-exact），
> 再用真实权重检查表征是否“有语义”（相似场景相似度高、相邻视频帧相似度高）。
>
> **范围限制**：本机只有 ViT-L 的官方真实权重（`data/weights/vitl_real.bin`）；
> ViT-g / AC 的权重是随机初始化，语义检查对它们无意义，故本页只覆盖
> **ViT-L 编码器 + 预训练 predictor**。
>
> 数据来源：4 张 Ubuntu 壁纸（真实照片；其中 `jj_light`/`jj_dark` 是同一场景两种配色）
> + 官方 `franka_example_traj.npz` 的 2 帧真实机器人观测 + 官方 demo 同款
> Kinetics-mini “bowling” 真实视频（15 fps，480×270，150 帧，采样 16 帧）。
> 预处理完全按官方 `notebooks/vjepa2_demo.py` 的 eval transform：短边缩放到
> 292、中心裁剪 256、ImageNet 均值/方差归一化。

复现（**必须经内存 guard 串行**；本机 22 GiB RAM + 2 GiB swap）：

```bash
tools/heavy_run.sh -- .setup/venv/bin/python tools/visual_validation.py
```

## 1. 真实图片：C++ vs 官方 PyTorch

| 项 | 值 |
|---|---|
| 输入 | 6 张图，各复制为 2 帧 → `[6,3,2,256,256]` |
| 输出 patch 特征 | `[6, 256, 1024]` |
| C++ vs PyTorch | **max\|Δ\| = 0.000e+00**，整体 cos = 1.000000000000 → **bit-exact** |

语义相似度（ViT-L 特征按 token 均值池化 + L2 归一化后的余弦）：

| 图对 | 余弦 |
|---|---|
| jj_light_vs_jj_dark (same scene, different palette) | 0.9612 |
| franka_frame0_vs_frame1 (consecutive robot frames) | 0.9688 |
| jj_light_vs_Blue_flower (different scenes) | 0.6157 |
| franka_vs_Mirror (robot vs landscape) | 0.5157 |

完整 6×6 相似度矩阵见 `results/visual_validation/images_similarity.png`（左：输入图；右：热力图）。

![images](visual_validation/images_similarity.png)

预期结构：同一场景的 `jj_light` vs `jj_dark` 明显高于无关图对；`franka_frame_0` vs
`franka_frame_1`（相邻真实机器人帧）接近 1；机器人场景 vs 风景/花卉明显更低。

## 2. 真实视频：C++ vs 官方 PyTorch + 时序一致性

| 项 | 值 |
|---|---|
| 视频 | `data/samples/media/bowling_kinetics_mini.mp4`（150 帧 @ 15 fps，480×270） |
| 采样帧号 | [0, 10, 20, 30, 40, 50, 60, 70, 79, 89, 99, 109, 119, 129, 139, 149] |
| 输入 | `[1,3,16,256,256]` → 8 个 tubelet step |
| 输出特征 | `[1, 2048, 1024]` |
| C++ vs PyTorch | **max\|Δ\| = 0.000e+00**，整体 cos = 1.000000000000 → **bit-exact** |

时序一致性（每个 tubelet step 的 256 个 token 均值池化后的余弦）：

| step | cos(step, step 0) | cos(step, step-1) |
|---|---|---|
| 0 | 1.0000 | — |
| 1 | 0.9509 | 0.9509 |
| 2 | 0.9317 | 0.9532 |
| 3 | 0.8098 | 0.8054 |
| 4 | 0.7966 | 0.9414 |
| 5 | 0.8977 | 0.8740 |
| 6 | 0.8649 | 0.9369 |
| 7 | 0.7786 | 0.8875 |

平均：`cos(t,0) = 0.8788`，相邻 step `= 0.9070`。
真实视频里相邻 step 的表征应当明显比远端 step 更相似（曲线见
`results/visual_validation/video_temporal.png`，帧缩略图见 `video_frames.png`）。

![video temporal](visual_validation/video_temporal.png)

![video frames](visual_validation/video_frames.png)

## 3. 预训练 predictor（真实权重、真实视频）

用同一段真实视频，取前一半 token（t=0..3 的 4 个 tubelet step）作 context，
预测后一半 token（t=4..7），比较预测表征与真实表征（LayerNorm 后逐 token 余弦）：

| 项 | 值 |
|---|---|
| x_ctx | `[1, 1024, 1024]` |
| pred | `[1, 1024, 1024]` |
| C++ vs PyTorch | **max\|Δ\| = 0.000e+00** |
| mean cos(pred, target) | **0.4488**（min 0.0736 / max 0.7467） |

这说明：真实官方权重下，预测器对未来帧 latent 的预测与真实 latent 显著正相关
（随机权重时该值应接近 0），同时 C++ 与官方 PyTorch 逐元素一致。

## 4. 结论与边界

- ✅ 真实图片、真实视频的 C++ 前向与官方 PyTorch **逐元素 bit-exact**；预处理与官方
  eval pipeline 一致；表征呈现合理的语义/时序结构。
- ✅ 预训练 predictor 在真实视频上给出与真实未来 latent 显著正相关的预测（真实权重）。
- ⚠️ ViT-g / AC 没有官方真实权重，**不能**用本页做语义判断；AC 的 teacher-forcing 数值
  对齐见 `ac_teacher_forcing.md`。
- ⚠️ 图片版权/来源：Ubuntu 系统自带壁纸仅作本机验证用途；视频来自官方 demo 使用的
  `nateraw/kinetics-mini` 数据集样本，经 `hf-mirror.com` 下载。

原始数字：`results/visual_validation/raw.json`。
