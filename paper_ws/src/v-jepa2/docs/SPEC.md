# V-JEPA 2 C++ 复现 —— 内部接口规格（冻结）

本文件是并行开发的**唯一契约**。所有 Python / C++ 模块必须遵守。任务总文档见
`/home/nepenthe/zmf/Paper/dsh-work-docs/VJEPA2_CPP_TASK.md`。

## 0. 环境（本机）

| 项 | 路径 |
|---|---|
| 开发目录（本仓库） | `/home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2_cpp` |
| 最终部署目录 | `/home/nepenthe/zmf/Paper/paper_ws/src/v-jepa2`（当前只读，收尾时 Lead 一次性部署） |
| 参考 PyTorch 仓库（只读） | `/home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2`（commit 204698b） |
| Python 参考环境 | `/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/bin/python`（torch 2.8.0+cpu） |
| LibTorch（C++） | `.setup/venv/lib/python3.10/site-packages/torch`（pip wheel 自带，CPU 版；GPU 机器请换官方 cu128 LibTorch） |
| 构建 | `cmake -S . -B build -DCMAKE_PREFIX_PATH=<torch dir>` |
| 运行 | `LD_LIBRARY_PATH=<torch dir>/lib:$LD_LIBRARY_PATH` |

本机无 NVIDIA 驱动、无官方权重下载（`download.pytorch.org`/`dl.fbaipublicfiles.com` 不通）。
因此**数值验证采用官方 PyTorch 代码随机初始化权重 + 金标准对拍**；真实权重路径代码同样支持，
一旦拿到 `.pt` 无需改代码。报告中必须写明这一事实。

## 1. 目录

```
vjepa2_cpp/
  CMakeLists.txt
  README.md
  include/vjepa2/...        # 头文件（Lead 冻结）
  src/...                   # 实现
  tools/                    # Python：vjepa2_ref.py / export_weights.py / export_golden.py ...
  tests/                    # C++ 单测 + run_all.sh
  data/weights/             # generated weights (.bin/.json)  (gitignore)
  data/golden/              # goldens                      (gitignore)
  data/samples/             # 小样本输入
  results/                  # parity 报告 + 原始数据
  docs/SPEC.md
```

## 2. 权重导出格式（`data/weights/<name>.bin|.json`）

bin：所有 tensor 按 manifest 顺序顺序拼接，**小端 float32**，C 顺序。
json：

```json
{
  "format": "vjepa2-cpp-weights-v1",
  "total_bytes": 123,
  "meta": {
    "source": "random-init",          // 或 "ckpt:/abs/path.pt"
    "seed": 0,
    "kind": "pretrain",               // "pretrain" | "ac"
    "name": "vitl",
    "encoder": { ...EncoderConfig... },
    "predictor": { ...config... }
  },
  "tensors": {
    "<key>": {"offset": 0, "shape": [1408,3,2,16,16], "dtype": "float32"}
  }
}
```

### 2.1 键名（必须与官方 state_dict 清洗后一致）

- 清洗规则：删除 `module.`、`backbone.`；**跳过含 `pos_embed` 的键**（模型用 RoPE）。
- `kind=pretrain`：保留顶层前缀 `target_encoder.` 与 `predictor.`。
  例：`target_encoder.patch_embed.proj.weight`、`target_encoder.blocks.0.norm1.weight`、
  `target_encoder.norm.weight`、`predictor.predictor_embed.weight`、`predictor.mask_tokens.3`、
  `predictor.predictor_blocks.0.attn.qkv.weight`、`predictor.predictor_norm.weight`、
  `predictor.predictor_proj.weight`。
- `kind=ac`：保留顶层前缀 `encoder.` 与 `predictor.`。
  AC predictor 含 `predictor_embed`、`action_encoder`、`state_encoder`、`extrinsics_encoder`
  （即使 `use_extrinsics=false` 也存在）、24×`predictor_blocks`、`predictor_norm`、`predictor_proj`。

### 2.2 配置块

```json
// EncoderConfig
{"img_size":256,"patch_size":16,"num_frames":64,"tubelet_size":2,"in_chans":3,
 "embed_dim":1408,"depth":40,"num_heads":22,"mlp_ratio":4.363636363636363,
 "qkv_bias":true,"use_rope":true,"norm_eps":1e-06}

// pretrain predictor（12 层/384/12 头/10 mask token）
{"img_size":256,"patch_size":16,"num_frames":64,"tubelet_size":2,
 "embed_dim":1408,"predictor_embed_dim":384,"out_embed_dim":1408,
 "depth":12,"num_heads":12,"mlp_ratio":4.0,"qkv_bias":true,"use_rope":true,
 "num_mask_tokens":10,"norm_eps":1e-06}

// ac predictor（24 层/1024/16 头）
{"img_size":256,"patch_size":16,"num_frames":64,"tubelet_size":2,
 "embed_dim":1408,"predictor_embed_dim":1024,"depth":24,"num_heads":16,
 "mlp_ratio":4.0,"qkv_bias":true,"use_rope":true,"is_frame_causal":true,
 "action_dim":7,"use_extrinsics":false,"norm_eps":1e-06}
```

