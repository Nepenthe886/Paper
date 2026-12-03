# V-JEPA 2-AC teacher-forcing L1 对照（D4）

本文件记录 **V-JEPA 2-AC**（冻结 ViT-g 编码器 + 24 层动作条件 predictor）的 C++ 实现与
官方 PyTorch 参考实现（`facebookresearch/vjepa2` @ `204698b`，`app/vjepa_droid/train.py`
的 teacher-forcing 定义）的数值对照。

> **口径（必读）**：本机无 GPU、无官方 `.pt` 权重下载渠道。数值验证 =
> **官方 PyTorch 随机初始化权重**（`tools/export_weights.py --model ac --random-init
> --seed 0` 导出的 official state_dict 同键/shape manifest，`data/weights/ac_vitg.bin`）
> + **官方 PyTorch 前向金标准**（`data/golden/ac_vitg`、`data/golden/ac_layers`）。
> 这里的 “Python” 指标由 `tools/check_dump.py` 用 **NumPy float64** 独立计算，
> **不经过 C++ 的 `--compare` 逻辑**。

---

## 1. 结论

| 测试 | 张量数 | 结论 |
|---|---|---|
| `ac_vitg`（franka 8 帧，teacher-forcing） | 6 | **全部 bit-exact**：`h`、`h_norm`、`pred`、`pred_norm`、`loss_l1`、`pred_next` 的 `max|Δ| = 0.0`（float32 逐位相同） |
| `ac_layers`（T=2，256px，逐层） | 33 | **全部 bit-exact**：含 `ac.predictor_embed`、`ac.block.00…23`、`ac.norm`、`ac.proj`、`h/h_norm/pred/pred_norm/loss_l1/pred_next` |
| **端到端 `.npz` 路径**（`--traj notebooks/franka_example_traj.npz`） | 33 | **全部 bit-exact**：C++ 自己完成 npz 解压 → uint8 预处理 → `poses_to_diff` 动作构造 → 前向，结果仍与官方 PyTorch 金标准逐位相同 |
| `loss_l1` | 1 | Python `1.135637879371643`（float32 bits `0x3f915c95`）== C++ 同值同 bits；**绝对误差 0，相对误差 0** |

也就是说：AC predictor 的因果 mask、action/state token 拼接、单帧 tubelet 复制编码、
LayerNorm（无 affine，eps=1e-5）、L1 归约在 C++ 里与 PyTorch 完全一致。

---

## 2. 复现命令

环境（本机 CPU）：

```bash
cd vjepa2_cpp
export TORCHROOT=/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/lib/python3.10/site-packages/torch
export LD_LIBRARY_PATH=$TORCHROOT/lib:$LD_LIBRARY_PATH
```

### 2.1 主用例：8 帧 teacher-forcing（与 `data/golden/ac_vitg` 对拍）

```bash
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
  --inputs-from data/golden/ac_vitg --compare data/golden/ac_vitg \
  --teacher-forcing-loss 1 \
  --dump data/out/audit/ac_vitg --parity-json results/run_all/parity/ac_vitg.json
# exit 0；6 tensors, 0 failed；loss_l1 = 1.135638
```

期望输出（节选）：

```
[vjepa2_ac] source=golden:data/golden/ac_vitg clip=[1,3,8,256,256] actions=[1,7,7] states=[1,7,7]
             h=[1,2048,1408] pred=[1,1792,1408] loss_l1=1.135638 dtype=fp32 device=cpu
tensor      shape             max|d|     mean|d|     cos        status
h           [1,2048,1408]     0.000e+00  0.000e+00   1.00000000 OK
...
parity: 6 tensors, 0 failed, atol=1.000e-05 min_cos=0.99999000
```

### 2.2 逐层用例：`ac_layers`（T=2，256px，33 张量）

```bash
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
  --inputs-from data/golden/ac_layers --compare data/golden/ac_layers \
  --dump-layers --parity-json results/run_all/parity/ac_layers.json
# exit 0；33 tensors, 0 failed
```

