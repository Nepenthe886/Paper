# V-JEPA 2-AC（动作条件）C++/LibTorch 实现与对拍报告

任务：task-4（owner: ac-impl）。本报告记录 AC predictor / AC 推理模型、`vjepa2_ac` CLI、
`.npz` / 视频 IO 与动作构造（`poses_to_diff`）的实现，以及与官方 PyTorch 参考
（`vjepa2/src/models/ac_predictor.py` + `app/vjepa_droid/train.py`，commit 204698b）的对拍结果。

> **环境事实（与 SPEC §0 一致）**：本机无 NVIDIA GPU，无法下载官方 `.pt`；
> 数值验证采用**官方 PyTorch 代码 + 随机初始化权重**（`tools/export_weights.py` 导出的
> manifest），金标准由官方模块前向生成。真实 `.pt` 权重路径代码同样支持（`--ckpt` 指向
> 由 `export_weights.py --ckpt` 导出的 manifest），但本机无法实测官方预训练权重。

---

## 1. 交付文件（本任务写作用域）

| 文件 | 内容 |
|---|---|
| `src/model/ac_predictor.cpp` | `ACPredictorConfig`（from_json/to_json）、`ACPredictor`（因果 mask 模板 + forward + load） |
| `src/model/ac_model.cpp` | `ACModelConfig`、`ACModel::encode_frames` / `ACModel::forward`（teacher-forcing L1） |
| `src/main_ac.cpp` | `vjepa2_ac` CLI（SPEC §4）：4 种输入来源、dump/compare/逐层/退出码 |
| `src/io/npz.cpp` | `.npz` 读取：ZIP 中央目录 + raw deflate（zlib）+ `.npy` 头解析 |
| `src/io/video.cpp` | OpenCV 视频解码 + resize + BGR→RGB + ImageNet 归一化 → `[3,T,res,res]` |
| `tools/smoke_ac.py` | 小模型自测：导出权重、官方 golden、C++ 对拍、CLI/IO 回归（18 项检查） |
| `results/ac_notes.md` | 本报告 |
| `results/ac_logs/` | 原始对拍日志（见 §5） |

说明：`results/ac_logs/`、`results/smoke_ac.json`、`results/ac_layers_parity.json` 是本任务运行时
产生的**证据文件**；`results/**` 的正式汇总仍由 verifier 维护。

---

## 2. 实现要点（逐行对照官方代码）

### 2.1 `ACModel`（`app/vjepa_droid/train.py::forward_target/forward_predictions/loss_fn`）

```
encode_frames: clip[B,3,T,H,W]
  -> permute(0,2,1,3,4).flatten(0,1)      [B*T,3,H,W]
  -> unsqueeze(2).repeat(1,1,2,1,1)       [B*T,3,2,H,W]   # 单帧沿 tubelet=2 复制
  -> Encoder.forward(tag="enc")           # 官方逐帧循环等价形式（见 §5.1 证明逐位一致）
  -> view(B,T,HW,D).flatten(1,2)          [B,T*HW,D]
h      = encode_frames(clip)                         # 未归一化
h_norm = F.layer_norm(h,(D,))                        # 无 weight/bias, eps=1e-5
pred   = predictor(h_norm[:, :(T-1)*HW], actions[B,T-1,7], states[B,T-1,7])
pred_norm = F.layer_norm(pred,(D,))
loss_l1 = mean(|pred_norm - h_norm[:, HW:]|).reshape(1)   # L1 / loss_exp=1 / 全元素平均
```
（对应 train.py 中 `normalize_reps=True`、`loss_exp=1`、`auto_steps=1` 的 teacher-forcing 分支。）

### 2.2 `ACPredictor`（`ac_predictor.py::VisionTransformerPredictorAC`）

- 配置取自 manifest `meta.predictor`（SPEC §2.2）；构造时按
  `build_action_block_causal_attention_mask(num_frames/tubelet, grid, grid, add_tokens=2)`
  建模板（vitg：`grid_depth=32, grid=16, add_tokens=2` → `Nmax=8256`，bool `[8256,8256]` ≈ 68 MB，
  运行期切 `[:N,:N]` 并 contiguous）。