模型变体：`vitl`(1024/24/16, mlp 4), `vith`(1280/32/16, mlp 4),
`vitg`(1408/40/22, mlp 48/11), `vitg384`(同 vitg, img_size=384)。`num_frames=64` 只是
RoPE 网格上限，实际输入 T 可任意（偶数，tubelet=2）；AC 预测器 `num_frames=64` 用于构造
32 帧因果 mask 模板，运行时按实际 token 数切片。

## 3. 金标准格式（`data/golden/<run>/`）

```
index.json    {"format":"vjepa2-golden-v1","meta":{...},"tensors":{"name":{"file":"<name>.bin","shape":[...],"dtype":"float32"}}}
inputs.json   {"format":"vjepa2-inputs-v1","tensors":{"name":{"file":"inputs.bin","offset":N,"shape":[...],"dtype":"float32|int32"}}}
inputs.bin
<name>.bin    每个输出一个文件（float32，C 顺序）
```

`index.json` 的 `meta` 至少包含：`kind`（encode/predict/ac/ops）、`weights`（对应权重名）、
`config`（模型配置，结构同 §2.2）、`argv`（生成命令）。
`inputs.json` 名字约定见 §5。C++ 的 `--compare` 只比较 `index.json` 中的输出名。

## 4. 命令行（冻结）

```
vjepa2_encode  --weights W.bin [--prefix target_encoder] \
               --inputs-from GOLDEN_DIR   # 读 GOLDEN inputs.bin（对拍模式）
               | --input clip.bin --input-shape 1,3,16,256,256 \
               | --video test.mp4 --frames 16 --res 256 \
               [--dtype fp32|bf16] [--device cpu|cuda] \
               [--dump DIR] [--compare GOLDEN_DIR] [--dump-layers] [--batch B]

vjepa2_predict --weights W.bin --inputs-from GOLDEN_DIR | --input ... --mask-ctx ... --mask-tgt ... \
               [--mask-index 1] [--dtype ...] [--dump DIR] [--compare GOLDEN_DIR] [--dump-layers]

vjepa2_ac      --ckpt W.bin  --inputs-from GOLDEN_DIR | --traj samples.npz --frames 8 \
               [--input clip.bin --input-shape ...] [--actions a.bin --states s.bin] \
               [--dtype ...] [--dump DIR] [--compare GOLDEN_DIR] [--dump-layers] \
               [--teacher-forcing-loss 1]
```

- `--inputs-from DIR`：从金标准 `inputs.json/inputs.bin` 读所有输入（clip/mask/actions/states），
  用于严格对拍；此时忽略 `--input/--video/--traj`。
- 退出码：0 成功且 parity 通过；1 运行错误；2 parity 超阈值。
- `--compare` 阈值：fp32 `max|Δ| < 1e-5` 且 `cos > 0.99999`；bf16 `max|Δ| < 1e-2` 且 `cos > 0.999`
  （可用 `--atol/--min-cos` 覆盖）。逐层测试（ops）用 1e-6。
- `--dump DIR`：把本次 C++ 输出按 §3 格式写出（float32），供 Python 侧复核。
- `--dump-layers`：额外输出中间层，名字见 §5。

## 5. 金标准输入/输出命名约定

### encode
- 输入：`clip` [B,3,T,H,W] float32；可选 `mask_ctx` [B,K] int32（token 索引，升序）。
- 输出：`out` [B,N,D]；`--dump-layers` 时：`tr.patch_embed`、`tr.block.00`…`tr.block.NN`（两位）、
  `tr.norm`。注意 block 编号与 Python 层号一致（0 起始）。

### predict（预训练 predictor）
- 输入：`x_ctx` [B,N_ctx,D] float32（编码器对 context token 的输出，**未**加 predictor norm）；
  `mask_ctx`、`mask_tgt` [B,K] int32；可选 `mask_index` [1] int32（默认 1）。
- 输出：`out` [B,K_tgt,D]；层：`pred.predictor_embed`、`pred.block.00`…、`pred.norm`、
  `pred.proj`（proj 之前已 un-sort 到 target 顺序）。

