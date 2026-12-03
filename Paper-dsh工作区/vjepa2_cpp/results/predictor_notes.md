# V-JEPA 2 预训练 Predictor（C++/LibTorch）实现与对拍报告

任务：task-3（owner: predictor-impl）。本报告记录 `Predictor` 前向、`vjepa2_predict` CLI 的实现，
以及与官方 PyTorch（`vjepa2/src/models/predictor.py`，commit 204698b）的逐层对拍结果。

> 环境事实：本机无 NVIDIA GPU、无官方权重下载渠道（`download.pytorch.org` / `dl.fbaipublicfiles.com`
> 不通）。数值验证采用**官方 PyTorch 代码 + 随机初始化权重**导出 manifest，再由官方模块前向生成金标准，
> C++ 端加载同一份 manifest 前向对拍。真实 `.pt` 权重路径代码同样支持（`export_weights.py --ckpt`），
> 但本机无法实测。

## 1. 交付文件

| 文件 | 内容 |
|---|---|
| `src/model/predictor.cpp` | `PredictorConfig`（from_json/to_json）、`Predictor::load`、`Predictor::forward` |
| `src/main_predict.cpp` | `vjepa2_predict` CLI（SPEC §4） |
| `tools/smoke_predictor.py` | 小模型自测 + 官方 `pred_vitl` bf16 追加校验（`--big-bf16`） |
| `results/predictor_notes.md` | 本报告 |

未修改任何头文件 / CMakeLists / 其他 teammate 文件。

## 2. 实现要点（逐行对照 predictor.py）

1. `x = predictor_embed(x_ctx)`，RoPE 模型**不加**位置编码（忽略 ckpt 中可能存在的
   `predictor_pos_embed`，会打一行 note）。
2. mask token：`mask_tokens[mask_index % num_mask_tokens]`（Python 负数取模语义），
   按参考实现先 `repeat(B, num_patches, 1)` 再按 `mask_tgt` gather；C++ 用等价的
   broadcast 到 `[B, N_tgt, P]`（P>0 时 gather 在 id 轴为恒等），并**显式校验**
   `mask_tgt` 全部落在 `[0, num_patches)`（`num_patches=(num_frames/tubelet)*grid²`，
   与参考实现越界会报错的行为一致）。
3. `cat([ctx, pred_tokens], 1)`，`masks = cat([mask_ctx, mask_tgt], 1)`；
   `argsort = torch.argsort(masks, dim=1)`（默认非 stable，与 Python 侧同一 libtorch 2.8.0，
   行为一致）→ `masks_sorted`、`x_sorted` 用 gather 复制 `torch.stack([...])` 的语义。
4. 每个 `Block::forward(x_sorted, masks_sorted, T, G, G)`：参考实现调用 `blk(x, mask=masks)`
   时 `T/H_patches/W_patches` 均为 `None`，RoPEAttention 的 `separate_positions` 使用**模型
   自身 grid_size**（`tokens_per_frame=grid², tokens_per_row=grid`）。C++ 传 `H=W=cfg.grid_size()`
   精确复刻（`scale_hw=false`，编码器/预训练 predictor 均不做 `grid_size/H` 缩放）。
   RoPE 位置用**排序后的全局 token ids**。
5. `predictor_norm` → `argsort(argsort)` 反排序（gather）→ 取 `[:, N_ctx:]`（即 target 的原始
   `mask_tgt` 顺序）→ `predictor_proj`。
6. 激活回调（名字/时机与 golden-tool 冻结语义一致）：
   `pred.predictor_embed`（embed 后、拼 mask token 前）、`pred.block.NN`（排序顺序）、
   `pred.norm`（排序顺序）、`pred.proj`（**反排序并截取 target 后、proj 之前**）。“out” 由 CLI 补充。
7. `load(prefix)`：`predictor_embed`、`mask_tokens.0..9`、`predictor_blocks.N.{norm1,norm2,attn.qkv,attn.proj,mlp.fc1,mlp.fc2}`、
   `predictor_norm`、`predictor_proj`；缺失键直接报错（`Linear/LayerNorm::load` 与 mask token 显式检查），
   并校验 `predictor_embed`/`predictor_proj` 形状与 config 一致。全部复用现有 `nn.h`/`block.h` 原语，
   权重加载后不再 `_rescale_blocks()`（SPEC §6.8）。