- forward：`x=predictor_embed(z)`；`T=z.size(1)/HW`；`s=state_encoder(states).unsqueeze(2)`；
  `a=action_encoder(actions).unsqueeze(2)`；`cat([a,s,x],2).flatten(1,2)`；
  `use_extrinsics=true` 时顺序为 `cat([a,s,e,x],2)` 且 `add_tokens=3`（已实现，未实测，见 §6）；
  逐 `ACBlock`；`view(B,T,2+HW,D)[:, :, 2:, :].flatten(1,2)`；`predictor_norm → predictor_proj`。
- 权重：`predictor.predictor_embed/action_encoder/state_encoder/extrinsics_encoder/
  predictor_blocks.NN/predictor_norm/predictor_proj`；即使 `use_extrinsics=false` 也**加载并
  形状校验** `extrinsics_encoder`（SPEC §2.1）。
- 激活回调名严格按冻结契约：
  | 名字 | 位置 | 形状（ac_layers, T'=1） |
  |---|---|---|
  | `ac.predictor_embed` | predictor_embed(z) 且**已拼入 [action,state] token 后**（= block0 输入） | `[1,258,1024]` |
  | `ac.block.NN` | 每个 ACBlock 输出 | `[1,258,1024]` |
  | `ac.norm` | `predictor_norm` 输出（已切掉 cond token） | `[1,256,1024]` |
  | `ac.proj` | `predictor_proj` 输出（== `pred`） | `[1,256,1408]` |
  | `enc.patch_embed/enc.block.NN/enc.norm` | `ACModel::encode_frames` 的 encoder 回调（tag `"enc"`） | 按 T 定 |

### 2.3 `vjepa2_ac` CLI（SPEC §4）

```
vjepa2_ac --ckpt W.bin (.json 自动推导, 也可 --weights-json)
          (--inputs-from GOLDEN_DIR
           | --traj traj.npz --frames 8
           | --input clip.bin --input-shape 1,3,8,256,256 --actions a.bin --states s.bin)
          [--dtype fp32|bf16] [--device cpu|cuda]
          [--dump DIR] [--compare GOLDEN_DIR] [--dump-layers]
          [--teacher-forcing-loss 1] [--atol X] [--min-cos X] [--parity-json F]
          [--dump-inputs DIR]     # 额外调试口：把本次输入按 golden inputs 格式写出
```
- dump/compare 输出名：`h, h_norm, pred, pred_norm, loss_l1, pred_next`（`pred_next = pred[:, :HW]`）
  以及 `enc.*` / `ac.*` 逐层。
- `--compare` 自动开逐层：golden 含 `ac.block.*` 等名字时自动 dump `ac.*`；`enc.*` 仅在 golden
  明确含 `enc.*` 时输出（避免 ac_layers/ac_vitg 对拍时产生无谓的 100+ MB 额外 tensor）；
  `--dump-layers` 且不 compare 时同时输出 `enc.*` 与 `ac.*`。
- `--teacher-forcing-loss 0` 时省略 `loss_l1`（其余输出不变）。
- 退出码：`0` 成功且 parity 通过；`1` 运行错误（缺参/坏权重/坏 npz/golden 形状不符等）；`2` parity 超阈值。
- `--inputs-from` 只要求 `inputs.json/inputs.bin`（SPEC §3：index.json 是输出清单，可缺省），
  因此 `--dump-inputs` 产出的目录可直接回灌。

### 2.4 `.npz` / 视频 IO / `poses_to_diff`

- `src/io/npz.cpp`：解析 ZIP **中央目录**（EOCD → central directory → local header），支持
  `stored(0)` 与 `deflate(8)`（用 `inflateInit2(-MAX_WBITS)` 处理 numpy/zipfile 的 **raw deflate**），
  `.npy` v1/v2/v3 头；dtype：`<f4 <f8 <f2 <i4 <i8 <i2 <i1 |u1`；C 序；Fortran 序/ZIP64/大端 **报错**；
  pickle 对象数组（`|O`）跳过并 warning。实测 `np.savez`（stored）与 `np.savez_compressed`（deflate）均逐位一致。