### ac
- 输入：`clip` [B,3,T,H,W]；`actions` [B,T-1,7]；`states` [B,T-1,7]（送入 predictor 的 states，
  即原 states 去掉最后一帧）。可选 `extrinsics`。
- 输出：`h` [B,T*256,D]（编码器逐帧输出, **未归一化**）、`h_norm`（LayerNorm 后）、
  `pred` [B,(T-1)*256,D]（predictor 原始输出）、`pred_norm`、`loss_l1`（标量 tensor），
  `pred_next` == `pred` 的首帧（[B,256,D]）便于查错；层：`enc.block.00`…（可选）、
  `ac.block.00`…、`ac.norm`。
- teacher-forcing L1 定义（与 `app/vjepa_droid/train.py` 一致）：
  `h_all = LayerNorm(encoder(each frame))`；`pred = predictor(LN(h)[:, :T-1], actions, states)`；
  `loss = mean(|LN(pred) - h_all[:, 256:]|)`（L1，`loss_exp=1`，reduce 全部元素）。数值写入
  `loss_l1`（shape [1]）。

### ops（算子单测，`data/golden/ops/<case>/`）
每个 case 一个目录，`index.json` 为期望输出，`inputs.json` 为算例输入：
`ops/rope_basic`、`ops/rope_dup`、`ops/rope_3d`、`ops/rope_action`、`ops/sdpa_bool`、
`ops/conv3d`、`ops/ln`、`ops/gelu`、`ops/mlp`。详见 `tests/test_ops.cpp` 读取的输入名：
- rope_basic：`x` [B,H,N,D], `pos` [N]（float32），输出 `y`。
- rope_dup：`x` [1,1,4,8], `pos` [4]；输出 `y`（验证 repeat bug）。
- rope_3d：`q` [1,2,N,60], `ids` [N] int32, `H`,`W`,`grid_size` 存 meta；输出 `y`（3D RoPE，
  带 AC 式 h/w 缩放 `grid_size/H`，`scale_hw=true` 存 meta）。
- rope_action：`q` [1,2,T*1,64], `T` 存 meta；输出 `y`（AC action token 的 1D 时间 RoPE）。
- sdpa_bool：`q`,`k`,`v` [1,3,7,8], `mask` [7,7] int32(0/1)，输出 `y`。
- conv3d：`x` [1,3,4,32,32], `weight` [8,3,2,16,16], `bias` [8]；输出 `y`。
- ln：`x` [2,5,16], `weight` [16], `bias` [16]；eps=1e-6 存 meta；输出 `y`。
- gelu：`x` [3,7,16]；输出 `y`（exact erf）。
- mlp：`x` [2,4,32], `fc1.weight` [64,32], `fc1.bias` [64], `fc2.weight` [32,64],
  `fc2.bias` [32]；输出 `y`。

## 6. 数值/实现要点（必须逐条复刻）

1. **RoPE repeat bug**：`emb_sin = sin(freq).squeeze(-1).repeat(1,1,1,2)`，
   `emb_cos` 同理 → 频率按 `[f0..f9, f0..f9]` 复制（不是 repeat_interleave）。见
   `vjepa2/src/models/utils/modules.py:26-55`。
2. 旋转对：`y = pair(-y2, y1)`（相邻两维配对）。
3. head_dim=64：d/h/w 各 20 维（`int(2*((head_dim//3)//2))`），末 4 维不旋转。
4. 编码器位置：`d = ids // (H*W)`，`h = (ids % (H*W)) // W`，`w = ids % W`。
   **编码器 RoPEAttention 不对 h/w 做 `grid_size/H` 缩放**（`RoPEAttention.separate_positions`
   直接返回原始 patch 坐标；输入分辨率与模型 img_size 不同时也如此）。
   `h *= grid_size/H`、`w *= grid_size/W` 只出现在 `ACRoPEAttention.separate_positions`，
   而 AC 的 grid_size 与 H 都由模型配置决定（16/16=1），等价于不缩放。
   AC action token 位置 = `arange(T)`，只旋转前 20 维，其余保留。
5. SDPA：bool mask，**True=可见**；`F.scaled_dot_product_attention` 默认 scale=1/sqrt(head_dim)。
6. patch 展平 `(d,h,w)`：Conv3d 输出 `[B,D,T',H',W']` → `.flatten(2).transpose(1,2)`。
7. GELU exact（`at::gelu(x,"none")`）；LayerNorm eps=1e-6；无 dropout/drop_path（eval）。
8. 权重加载后不得再 `_rescale_blocks()`。
9. `use_silu=false` 的模型用 MLP（GELU）；本任务不实现 SwiGLU 配置。
10. 编码器 mask 语义：若给 `mask_ctx`，编码器先按索引 gather token（`apply_masks`），
    注意力**不做** token 间屏蔽（双向），RoPE 位置用被保留 token 的全局 id。