### CLI（`vjepa2_predict`）

```
--weights W.bin [--weights-json J] [--prefix P]
(--inputs-from GOLDEN_DIR | --input x_ctx.bin --input-shape B,N,D
   --mask-ctx f --mask-ctx-shape B,N --mask-tgt f --mask-tgt-shape B,K [--mask-index 1])
[--dtype fp32|bf16] [--device cpu|cuda] [--dump DIR] [--compare GOLDEN_DIR]
[--dump-layers] [--atol X] [--min-cos X] [--parity-json FILE]
```

- `--inputs-from`：按**名字**读取 `x_ctx / mask_ctx / mask_tgt / mask_index`（`clip` 等其它输入忽略，
  不断言输入集合大小）；golden 无 `mask_index` 时用默认 1。
- `--prefix`：SPEC §4 写的默认是 `kind=="pretrain" ? "target_encoder" : ""`，但预训练 ckpt 中
  predictor 的权重实际位于 `predictor.` 顶层前缀（`target_encoder.` 是 context encoder，其输出即
  `x_ctx`，本 CLI 不需要加载）。因此实现为：先按请求的 prefix 探测
  `<prefix>.predictor_embed.weight`，不存在则自动回退 `predictor`（再退
  `target_encoder.predictor` / `encoder.predictor` / 根前缀），并打印一行 note。实测默认运行输出
  `note: prefix 'target_encoder' has no predictor weights; using 'predictor'`；显式
  `--prefix predictor` 无 note。
- 输入输出均以 CPU float32 dump；`--dtype bf16` 时权重与激活 bf16，dump/compare 前 cast 回 fp32。
- `--compare`：若 golden 含 `out` 之外的张量则自动开启逐层捕获；阈值 fp32
  `1e-5 / 0.99999`、bf16 `1e-2 / 0.999`（可 `--atol/--min-cos` 覆盖）。
- 退出码：`0` 成功且 parity 通过、`1` 运行错误、`2` parity 超阈值。

## 3. 对拍结果

### 3.1 官方金标准 `data/golden/pred_vitl`（ViT-L，fp32）—— 逐层 bit-exact

命令（在 `vjepa2_cpp/` 下，build 目录已用 pip wheel LibTorch 配置）：

```bash
./build/vjepa2_predict --weights data/weights/vitl.bin \
    --inputs-from data/golden/pred_vitl --compare data/golden/pred_vitl \
    --dump-layers --dump data/out/pred_vitl
```

权重：`data/weights/vitl.bin(+.json)`（random-init seed 0，kind=pretrain，452 keys，manifest 严格载入
`keys_loaded=452/keys_expected=452`）。输入：`x_ctx [2,1024,1024]`（target_encoder 对 context token 的输出，
未归一化）、`mask_ctx=arange(0,1024)`、`mask_tgt=arange(1024,2048)`、`mask_index=1`；predictor 12 层 /
384-d / 12 heads / 10 mask tokens；输出 `out [2,1024,1024]`。

| tensor | shape | max&#124;d&#124; | mean&#124;d&#124; | cos |
|---|---|---|---|---|
| pred.predictor_embed | [2,1024,384] | 0.000e+00 | 0.000e+00 | 1.0000000000 |
| pred.block.00 … pred.block.11 | [2,2048,384] | 0.000e+00 | 0.000e+00 | 1.0000000000 |
| pred.norm | [2,2048,384] | 0.000e+00 | 0.000e+00 | 1.0000000000 |
| pred.proj | [2,1024,384] | 0.000e+00 | 0.000e+00 | 1.0000000000 |
| out | [2,1024,1024] | 0.000e+00 | 0.000e+00 | 1.0000000000 |

`parity: 16 tensors, 0 failed, atol=1e-05 min_cos=0.99999`，退出码 0，wall time ≈ **2.9 s**（CPU）。
`--parity-json` 亦为 `ok=true`，16 行 max_abs 全 0、min cos = 1.0。
独立 numpy 复核 `data/out/pred_vitl`（不经 C++ compare）：16 个张量形状全部一致，worst max&#124;d&#124;=0。
即：含 argsort 排序、mask-token gather、排序后全局 ids 的 RoPE、反排序取 target、proj 在内的
整条链路与官方 PyTorch **逐层 bit-exact（max&#124;Δ&#124;=0）**。