- `src/io/video.cpp`：`cv::VideoCapture` 读前 `frames` 帧 → `cv::resize(..., INTER_LINEAR)` 到 `res×res`
  → `COLOR_BGR2RGB` → `(px - 255*mean)/(255*std)`（ImageNet，float32）→ `[3,T,res,res]`；
  不足帧时重复末帧并 warning；无 OpenCV 时 `video_backend_available()==false` 且报错退出 1。
  实测 `vjepa2_encode --video` 与「Python cv2 解码+resize+RGB+归一化后写 raw bin」两条路径的
  encoder 输出 **max|d| = 0**（系统 OpenCV 4.5.4，FFV1 无损 AVI，80×80→64×64 bilinear）。
- `main_ac.cpp` 内 `poses_to_diff`：`R=Rz(c)Ry(b)Rx(a)`；`dR=Re·Rs^T`；
  `pitch=atan2(-R20, hypot(R00,R10))`，`roll=atan2(R21,R22)`，`yaw=atan2(R10,R00)`，
  万向锁（`hypot(R00,R10)<=1e-8`）取 `roll=0, yaw=atan2(-R01,R11)`；
  xyz/gripper 差值在 float32 中计算后再转 float64（与 `tools/prepare_samples.py`/SciPy 语义逐位一致）。
- `--traj`：`frame t -> 源帧 t % T_real`（SPEC §9 的确定性平铺），`states` 同步平铺，
  `actions = poses_to_diff(tiled_states)`，`states_in = tiled_states[:-1]`；
  预处理 `(px - 255*mean)/(255*std)`，输出 `[B,3,T,H,W]`。

---

## 3. 官方 golden 对拍（真实尺寸 ac_vitg 权重，fp32）

权重：`data/weights/ac_vitg.bin`（5.27 GB，kind=ac，官方 `vit_giant_xformers` + AC predictor，
随机初始化 seed=0，`tools/export_weights.py` 导出）；金标准：`tools/export_golden.py` 用官方模块前向生成。

### 3.1 `data/golden/ac_vitg`：T=8 帧 256px（franka 2 帧平铺成 8 帧），6 个输出

命令：
```bash
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
    --inputs-from data/golden/ac_vitg --compare data/golden/ac_vitg
# exit code 0
```

| tensor | shape | max\|Δ\| | mean\|Δ\| | cos |
|---|---|---|---|---|
| h | [1,2048,1408] | **0.000e+00** | 0 | 1.00000000 |
| h_norm | [1,2048,1408] | **0.000e+00** | 0 | 1.00000000 |
| pred | [1,1792,1408] | **0.000e+00** | 0 | 1.00000000 |
| pred_norm | [1,1792,1408] | **0.000e+00** | 0 | 1.00000000 |
| loss_l1 | [1] | **0.000e+00** | 0 | 1.00000000 |
| pred_next | [1,256,1408] | **0.000e+00** | 0 | 1.00000000 |

`loss_l1 = 1.135638`（fp32，golden 相同）。**6/6 全部逐位一致（max|d|=0）**。

### 3.2 `data/golden/ac_layers`：T=2 帧 256px，33 个输出（6 摘要 + 24 block + predictor_embed/norm/proj）

命令：
```bash
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
    --inputs-from data/golden/ac_layers --compare data/golden/ac_layers
# exit code 0；parity: 33 tensors, 0 failed
```
全部 33 个 tensor `max|Δ| = 0.000e+00`、`cos = 1.0`，包括：
`ac.predictor_embed [1,258,1024]`、`ac.block.00..23 [1,258,1024]`、`ac.norm [1,256,1024]`、
`ac.proj [1,256,1408]`、`h/h_norm [1,512,1408]`、`pred/pred_norm [1,256,1408]`、`loss_l1=1.136385`。
→ 因果 mask、action/state 条件 token 交织、AC RoPE（含 action token 1D 时间旋转）、
逐层语义与官方实现**逐位一致**。原始日志：`results/ac_logs/ac_layers.out`；
parity JSON：`results/ac_layers_parity.json`（`results/ac_vitg_parity.json` 由 verifier 生成，同为全 0）。