11. 预训练 predictor：mask token 取 `mask_tokens[mask_index]`，repeat N 次后按 `mask_tgt`
    gather，与 context 拼接后按全局 id **排序**再送 block（block 的双向注意力 + RoPE 位置），
    输出按 reverse argsort 还原为 `mask_tgt` 顺序，最后 `predictor_proj`。
12. AC 因果 mask：`build_action_block_causal_attention_mask(T_full,H,W,add_tokens=2)`，
    `N_T=2+H*W`，frame t 可见 frame ≤ t 的所有 token；取 `[:N,:N]`（N=T*(2+H*W)）。
    SDPA 的 bool mask True=可见。
13. AC 单帧编码：`[B,3,1,H,W]` → 沿 T 复制 2 次 → 编码 → `[B,HW,D]`（每帧）。
14. 归一化：`F.layer_norm(x,(D,))` 无 weight/bias，eps 用 PyTorch 默认 1e-5。
15. bf16：权重与输入 cast bf16 后前向；parity 阈值放宽（§4）。

## 7. 文件所有权（并行写作用域）

| 范围 | Owner |
|---|---|
| `include/vjepa2/**`, `src/{common,json,weight_loader,golden,tensor_utils,nn,runtime}.cpp`, `src/model/{rope3d,attention,ac_attention,block,ac_block,patch_embed,encoder}.cpp`, `src/main_encode.cpp`, `CMakeLists.txt`, `tools/vjepa2_ref.py`, `docs/SPEC.md`, `tests/test_ops.cpp` | Lead |
| `tools/export_weights.py`, `tools/verify_weights.py` | weights-tool |
| `tools/export_golden.py`, `tools/prepare_samples.py` | golden-tool |
| `src/model/predictor.cpp`, `src/main_predict.cpp` | predictor-impl |
| `src/model/ac_predictor.cpp`, `src/model/ac_model.cpp`, `src/main_ac.cpp`, `src/io/npz.cpp`, `src/io/video.cpp` | ac-impl |
| `tests/run_all.sh`, `results/**`, `README.md` | verifier |

任何跨范围修改先在 Team 任务板/消息里说明。

## 8. 构建与冒烟

```bash
TORCHROOT=/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/lib/python3.10/site-packages/torch
cmake -S . -B build -DCMAKE_PREFIX_PATH=$TORCHROOT -DCMAKE_BUILD_TYPE=Release
cmake --build build -j16
LD_LIBRARY_PATH=$TORCHROOT/lib ./build/vjepa2_encode --weights data/weights/vitl.bin \
  --inputs-from data/golden/enc_vitl_256 --compare data/golden/enc_vitl_256
```

## 9. 已知事实（来自参考代码，供实现者核对）

- hub 构建：`vit_large/vit_huge/vit_giant_xformers` + `use_rope=True, use_sdpa=True,
  use_SiLU=False, wide_SiLU=True, uniform_power=False, num_frames=64, img_size=256`。
- 预训练 predictor：`depth=12, num_heads=12, predictor_embed_dim=384, num_mask_tokens=10,
  use_mask_tokens=True, use_rope=True, out_embed_dim=embed_dim`。
- AC predictor：`depth=24, num_heads=16, predictor_embed_dim=1024, mlp_ratio=4,
  is_frame_causal=True, use_rope=True, action_embed_dim=7`。
- AC ckpt 顶层键 `encoder` / `predictor`；pretrain ckpt 顶层键 `target_encoder` / `predictor`。
- `notebooks/franka_example_traj.npz` 实际只有 **2 帧**（`observations` [1,2,256,256,3] uint8，
  `states` [1,2,7] float32），不是任务文档写的 8 帧；报告中注明。8 帧用例用该 2 帧确定性平铺。
- 预处理（AC）：uint8 帧 → `(px - 255*mean)/(255*std)`，mean/std 为 ImageNet，
  输出 `[B,3,T,H,W]`；无 resize/flip（crop=256 输入即 256）。
- 动作构造：`poses_to_diff(prev, next)` = Δxyz、Δ欧拉角(xyz, rad, 旋转矩阵差再转欧拉)、Δgripper。
  仅用于从 `.npz` 生成动作；对拍时动作由金标准 dump，C++ 直接读取。