### 3.2 官方金标准的 bf16 说明（重要）

`--dtype bf16 --compare data/golden/pred_vitl`（golden 是 fp32）会得到 max&#124;d&#124;≈1e-1、
cos≈0.99993，**超过 SPEC 的 bf16 阈值 1e-2**。这不是实现错误，而是“bf16 结果 vs fp32 参考”的
必然量化差：golden 张量 rms≈1、maxabs≈4.85，bf16 在 1.0/4.85 附近的 ulp 分别约
7.8e-3/3.1e-2，经 12 层累加达到 1e-1 量级。SPEC 的 bf16 阈值针对 **bf16 金标准**（如
`enc_vitl_bf16`），而 golden-tool 没有生成 `pred_vitl_bf16`。

为给出正确口径，`tools/smoke_predictor.py --big-bf16` 用**官方 12 层 predictor 以 bf16 重跑**
（同一 `vitl.bin` manifest、同一 `x_ctx` cast bf16）与 C++ bf16 输出逐层对比：

| 口径 | max&#124;d&#124; | cos |
|---|---|---|
| C++ bf16 vs **官方 bf16**（16 tensors） | **0.000e+00** | 1.0000000000 |
| C++ bf16 vs 官方 fp32 golden（参考） | pred.norm 1.031e-01；out 2.743e-02；pred.proj 7.139e-02 | 0.999945 / 0.999926 / 0.999930 |

结论：**bf16 与官方 bf16 前向同样逐层 bit-exact**；与 fp32 golden 的差异纯属 bf16 表示精度。
建议 verifier 对 predictor 只跑 fp32 官方 golden；若要 bf16 门禁，需 golden 侧补 bf16 版
predictor 金标准（当前不存在）。

### 3.3 小模型 smoke（`tools/smoke_predictor.py`）

构造（`tools/vjepa2_ref.py` 官方模块）：
encoder `VisionTransformer(img=64, patch=16, frames=4, tubelet=2, embed=64, depth=2, heads=4, rope)`；
predictor `VisionTransformerPredictor(img=64, patch=16, frames=4, tubelet=2, embed=64,
predictor_embed_dim=48, out_embed_dim=64, depth=2, heads=4, num_mask_tokens=10, rope)`。
选 `predictor_embed_dim=48`（head_dim=12 → d/h/w 各 4 维）：head_dim=8 时 3D RoPE 切片仅 2 维，
上游 `sin(freq).squeeze(-1).repeat(1,1,1,2)` 的已知 quirk 在 PyTorch 侧本身就会报错，不属于本移植问题。
smoke 把 10 个 mask token 设为**非零**（参考实现 `zero_init_mask_tokens=True` 时全为 0，
会让 `mask_index` 失去可测性），权重导出后 C++ 与官方用同一份。

流程：导出 `data/weights/smoke_pred.{bin,json}`（kind=pretrain）→ `assign_manifest` 严格载回**全新**官方模块 →
官方前向 + 逐层 hook dump `data/golden/smoke_pred_{fp32,bf16}` 与
`data/golden/smoke_pred_shuffled_{fp32,bf16}`（每个 run 含 clip / x_ctx / mask_ctx / mask_tgt / mask_index 输入，
以及 pred.predictor_embed / pred.block.00-01 / pred.norm / pred.proj / out 输出）→ C++ `--inputs-from --compare --dump`。

两个 mask 用例：
- **default**：`mask_ctx=arange(0,16)`、`mask_tgt=arange(16,32)`（单调，与官方 pred_vitl 结构相同）；
- **shuffled**：每行独立随机不重复划分 `randperm(32)`（target 顺序随机、非单调），`mask_index=3`，
  用于真正覆盖 argsort/排序 gather/反排序取 target/mask token 选择（官方 pred_vitl 是单调 50/50，
  不覆盖排序语义）。