### 2.3 端到端 `.npz` 路径（D4 的“预处理+动作构造”证据）

```bash
# npz(2 帧) -> 8 帧平铺，对比 ac_vitg 金标准
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
  --traj ../vjepa2/notebooks/franka_example_traj.npz --frames 8 \
  --compare data/golden/ac_vitg   # 实测日志见 results/ac_logs/ac_traj.out

# npz(2 帧) -> T=2，对比 ac_layers 逐层金标准（33 张量）
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
  --traj ../vjepa2/notebooks/franka_example_traj.npz --frames 2 \
  --compare data/golden/ac_layers --dump-layers \
  --parity-json results/parity/ac_npz_end_to_end.json   # 已存在
```

实测（本机 CPU）：`--frames 8` 6/6 bit-exact（见 `results/ac_logs/ac_traj.out`）；
`--frames 2` 33/33 bit-exact、`loss_l1` 同值。

### 2.4 独立复核（NumPy float64，不复用 C++ compare 判据）

```bash
# 先写 dump（2.1 已用 --dump 写出；这里重复一遍也可）
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
  --inputs-from data/golden/ac_vitg --dump data/out/ac_vitg

python3 tools/check_dump.py --golden data/golden/ac_vitg \
  --dump data/out/ac_vitg --json results/audit/ac_vitg.json
# exit 0；6 tensors: 6 OK；worst max|d|=0.000e+00 worst cos=1.000000000000
```

`results/audit/ac_vitg.json` 里的 `max_abs / mean_abs / rel_l2 / cos` 均由
`np.float64` 计算、shape 严格相等校验、NaN/Inf 检查；与 C++ 判据无关。

---

## 3. 逐张量数值（8 帧主用例）

数据来源：C++ `--parity-json`（`results/run_all/parity/ac_vitg.json`）与独立复核
（`results/audit/ac_vitg.json`），两者一致。

| tensor | shape | max\|Δ\| | mean\|Δ\| | rel L2 | cos | 阈值 (fp32) | 结论 |
|---|---|---|---|---|---|---|---|
| `h` | [1,2048,1408] | 0.000e+00 | 0.000e+00 | 0.0 | 1.000000000 | <1e-5 / >0.99999 | PASS |
| `h_norm` | [1,2048,1408] | 0.000e+00 | 0.000e+00 | 0.0 | 1.000000000 | 同上 | PASS |
| `pred` | [1,1792,1408] | 0.000e+00 | 0.000e+00 | 0.0 | 1.000000000 | 同上 | PASS |
| `pred_norm` | [1,1792,1408] | 0.000e+00 | 0.000e+00 | 0.0 | 1.000000000 | 同上 | PASS |
| `loss_l1` | [1] | 0.000e+00 | 0.000e+00 | 0.0 | 1.000000000 | 同上 | PASS |
| `pred_next` | [1,256,1408] | 0.000e+00 | 0.000e+00 | 0.0 | 1.000000000 | 同上 | PASS |

`loss_l1` 细节：

| 量 | 值 |
|---|---|
| Python (golden `data/golden/ac_vitg/loss_l1.bin`) | `1.135637879371643` |
| C++ (`data/out/audit/ac_vitg/loss_l1.bin`) | `1.135637879371643` |
| float32 位模式（两者） | `0x3f915c95` |
| 绝对误差 | `0.0` |
| 相对误差 | `0.0`（< 1e-3 验收阈值） |

> L1 定义（与 `app/vjepa_droid/train.py` 一致，SPEC §5）：
> `h_all = LayerNorm(encoder(每帧))`；`pred = predictor(LN(h)[:, :T-1], actions, states)`；
> `loss = mean(|LN(pred) - h_all[:, HW:]|)`，`loss_exp=1`，对全部元素取均值（fp32）。
> C++ 与 PyTorch 的归约顺序/掩码完全一致，故逐位相同。

