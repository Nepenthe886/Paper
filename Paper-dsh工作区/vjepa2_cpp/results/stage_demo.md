# 两阶段验证启动器（预训练 / 动作条件预测）

由 `tools/run_stage_demo.py` 生成。数值全流程走 **C++ 可执行文件**，并用官方 PyTorch 参考实现逐元素对拍。

## 阶段 1：预训练（掩码 → 预测 → 对比真实图片 latent）

- 权重：`data/weights/vitl_real.bin (official ViT-L, EMA target_encoder + predictor)`（官方真实权重）
- 掩码：spatial 8x8 patch block per image, target=64/256 tokens, context=192
- **C++ vs PyTorch**：编码器(masked) `max|Δ|=0.0e+00`，
  predictor `max|Δ|=0.0e+00`
  → **bit_exact=True**
- 总体：预测 vs 同图真实 target 平均 cos = **0.5788**；
  预测 vs 他人图片 target（随机基线）= 0.3312

| 图片 | 预测 vs 真实 target | 预测 vs 他人 target（基线） |
|---|---|---|
| Blue_flower_by_Elena_Stravoravdi | 0.5728 | 0.2911 |
| Mirror_by_Uday_Nakade | 0.6568 | 0.3210 |
| jj_light_by_Hiking93 | 0.5440 | 0.5211 |
| jj_dark_by_Hiking93 | 0.5795 | 0.2292 |
| franka_frame_0 | 0.5409 | 0.2936 |

![pretrain](stage_demo/pretrain.png)

> 解读：三栏分别是**真实图片**、**掩码输入**（灰色为被预测的 8×8 patch 块）、
> **预测 latent 与真实 latent 的逐 patch 余弦**（越亮越准）。预测显著高于随机基线，
> 说明真实权重下 masked latent 预测是有效的。

## 阶段 2：V-JEPA 2-AC（动作 → 未来 latent）

- 权重：`data/weights/ac_vitg.bin`，`real_weights=False`
- 固定动作：`[0.05000000074505806, 0.0, 0.0, 0.0, 0.0, 0.0, -0.5]`（Δxyz + Δ欧拉角 + Δ夹爪）；对 5 张图片分别预测“动作后的未来 latent”
- **C++ vs PyTorch**：编码器 `h max|Δ|=0.0e+00`，
  predictor `pred max|Δ|=1.7e-06`（batch=6；
  阈值 1e-5；`h bit-exact; pred 在 batch=1 时也 bit-exact，batch>1 时存在 ~2e-6 的 SDPA 批量 kernel 舍入差（<< 1e-5 阈值），非移植错误`）

| 行 | 输入 | 预测 latent 对比 | 均值 cos |
|---|---|---|---|
| Blue_flower_by_Elena_Stravoravdi + fixed action | 真实图片 | pred vs current-frame latent | -0.0179 |
| Mirror_by_Uday_Nakade + fixed action | 真实图片 | pred vs current-frame latent | -0.0129 |
| jj_light_by_Hiking93 + fixed action | 真实图片 | pred vs current-frame latent | 0.0248 |
| jj_dark_by_Hiking93 + fixed action | 真实图片 | pred vs current-frame latent | -0.0172 |
| franka_frame_0 + fixed action | 真实图片 | pred vs current-frame latent | -0.0129 |
| franka real transition (frame0 -> frame1) | 真实图片 | pred vs TRUE frame1 latent | -0.0113 |

![ac](stage_demo/ac.png)

> ⚠️ **重要限制**：RANDOM-INIT AC weights: future prediction is NOT semantically meaningful; numeric/pipeline validation only. Pass --ac-weights <exported official ckpt>.bin for meaningful results.
>
> 本机只有 ViT-L 的官方真实权重；**AC 官方权重 Meta 未发布到 HF、fbaipublicfiles 不可达**，
> 因此阶段 2 的“未来帧”图只是**管线演示和数值一致性证明**，语义内容不可信。
> 拿到官方 `vjepa2-ac-vitg.pt` 后：
> `python tools/export_weights.py --model ac --ckpt vjepa2-ac-vitg.pt --out data/weights/ac_vitg_real`
> 然后用 `--ac-weights data/weights/ac_vitg_real.bin` 重跑本阶段即可得到有意义的预测。
>
> 另外 V-JEPA 2 没有像素解码器，predictor 输出是 **latent**；“未来帧”一栏是
> 在 gallery 中按预测 latent 的余弦检索出的近似帧（真实权重下才有意义）。

## 复现

```bash
# 全流程（本机 22 GiB RAM + 2 GiB swap，必须经 heavy_run 串行）
tools/heavy_run.sh -- .setup/venv/bin/python tools/run_stage_demo.py --stage pretrain
tools/heavy_run.sh -- .setup/venv/bin/python tools/run_stage_demo.py --stage ac
tools/heavy_run.sh -- .setup/venv/bin/python tools/run_stage_demo.py --stage all
```

产物：`results/stage_demo/{pretrain,ac}.png`、`results/stage_demo/{pretrain,ac}.json`。