全部 4 个 golden run 逐层 max&#124;Δ&#124;=0、cos=1.0：

| run | dtype | 阈值 | worst max&#124;d&#124; | cos |
|---|---|---|---|---|
| smoke_pred_fp32（default） | fp32 | 1e-5 / 0.99999 | 0.000e+00 | 1.0000000000 |
| smoke_pred_bf16（default） | bf16 | 1e-2 / 0.999 | 0.000e+00 | 1.0000000000 |
| smoke_pred_shuffled_fp32 | fp32 | 1e-5 / 0.99999 | 0.000e+00 | 1.0000000000 |
| smoke_pred_shuffled_bf16 | bf16 | 1e-2 / 0.999 | 0.000e+00 | 1.0000000000 |

smoke 共 **25/25** 项检查通过（含 `--big-bf16`）：

```bash
# 依赖：先 cmake --build build
/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/bin/python tools/smoke_predictor.py --big-bf16
# 输出末行：25/25 checks passed
```

覆盖项：manifest 键完整性/无 pos_embed；4 个 golden run 的 `--inputs-from --compare` 退出码 0；
`--dump` 回读（名字/形状一致 + 独立 numpy max&#124;Δ&#124;）；显式
`--input/--mask-ctx/--mask-tgt/--mask-index` 模式与 golden 模式结果一致；`--help`=0；
缺 `--weights`=1；`--min-cos 2.0` 超阈值=2；`--mask-index 3` 覆盖 golden 的 1（输出变化）=2；
显式阈值=0；以及 pred_vitl 官方 bf16 对比。

## 4. CLI 行为实测（官方 pred_vitl）

| 场景 | 命令要点 | 退出码 |
|---|---|---|
| 默认（`--inputs-from --compare`） | prefix 自动回退到 `predictor`（打印 note） | 0 |
| 只 `--compare`（无 `--dump-layers`） | 自动捕获 16 个张量 | 0 |
| 显式 `--prefix predictor` | 无 note | 0 |
| 显式 `--weights-json data/weights/vitl.json` | — | 0 |
| `--dump DIR` | 12 层逐层 dump，Python/numpy 可读回 | 0 |
| `--mask-index 3` + golden（golden mask_index=1，显式覆盖） | 小模型上输出改变 → parity 失败 | 2 |
| `--min-cos 2.0` | 人为超阈值 | 2 |
| `--inputs-from 不存在的目录` | 运行错误 | 1 |
| 无输入参数 | 运行错误 | 1 |
| `--dtype fp64` | 运行错误 | 1 |
| `--weights` 不存在 | 运行错误 | 1 |

注：在 `--inputs-from` 模式下，`mask_index` 默认取 golden 里的值（官方 golden 为 1；
显式 `--mask-index` 优先）。另外本项目的 random-init 官方 predictor 因
`zero_init_mask_tokens=True` 的 10 个 mask token 全为 0，`mask_index` 对官方 `pred_vitl`
数值无影响——该语义由 smoke（非零 mask tokens）和 `--mask-index` 覆盖测试保证。

## 5. 已知限制 / 遗留问题

- 无（本任务范围内）。逐层 parity、CLI、dump 回读均通过。
- 仅支持 `use_rope=true`、方形 `img_size`（V-JEPA 2 全部变体如此）、单个 context mask 组
  （接口 `forward(x_ctx, mask_ctx, mask_tgt, ...)` 与官方 golden 的单组用法一致；
  官方 predictor 支持多组 masks 的批量拼接，本移植未暴露该入口，预训练推理用不到）。
- `--device cuda` 代码路径存在但本机无 GPU，**未实测**（SPEC 要求报告中注明）。
- 真实官方 `.pt` 权重路径未实测（本机下载不通）；`Predictor::load` 的键名与清洗后的
  ckpt 键完全一致（`predictor.*`），官方 ckpt 可直接用 `export_weights.py --ckpt` 导出后运行。
- bf16 大模型对比需要 bf16 金标准；golden-tool 当前只提供 fp32 `pred_vitl`。已用
  “官方 bf16 前向 vs C++ bf16” 直接验证为 bit-exact（§3.2），如需正式门禁建议 golden 侧补
  `pred_vitl_bf16`。