### 3.3 `--traj` 端到端（真实 `franka_example_traj.npz`，非 golden 输入）

```bash
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
    --traj ../vjepa2/notebooks/franka_example_traj.npz --frames 8 \
    --dump-inputs results/ac_logs/franka_inputs \
    --compare data/golden/ac_vitg          # exit code 0
```
- 模型输出与 golden **max|Δ| = 0**（6/6，`loss_l1=1.135638`）；日志 `results/ac_logs/ac_traj.out`。
- `--dump-inputs` 与 Python 参考逐位比较：
  `clip vs prepare_samples.franka_clip_8x256()` = **0.0**，
  `actions/states vs franka_actions_states()` = **0.0**，且与 `data/golden/ac_vitg/inputs.bin` = **0.0**。
  → `.npz` 读取 + ImageNet 预处理 + `poses_to_diff` + 平铺规则与金标准构造完全一致。

### 3.4 verifier 独立复核（`tests/run_all.sh`）

verifier 的独立验收套件（`results/run_all/summary.tsv`，2026-12-03）对本实现的结果：

| test | status | detail |
|---|---|---|
| ac_layers | PASS | exit=0; 33 tensors, worst max\|d\|=0, failed=0 |
| ac_vitg | PASS | exit=0; 6 tensors, worst max\|d\|=0, failed=0 |
| ac_npz_end_to_end | PASS | exit=0; 33 tensors, worst max\|d\|=0, failed=0 |
| shape:ac_b1_t8_256 | PASS | out_shape/h/pred/pred_norm/pred_next/loss_l1 全部形状正确、有限 |
| shape:ac_b4_t8_256（B=4/T=8/256px） | PASS | 形状正确、有限 |
| audit:ac_layers（`tools/check_dump.py`，Python float64 独立复核，不走 C++ compare） | PASS | 33/33 tensor OK，worst max\|d\|=0 |

> 注意：run_all 里的 `ac_npz_end_to_end` 同时传了 `--inputs-from ac_layers` 与 `--traj ...`；
> 按 SPEC §4「`--inputs-from` 时忽略 `--traj`」，该条实际走的是 golden 输入（仍 PASS，但未覆盖 npz 路径）。
> 真正覆盖 `.npz` 路径的是本报告的 §3.3（只传 `--traj`，8 帧，与 ac_vitg golden max|d|=0）；
> 建议 verifier 把该条改为不传 `--inputs-from`，或改用 `--frames 2` 单独跑 npz。

---

## 4. 小模型自测（`tools/smoke_ac.py`）

小模型：`img_size=64, patch=16`（grid 4×4，HW=16），encoder 64-d/2 层/4 头，
predictor 64-d/2 层/4 头（head_dim=16 → RoPE 4/4/4 + 4 维不旋转）。
权重 `data/weights/smoke_ac.{bin,json}`（kind=ac，随机初始化 seed=42，64 个 tensor，回灌校验通过）。
> 说明：任务建议的 predictor_embed_dim=32/4 头（head_dim=8）会触发**上游 RoPE 实现自身的
> "repeat bug" 崩溃**（`d_dim=2` 时 `emb_sin.squeeze(-1)` 退化成标量，官方代码 `repeat` 报
> size mismatch），故小模型取 64-d/4 头以绕开该上游限制。

运行：`../.setup/venv/bin/python tools/smoke_ac.py` → **19/19 检查通过**（`results/smoke_ac.json`）。

