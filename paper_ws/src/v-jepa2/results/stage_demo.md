# 两阶段 **latent 空间**正确性验收（预训练 / 动作条件预测）

本报告只使用 **latent 空间**指标做验收：JEPA 的训练目标就是预测被掩码区域的表征，不是重建像素，所以正确性应在 latent 空间度量。像素图仅作补充参考，不作为验收判据。

## 0. 什么是 latent / latent 空间

- **latent**：编码器对每个图像块（16×16 patch）输出的一个高维向量。ViT-L 为 1024 维，V-JEPA 2-AC 的 ViT-g 为 1408 维；这些向量是对应图像块内容的压缩语义表示，每个维度没有直接的 RGB 含义。
- **latent 空间**：所有这种高维向量构成的空间。两个 latent 的相似度用余弦/欧氏距离度量；模型训练时让 predictor 输出的 latent 尽量接近 target-encoder 的 latent（L1 损失），损失、验收都在这个空间里计算，而不是在像素空间。

## 1. 预训练（masked latent prediction，ViT-L 官方真实权重）

- 掩码：每张图 8×8 patch 块（spatial 8x8 patch block per image, target=64/256 tokens, context=192）
- **C++ vs PyTorch**：masked-encoder max|Δ|=0.0e+00，
  predictor max|Δ|=0.0e+00
  → **bit_exact=True**
- 验收判据：C++/PyTorch bit-exact; latent-space prediction beats the naive 'other image' baseline (cos +0.05, L1 lower). NN-copy/context-mean baselines are reported honestly (context-mean is a strong trivial baseline).
- 结果：**PASS**

| 图片 | cos(pred,true) | cos(NN-copy ctx) | cos(ctx-mean) | cos(其他图) | L1(pred,true) | L1(NN-copy) | L1(ctx-mean) |
|---|---|---|---|---|---|---|---|
| Blue_flower_by_Elena_Stravoravdi | 0.5728 | 0.4011 | 0.5552 | 0.2911 | 0.5684 | 0.7685 | 0.5821 |
| Mirror_by_Uday_Nakade | 0.6568 | 0.4606 | 0.5096 | 0.3210 | 0.5402 | 0.7342 | 0.6032 |
| jj_light_by_Hiking93 | 0.5440 | 0.4654 | 0.5689 | 0.5211 | 0.5863 | 0.7313 | 0.5763 |
| jj_dark_by_Hiking93 | 0.5795 | 0.5215 | 0.5805 | 0.2292 | 0.5686 | 0.6941 | 0.5715 |
| franka_frame_0 | 0.5409 | 0.5002 | 0.5664 | 0.2936 | 0.5702 | 0.7044 | 0.5685 |

| **平均** | **0.5788** | 0.4697 | 0.5561 |
0.3312 | **0.5667** | 0.7265 | 0.5803 |

![latent panel](stage_demo/pretrain_latent_panel.png)

> 诚实说明：predictor 明显优于“其他图片”基线；但 **context-mean（上下文 latent 均值）是一个很强的
> 平凡基线**，两者在同一量级（cos 0.556 vs 0.579）。
> 这说明单帧空间块掩码下的预测提升有限；JEPA 原论文的预训练使用时空块掩码 + 视频多帧上下文，
> 更强证据需按原始预训练协议（多帧 tubelet 掩码）评估。这里如实呈现，不做过度结论。

## 2. V-JEPA 2-AC（action-conditioned latent prediction，官方真实权重）

- 权重：data/weights/ac_vitg_real.bin（real_weights=True）
- 固定动作：[0.05000000074505806, 0.0, 0.0, 0.0, 0.0, 0.0, -0.5]
- **C++ vs PyTorch**：h max|Δ|=0.0e+00，
  pred max|Δ|=1.0e-03（rel-L2=2.4e-06）
- 验收判据：C++ vs PyTorch pipeline parity (h exact, pred rel-L2 < 1e-4); semantic future correctness reported only for the single official franka transition (pred vs copy-current baselines)
- 管线结果：**PASS**

| 行 | cos(pred, current) | L1(pred, current) | cos(pred, 对比对象) |
|---|---|---|---|
| Blue_flower_by_Elena_Stravoravdi + fixed action | 0.8838 | 0.2953 | 0.8838 |
| Mirror_by_Uday_Nakade + fixed action | 0.8513 | 0.3450 | 0.8513 |
| jj_light_by_Hiking93 + fixed action | 0.9020 | 0.2678 | 0.9020 |
| jj_dark_by_Hiking93 + fixed action | 0.8838 | 0.3062 | 0.8838 |
| franka_frame_0 + fixed action | 0.8138 | 0.4902 | 0.8138 |
| franka real transition (frame0 -> frame1) | 0.7420 | 0.6021 | 0.7081 |


### 官方 franka 真实转移（唯一有 ground-truth 未来 latent 的一行）

| 量 | predictor | copy-current 基线 |
|---|---|---|
| cos vs 真实下一帧 latent | **0.7081** | 0.6113 |
| L1 vs 真实下一帧 latent（raw pred，仅参考） | 0.6502 | 0.5288 |
| **LN 空间 L1（= 官方 AC 训练损失口径）** | **0.4375** | 0.5288 |
| 相对 copy 基线的 LN-L1 改善 | +0.0913（正=更好） | – |
| 相对 copy 基线的余弦改善 | +0.0968 | – |

> 语义结论：predictor 的余弦与 LN 空间 L1 都优于 copy-current 基线 → 动作条件预测有可测收益。

![ac latent panel](stage_demo/ac_latent_panel.png)

> 注意：5 张任意图片没有真实“未来帧” ground truth，只能报告相对当前帧的漂移；
> 唯一有真实未来 latent 的是官方 franka 两帧转移，因此语义验收只对这一行给出结论。

## 复现

```bash
cd /home/nepenthe/zmf/Paper/paper_ws/src/v-jepa2
./run_demo.sh all                    # 生成 latent 验收页 + stage_demo.md
```

补充材料（**不是验收判据**）：`results/stage_demo/pretrain.png` / `ac.png`（真实 patch 检索的
图像化展示）、`results/decoder/README.md`（自训练像素解码器实验，重建 PSNR≈2.6 dB，不可用）、
`results/visual_acceptance.html`（本验收页）。