`ac_layers`（33 张量）逐张量表见
[`results/parity_report.md`](parity_report.md) §4；`h/h_norm/pred/pred_norm/loss_l1/pred_next`
与 `ac.predictor_embed`/`ac.block.00…23`/`ac.norm`/`ac.proj` 全部 `max|Δ|=0`。

---

## 4. 为什么能 bit-exact（实现要点核对）

1. **逐帧编码**：`[B,3,T,H,W]` → `[B*T,3,1,H,W]` → 沿 T 复制 2 次 → 编码器 → `[B,T,HW,D]`
   （等价 `train.py::forward_target`），`h` 未归一化。
2. **因果 mask**：`build_action_block_causal_attention_mask(T,16,16,add_tokens=2)`，
   `N_T=2+256`，`bool` mask **True=可见**，按实际 token 数切片。
3. **token 顺序**：每帧 `[action_token, state_token, 256 spatial]`，`predictor_embed` 后
   `view(B,T,258,D)` 再 `cat([a,s,x])`，与 `ac_predictor.py` 一致。
4. **归一化**：`layer_norm_no_affine` eps=1e-5（PyTorch 默认），无 weight/bias。
5. **loss**：`mean(|LN(pred) - h_norm[:, HW:]|)`，float32 归约，与 `loss_exp=1` 一致。
6. **动作构造**：`poses_to_diff`（`R=Rz@Ry@Rx`，`ΔR=Re·Rsᵀ`，欧拉角反解含万向锁处理）
   已有 `--traj` 端到端验证（§2.3），与 Python/SciPy 等价实现差 0。

---

## 5. 复现的端到端证据链（npz 路径）

`--traj` 路径把 “读 npz → 预处理 → 构造 actions/states → 前向” 整条链放在 C++ 里，
再与官方金标准比较，因此同时验证了：

| 环节 | 证据 |
|---|---|
| npz(zip) 解压 + `.npy` 解析（含 deflate） | `results/ac_logs/ac_traj.out`：与 ac_vitg 金标准 6/6 bit-exact；ac-impl smoke 覆盖 stored/deflate 两种 |
| uint8 → `(px-255·mean)/(255·std)` 预处理 | 同一 run 逐位一致（clip 输入与 golden `inputs.bin` 相同） |
| `poses_to_diff`（states→actions） | npz 8 帧路径与 golden `actions` 完全一致；ac-impl smoke 里 C++ vs SciPy 等价实现 `max|d|=0` |
| 前向 + teacher-forcing L1 | 6/6 张量 `max|d|=0`，loss 位模式相同 |

`--dump-inputs DIR` 可把 C++ 预处理后的 `clip/actions/states` 写成金标准输入格式；
ac-impl 用它将 npz 输出与 Python `prepare_samples.py` 的结果逐位对比（`max|d|=0`）。

---

## 6. 矩阵补充：batch>1 的 AC 前向（无金标准）

`tests/run_all.sh` 的多形状回归用**合成确定性输入**跑 AC：
`--input clip_B4_T8_256.bin --actions actions_B4_T8.bin --states states_B4_T8.bin`，
检查 `h/h_norm/pred/pred_norm/pred_next/loss_l1` 形状与有限性（无 crash）。结果见
[`results/multi_shape.md`](multi_shape.md)（该项无官方 golden，不对数值做 parity 断言）。

---

## 7. 未验证 / 限制

1. **无官方预训练权重**：以上全部基于 random-init（seed=0）manifest；`--ckpt` 真实
   `vjepa2-ac-vitg.pt` 路径未实测（本机无 `.pt`）。
2. **无 GPU**：CPU fp32 验证；`--device cuda` / cu128 LibTorch 路径未实测。
3. **AC bf16**：只有 ac-impl 的冒烟级用例（小模型/小输入），没有大模型 + 官方 golden
   的 bf16 逐张量证据；本报告不给 bf16 数值结论。
4. **8 帧轨迹是平铺构造**：官方 npz 只有 2 帧，`frame t ← 源帧 t%2`，不代表真实 8 帧运动。