| 检查 | 参考（官方 PyTorch） | 结果 |
|---|---|---|
| fp32 摘要 T=2 | `smoke_ac`（6 输出） | **max\|Δ\|=0**（6/6），loss 一致 |
| fp32 批量 B=2 T=2 | `smoke_ac_batch2`（6 输出） | **max\|Δ\|=0**（6/6） |
| fp32 逐层 T=3 | `smoke_ac_layers`（11 输出，含 `ac.*` 逐层） | **max\|Δ\|=0**（11/11） |
| bf16 T=2 | `smoke_ac_bf16`（全 bf16 参考，见 §6.1） | **max\|Δ\|=0**（11/11），阈值 1e-2 |
| `.npz`→模型（stored zip） | `smoke_ac_npz` | **max\|Δ\|=0**（6/6） |
| `.npz`→模型（deflate zip） | `smoke_ac_npz` | **max\|Δ\|=0**（6/6） |
| npz 输入重建 vs Python | `prepare_samples` | clip/actions/states 全 **0.0** |
| 真实 franka 位姿 `poses_to_diff` | `prepare_samples.poses_to_diff`（SciPy 等价） | **0.0** |
| 万向锁分支（pitch=π/2） | 同上 | **0.0** |
| raw `--input/--actions/--states` | `smoke_ac` golden | **max\|Δ\|=0** |
| `--dump-layers` 名字/形状 | 冻结契约 | 15 tensor（enc.*/ac.* 齐全） |
| `--teacher-forcing-loss 0` | SPEC | 无 `loss_l1`，其余 5 tensor |
| CLI `--help` | SPEC | exit 0 |
| CLI 缺 `--ckpt` / 缺输入 / 坏权重 | SPEC | exit 1 |
| dump 格式回灌（dump → `--inputs-from`+`--compare`） | SPEC §3 | exit 0 |
| 故意超阈值 | SPEC §4 | exit 2 |
| 视频 IO（OpenCV 路径） | Python cv2 解码+预处理 | video-vs-raw encoder **max\|Δ\|=0** |

bf16 参考说明（权威 bf16 对拍）：C++ bf16 对「全 bf16 官方参考」逐位一致；对 fp32 golden 的
信息性偏差（小模型）：`h=2.84e-2, h_norm=2.84e-2, pred=4.09e-3, pred_norm=2.65e-2,
loss_l1=2.87e-3`。真实权重 ac_layers 上 bf16 vs fp32：`h` max 1.81e-1/mean 1.17e-2、
`pred` max 6.83e-2/mean 1.03e-2、`loss_l1` 差 3.57e-3、cos ≥ 0.9998
（1408 维特征在 bf16 下逐元素 max 偏差本就 >1e-2，**bf16 必须对 bf16 金标准判 parity**；
日志 `results/ac_logs/ac_layers_bf16.out`）。

---

## 5. 关键正确性证明 / 实现细节

1. **编码器批量 vs 官方逐帧循环**：官方 `ac_encode_frames` 逐帧 `enc(clip[:,:,t:t+1].repeat(...))` 后
   `cat(dim=1)`；C++ 把 `[B*T,3,2,H,W]` 一次送入 encoder。两者在 ac_vitg（T=8）与 ac_layers 上
   `h` 均 **max|Δ|=0**，即批量与逐帧完全等价。
2. **因果 mask**：模板 `[8256,8256]`；`ac_layers` 只有 1 个预测帧（N=258）也逐位一致，
   证明 `[:N,:N]` 切片与 `add_tokens=2` 的 token 布局正确。
3. **层归一化**：`h_norm/pred_norm` 用 `F.layer_norm(x,(D,))`（无 affine，eps=1e-5，SPEC §6.14），
   与官方一致且逐位相同。
4. **loss**：`mean(|LN(pred)-h_norm[:,HW:]|)` 全元素平均（`loss_exp=1`，不除 exp），
   ac_vitg loss=1.135638、ac_layers loss=1.136385，与 golden 逐位相同。
5. **bf16 语义**（SPEC §6.15）：权重与输入 cast bf16 后前向；`LayerNorm/SDPA` 等 CUDA 端行为
   由 LibTorch CPU kernel 给出，与官方 bf16 参考逐位一致（见 §4 / §6.1）。

---

## 6. 已知限制 / 遗留问题

1. **官方 AC 的 bf16「cast-model」路径在上游本身不可运行**：`ACRoPEAttention.separate_positions`
   返回 **float32** 位置（`1.0*ids`），而 `rotate_queries_or_keys` 用 `x.dtype`（bf16）构造频率 →
   q/k 变 float32、v 仍 bf16 → `F.scaled_dot_product_attention` 报 mixed dtype。
   最小修复是把位置先 `pos.to(x.dtype)`（这正是官方 encoder 路径的行为，也是被移植的
   `rotate_queries_or_keys` 契约：`pos ... converted to x.dtype`）。`tools/smoke_ac.py` 用这一行
   归一化生成全 bf16 金标准，C++ bf16 与其**逐位一致**。
   → 若需要**真实权重**的 AC bf16 金标准，建议 golden-tool 增加 `ac_layers_bf16` run（cast 权重/输入
   + 上述一行位置 dtype 归一化），预期与 C++ `--dtype bf16` 逐位一致；当前该 golden 不存在，
   因此真实权重只做了 fp32 对拍（bf16 与 fp32 的差值见 §4 末尾，不作为 1e-2 判据）。
2. **extrinsics 路径未实测**：`use_extrinsics=true` 的构造/加载/`cat([a,s,e,x])`/`add_tokens=3`
   均已实现且 `extrinsics_encoder` 加载并 shape 校验，但本机没有 `use_extrinsics=true` 的
   AC 权重/golden（官方 AC ckpt 为 false），故未做数值对拍。若后续提供该配置，CLI 只需在
   `inputs.json`/`--extrinsics` 提供 `[B,T-1,6]`。
3. **SwiGLU/SiLU 未实现**（SPEC §6.9 明确不要求）：AC vitg `use_SiLU=False`，走 Linear→GELU→Linear。
4. **mask 模板内存**：vitg 配置下 `num_frames=64` → `Nmax=32*258=8256`，bool 模板 68 MB
   （构造即分配，运行期切片）；如需省内存可把 `meta.predictor.num_frames` 改为实际使用的
   2×(T-1) 上限，但会改变 manifest 配置，需 weights-tool 配合，默认保持 SPEC 原样。
5. **npz 限制**：不支持 ZIP64（>4 GB 存档）、Fortran 序、大端 npy；pickle 对象数组跳过。
   franka npz 实际只有 2 帧（SPEC §9），`--frames N>2` 按 `t % 2` 平铺。
6. **视频 IO 依赖 OpenCV**：本机 build 检测到系统 OpenCV 4.5.4（`VJEPA2_HAVE_OPENCV=1`）；
   无 OpenCV 的构建会给出明确错误并返回 1。
7. `--dump-inputs` 是 SPEC 之外的**调试便利参数**（本次用于验证预处理/动作构造），不影响冻结 CLI 行为。

---

## 7. 复现命令汇总

```bash
cd /home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2_cpp
TORCHROOT=/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/lib/python3.10/site-packages/torch
cmake --build build -j16                       # GLOB 自动收录新 cpp
PY=/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/bin/python

# 1) 小模型自测（导出 smoke_ac 权重 + 生成 smoke_ac* golden + 18 项 C++ 检查）
$PY tools/smoke_ac.py

# 2) 官方真实尺寸 golden 对拍（fp32，5.27 GB AC 权重）
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
    --inputs-from data/golden/ac_layers --compare data/golden/ac_layers --parity-json results/ac_layers_parity.json
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
    --inputs-from data/golden/ac_vitg --compare data/golden/ac_vitg

# 3) .npz 轨迹端到端（npz/bmp→预处理→poses_to_diff→模型）
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin \
    --traj ../vjepa2/notebooks/franka_example_traj.npz --frames 8 \
    --dump-inputs results/ac_logs/franka_inputs --compare data/golden/ac_vitg
```

原始日志：`results/ac_logs/ac_layers.out`、`results/ac_logs/ac_vitg.out`、
`results/ac_logs/ac_traj.out`、`results/ac_logs/ac_layers_bf16.out`；
机器可读自测结果：`results/smoke_ac.json`。
