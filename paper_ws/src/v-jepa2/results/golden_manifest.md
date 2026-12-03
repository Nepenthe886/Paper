# Golden 数据清单（data/golden）

本文件由 `tools/export_golden.py --manifest-md results/golden_manifest.md` 生成；
每个 run 一行摘要，后面是逐 tensor 清单。格式契约见 `docs/SPEC.md` §3/§5。

## 总览

| run | kind | weights | weights_mode | keys_loaded | inputs | outputs | 输出体积 |
|---|---|---|---|---|---|---|---|
| `ops/rope_basic` | ops | – | – | – | 2 | 1 | 0.0 MB |
| `ops/rope_dup` | ops | – | – | – | 2 | 1 | 0.0 MB |
| `ops/rope_3d` | ops | – | – | – | 2 | 1 | 0.0 MB |
| `ops/rope_action` | ops | – | – | – | 1 | 1 | 0.0 MB |
| `ops/sdpa_bool` | ops | – | – | – | 4 | 1 | 0.0 MB |
| `ops/conv3d` | ops | – | – | – | 3 | 1 | 0.1 MB |
| `ops/ln` | ops | – | – | – | 3 | 1 | 0.0 MB |
| `ops/gelu` | ops | – | – | – | 1 | 1 | 0.0 MB |
| `ops/mlp` | ops | – | – | – | 5 | 1 | 0.0 MB |
| `enc_vitl_256` | encode | `vitl.bin` | manifest | 452 | 1 | 27 | 239.1 MB |
| `enc_vitl_masked` | encode | `vitl.bin` | manifest | 452 | 2 | 1 | 16.8 MB |
| `enc_vitl_small_layers` | encode | `vitl.bin` | manifest | 452 | 1 | 27 | 14.9 MB |
| `enc_vitl_128in` | encode | `vitl.bin` | manifest | 452 | 1 | 27 | 14.9 MB |
| `pred_vitl` | predict | `vitl.bin` | manifest | 452 | 5 | 16 | 130.0 MB |
| `enc_vitl_bf16` | encode | `vitl.bin` | manifest | 452 | 1 | 1 | 21.0 MB |
| `enc_vitg_256` | encode | `vitg.bin` | manifest | 484 | 1 | 1 | 24.1 MB |
| `enc_vitg_64f_256` | encode | `vitg.bin` | manifest | 484 | 1 | 1 | 96.5 MB |
| `enc_vitg_384_16f` | encode | `vitg384.bin` | manifest | 484 | 1 | 1 | 54.3 MB |
| `ac_vitg` | ac | `ac_vitg.bin` | manifest | 784 | 3 | 6 | 51.0 MB |
| `ac_layers` | ac | `ac_vitg.bin` | manifest | 784 | 3 | 33 | 40.6 MB |

合计约 531.2 MB（仅输出；不含 inputs.bin 冗余）。

复现命令：

```bash
cd vjepa2_cpp
PY=/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/bin/python
$PY tools/prepare_samples.py            # data/samples + 预处理自检
$PY tools/export_golden.py             # 生成 data/golden/*（需 data/weights 已就绪）
$PY tools/export_golden.py --verify    # 重新载入权重复算，断言 max|Δ| < 1e-6
```

C++ 对拍（例）：

```bash
./build/vjepa2_encode --weights data/weights/vitl.bin --inputs-from data/golden/enc_vitl_256 \
    --compare data/golden/enc_vitl_256 --dump-layers
./build/vjepa2_predict --weights data/weights/vitl.bin --inputs-from data/golden/pred_vitl \
    --compare data/golden/pred_vitl --dump-layers
./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin --inputs-from data/golden/ac_vitg \
    --compare data/golden/ac_vitg
./build/vjepa2_ops_test --golden data/golden/ops
```

## `ops/rope_basic`

- kind: `ops`  weights: `None`
- config: `{"case": "rope_basic", "B": 2, "heads": 2, "N": 5, "D": 8}`

| inputs | shape | dtype |
|---|---|---|
| `x` | [2,2,5,8] | float32 |
| `pos` | [5] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `y` | [2,2,5,8] | float32 | 0.00 |

## `ops/rope_dup`

- kind: `ops`  weights: `None`
- config: `{"case": "rope_dup", "B": 1, "heads": 1, "N": 4, "D": 8, "note": "repeat-bug check: freq duplicated as [f0..f3,f0..f3]"}`

| inputs | shape | dtype |
|---|---|---|
| `x` | [1,1,4,8] | float32 |
| `pos` | [4] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `y` | [1,1,4,8] | float32 | 0.00 |

## `ops/rope_3d`

- kind: `ops`  weights: `None`
- config: `{"case": "rope_3d", "H": 3, "W": 2, "grid_size": 4, "N": 6, "head_dim": 60, "rot_dim": 20, "note": "h *= grid_size/H, w *= grid_size/W; ids -> (frame,h,w)"}`
- meta: `{"H": 3, "W": 2, "grid_size": 4}`

| inputs | shape | dtype |
|---|---|---|
| `q` | [1,2,6,60] | float32 |
| `ids` | [6] | int32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `y` | [1,2,6,60] | float32 | 0.00 |

## `ops/rope_action`

- kind: `ops`  weights: `None`
- config: `{"case": "rope_action", "T": 3, "heads": 2, "D": 64, "rot_dim": 20, "note": "AC action tokens: 1D temporal RoPE on first 20 dims"}`
- meta: `{"T": 3}`

| inputs | shape | dtype |
|---|---|---|
| `q` | [1,2,3,64] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `y` | [1,2,3,64] | float32 | 0.00 |

## `ops/sdpa_bool`

- kind: `ops`  weights: `None`
- config: `{"case": "sdpa_bool", "B": 1, "heads": 3, "N": 7, "D": 8, "note": "bool mask, True=visible, mask=tril(ones)"}`
- meta: `{"N": 7}`

| inputs | shape | dtype |
|---|---|---|
| `q` | [1,3,7,8] | float32 |
| `k` | [1,3,7,8] | float32 |
| `v` | [1,3,7,8] | float32 |
| `mask` | [7,7] | int32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `y` | [1,3,7,8] | float32 | 0.00 |

## `ops/conv3d`

- kind: `ops`  weights: `None`
- config: `{"case": "conv3d", "kernel": [2, 16, 16], "stride": [2, 16, 16], "note": "patch-embed Conv3d"}`
- meta: `{"kernel": [2, 16, 16], "stride": [2, 16, 16]}`

| inputs | shape | dtype |
|---|---|---|
| `x` | [1,3,4,32,32] | float32 |
| `weight` | [8,3,2,16,16] | float32 |
| `bias` | [8] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `y` | [1,8,2,2,2] | float32 | 0.00 |

## `ops/ln`

- kind: `ops`  weights: `None`
- config: `{"case": "ln", "eps": 1e-06}`
- meta: `{"eps": 1e-06}`

| inputs | shape | dtype |
|---|---|---|
| `x` | [2,5,16] | float32 |
| `weight` | [16] | float32 |
| `bias` | [16] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `y` | [2,5,16] | float32 | 0.00 |

## `ops/gelu`

- kind: `ops`  weights: `None`
- config: `{"case": "gelu", "approx": "none", "note": "exact erf GELU"}`

| inputs | shape | dtype |
|---|---|---|
| `x` | [3,7,16] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `y` | [3,7,16] | float32 | 0.00 |

## `ops/mlp`

- kind: `ops`  weights: `None`
- config: `{"case": "mlp", "in_features": 32, "hidden_features": 64, "out_features": 32, "note": "Linear-GELU-Linear, dropout=0"}`

| inputs | shape | dtype |
|---|---|---|
| `x` | [2,4,32] | float32 |
| `fc1.weight` | [64,32] | float32 |
| `fc1.bias` | [64] | float32 |
| `fc2.weight` | [32,64] | float32 |
| `fc2.bias` | [32] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `y` | [2,4,32] | float32 | 0.00 |

## `enc_vitl_256`

- kind: `encode`  weights: `vitl.bin`
- config: `{"img_size": 256, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "in_chans": 3, "embed_dim": 1024, "depth": 24, "num_heads": 16, "mlp_ratio": 4.0, "qkv_bias": true, "use_rope": true, "norm_eps": 1e-06}`
- meta: `{"seed": 1001, "tokens": 2048, "dump_layers": true, "weights_mode": "manifest", "weights_seed": 0, "weights_kind": "pretrain", "keys_loaded": 452, "keys_expected": 452, "extra_in_manifest": 0}`

| inputs | shape | dtype |
|---|---|---|
| `clip` | [1,3,16,256,256] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `tr.patch_embed` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.00` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.01` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.02` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.03` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.04` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.05` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.06` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.07` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.08` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.09` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.10` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.11` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.12` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.13` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.14` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.15` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.16` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.17` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.18` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.19` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.20` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.21` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.22` | [1,2048,1024] | float32 | 8.39 |
| `tr.block.23` | [1,2048,1024] | float32 | 8.39 |
| `tr.norm` | [1,2048,1024] | float32 | 8.39 |
| `out` | [1,2048,1024] | float32 | 8.39 |

## `enc_vitl_masked`

- kind: `encode`  weights: `vitl.bin`
- config: `{"img_size": 256, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "in_chans": 3, "embed_dim": 1024, "depth": 24, "num_heads": 16, "mlp_ratio": 4.0, "qkv_bias": true, "use_rope": true, "norm_eps": 1e-06}`
- meta: `{"weights_mode": "manifest", "weights_seed": 0, "weights_kind": "pretrain", "keys_loaded": 452, "keys_expected": 452, "extra_in_manifest": 0, "seed": 1002, "N": 1024, "K": 512, "mask_desc": "first K tokens, ascending (arange(K) per batch row)", "tokens": 512}`

| inputs | shape | dtype |
|---|---|---|
| `clip` | [2,3,8,256,256] | float32 |
| `mask_ctx` | [2,512] | int32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `out` | [2,512,1024] | float32 | 4.19 |

## `enc_vitl_small_layers`

- kind: `encode`  weights: `vitl.bin`
- config: `{"img_size": 256, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "in_chans": 3, "embed_dim": 1024, "depth": 24, "num_heads": 16, "mlp_ratio": 4.0, "qkv_bias": true, "use_rope": true, "norm_eps": 1e-06}`
- meta: `{"seed": 1003, "model_img_size": 256, "input_res": 128, "grid_size": 16, "tokens": 128, "note": "model built with img_size=256 (grid_size=16), input 128px. Official encoder RoPEAttention does NOT scale h/w by grid_size/H (only ACRoPEAttention does, and its factor is 16/16=1 here); positions are plain H_patches/W_patches based.", "dump_layers": true, "weights_mode": "manifest", "weights_seed": 0, "weights_kind": "pretrain", "keys_loaded": 452, "keys_expected": 452, "extra_in_manifest": 0}`

| inputs | shape | dtype |
|---|---|---|
| `clip` | [1,3,4,128,128] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `tr.patch_embed` | [1,128,1024] | float32 | 0.52 |
| `tr.block.00` | [1,128,1024] | float32 | 0.52 |
| `tr.block.01` | [1,128,1024] | float32 | 0.52 |
| `tr.block.02` | [1,128,1024] | float32 | 0.52 |
| `tr.block.03` | [1,128,1024] | float32 | 0.52 |
| `tr.block.04` | [1,128,1024] | float32 | 0.52 |
| `tr.block.05` | [1,128,1024] | float32 | 0.52 |
| `tr.block.06` | [1,128,1024] | float32 | 0.52 |
| `tr.block.07` | [1,128,1024] | float32 | 0.52 |
| `tr.block.08` | [1,128,1024] | float32 | 0.52 |
| `tr.block.09` | [1,128,1024] | float32 | 0.52 |
| `tr.block.10` | [1,128,1024] | float32 | 0.52 |
| `tr.block.11` | [1,128,1024] | float32 | 0.52 |
| `tr.block.12` | [1,128,1024] | float32 | 0.52 |
| `tr.block.13` | [1,128,1024] | float32 | 0.52 |
| `tr.block.14` | [1,128,1024] | float32 | 0.52 |
| `tr.block.15` | [1,128,1024] | float32 | 0.52 |
| `tr.block.16` | [1,128,1024] | float32 | 0.52 |
| `tr.block.17` | [1,128,1024] | float32 | 0.52 |
| `tr.block.18` | [1,128,1024] | float32 | 0.52 |
| `tr.block.19` | [1,128,1024] | float32 | 0.52 |
| `tr.block.20` | [1,128,1024] | float32 | 0.52 |
| `tr.block.21` | [1,128,1024] | float32 | 0.52 |
| `tr.block.22` | [1,128,1024] | float32 | 0.52 |
| `tr.block.23` | [1,128,1024] | float32 | 0.52 |
| `tr.norm` | [1,128,1024] | float32 | 0.52 |
| `out` | [1,128,1024] | float32 | 0.52 |

## `enc_vitl_128in`

- kind: `encode`  weights: `vitl.bin`
- config: `{"img_size": 256, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "in_chans": 3, "embed_dim": 1024, "depth": 24, "num_heads": 16, "mlp_ratio": 4.0, "qkv_bias": true, "use_rope": true, "norm_eps": 1e-06}`
- meta: `{"seed": 1004, "model_img_size": 256, "input_res": 128, "grid_size": 16, "tokens": 128, "note": "model built with img_size=256 (grid_size=16), input 128px. Official encoder RoPEAttention does NOT scale h/w by grid_size/H (only ACRoPEAttention does, and its factor is 16/16=1 here); positions are plain H_patches/W_patches based.", "dump_layers": true, "weights_mode": "manifest", "weights_seed": 0, "weights_kind": "pretrain", "keys_loaded": 452, "keys_expected": 452, "extra_in_manifest": 0}`

| inputs | shape | dtype |
|---|---|---|
| `clip` | [1,3,4,128,128] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `tr.patch_embed` | [1,128,1024] | float32 | 0.52 |
| `tr.block.00` | [1,128,1024] | float32 | 0.52 |
| `tr.block.01` | [1,128,1024] | float32 | 0.52 |
| `tr.block.02` | [1,128,1024] | float32 | 0.52 |
| `tr.block.03` | [1,128,1024] | float32 | 0.52 |
| `tr.block.04` | [1,128,1024] | float32 | 0.52 |
| `tr.block.05` | [1,128,1024] | float32 | 0.52 |
| `tr.block.06` | [1,128,1024] | float32 | 0.52 |
| `tr.block.07` | [1,128,1024] | float32 | 0.52 |
| `tr.block.08` | [1,128,1024] | float32 | 0.52 |
| `tr.block.09` | [1,128,1024] | float32 | 0.52 |
| `tr.block.10` | [1,128,1024] | float32 | 0.52 |
| `tr.block.11` | [1,128,1024] | float32 | 0.52 |
| `tr.block.12` | [1,128,1024] | float32 | 0.52 |
| `tr.block.13` | [1,128,1024] | float32 | 0.52 |
| `tr.block.14` | [1,128,1024] | float32 | 0.52 |
| `tr.block.15` | [1,128,1024] | float32 | 0.52 |
| `tr.block.16` | [1,128,1024] | float32 | 0.52 |
| `tr.block.17` | [1,128,1024] | float32 | 0.52 |
| `tr.block.18` | [1,128,1024] | float32 | 0.52 |
| `tr.block.19` | [1,128,1024] | float32 | 0.52 |
| `tr.block.20` | [1,128,1024] | float32 | 0.52 |
| `tr.block.21` | [1,128,1024] | float32 | 0.52 |
| `tr.block.22` | [1,128,1024] | float32 | 0.52 |
| `tr.block.23` | [1,128,1024] | float32 | 0.52 |
| `tr.norm` | [1,128,1024] | float32 | 0.52 |
| `out` | [1,128,1024] | float32 | 0.52 |

## `pred_vitl`

- kind: `predict`  weights: `vitl.bin`
- config: `{"encoder": {"img_size": 256, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "in_chans": 3, "embed_dim": 1024, "depth": 24, "num_heads": 16, "mlp_ratio": 4.0, "qkv_bias": true, "use_rope": true, "norm_eps": 1e-06}, "predictor": {"img_size": 256, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "embed_dim": 1024, "predictor_embed_dim": 384, "out_embed_dim": 1024, "depth": 12, "num_heads": 12, "mlp_ratio": 4.0, "qkv_bias": true, "use_rope": true, "num_mask_tokens": 10, "norm_eps": 1e-06}}`
- meta: `{"weights_mode": "manifest", "weights_seed": 0, "weights_kind": "pretrain", "keys_loaded": 452, "keys_expected": 452, "extra_in_manifest": 0, "seed": 1006, "N": 2048, "N_ctx": 1024, "N_tgt": 1024, "mask_desc": "mask_ctx=arange(N/2), mask_tgt=arange(N/2,N), 50/50 monotonic", "mask_index": 1, "x_ctx_note": "x_ctx = target_encoder(clip, masks=[mask_ctx]), not normalized"}`

| inputs | shape | dtype |
|---|---|---|
| `clip` | [2,3,16,256,256] | float32 |
| `x_ctx` | [2,1024,1024] | float32 |
| `mask_ctx` | [2,1024] | int32 |
| `mask_tgt` | [2,1024] | int32 |
| `mask_index` | [1] | int32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `pred.predictor_embed` | [2,1024,384] | float32 | 3.15 |
| `pred.block.00` | [2,2048,384] | float32 | 6.29 |
| `pred.block.01` | [2,2048,384] | float32 | 6.29 |
| `pred.block.02` | [2,2048,384] | float32 | 6.29 |
| `pred.block.03` | [2,2048,384] | float32 | 6.29 |
| `pred.block.04` | [2,2048,384] | float32 | 6.29 |
| `pred.block.05` | [2,2048,384] | float32 | 6.29 |
| `pred.block.06` | [2,2048,384] | float32 | 6.29 |
| `pred.block.07` | [2,2048,384] | float32 | 6.29 |
| `pred.block.08` | [2,2048,384] | float32 | 6.29 |
| `pred.block.09` | [2,2048,384] | float32 | 6.29 |
| `pred.block.10` | [2,2048,384] | float32 | 6.29 |
| `pred.block.11` | [2,2048,384] | float32 | 6.29 |
| `pred.norm` | [2,2048,384] | float32 | 6.29 |
| `pred.proj` | [2,1024,384] | float32 | 3.15 |
| `out` | [2,1024,1024] | float32 | 8.39 |

## `enc_vitl_bf16`

- kind: `encode`  weights: `vitl.bin`
- config: `{"img_size": 256, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "in_chans": 3, "embed_dim": 1024, "depth": 24, "num_heads": 16, "mlp_ratio": 4.0, "qkv_bias": true, "use_rope": true, "norm_eps": 1e-06}`
- meta: `{"weights_mode": "manifest", "weights_seed": 0, "weights_kind": "pretrain", "keys_loaded": 452, "keys_expected": 452, "extra_in_manifest": 0, "seed": 1001, "dtype": "bf16", "input_dtype": "bf16", "note": "weights and input cast to bfloat16, output dumped as float32; input tensor stored as float32 of the bf16 values"}`

| inputs | shape | dtype |
|---|---|---|
| `clip` | [1,3,16,256,256] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `out` | [1,2048,1024] | float32 | 8.39 |

## `enc_vitg_256`

- kind: `encode`  weights: `vitg.bin`
- config: `{"img_size": 256, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "in_chans": 3, "embed_dim": 1408, "depth": 40, "num_heads": 22, "mlp_ratio": 4.363636363636363, "qkv_bias": true, "use_rope": true, "norm_eps": 1e-06}`
- meta: `{"seed": 1005, "tokens": 2048, "dump_layers": false, "note": "layer dumps skipped for vitg to keep the golden volume small (out only); per-layer coverage is provided by the vitl runs", "weights_mode": "manifest", "weights_seed": 0, "weights_kind": "pretrain", "keys_loaded": 484, "keys_expected": 484, "extra_in_manifest": 160}`

| inputs | shape | dtype |
|---|---|---|
| `clip` | [1,3,16,256,256] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `out` | [1,2048,1408] | float32 | 11.53 |

## `enc_vitg_64f_256`

- kind: `encode`  weights: `vitg.bin`
- config: `{"img_size": 256, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "in_chans": 3, "embed_dim": 1408, "depth": 40, "num_heads": 22, "mlp_ratio": 4.363636363636363, "qkv_bias": true, "use_rope": true, "norm_eps": 1e-06}`
- meta: `{"seed": 1006, "clip_shape": [1, 3, 64, 256, 256], "N": 8192, "tokens": 8192, "dump_layers": false, "note": "64-frame stress case of the task test matrix; out only", "weights_mode": "manifest", "weights_seed": 0, "weights_kind": "pretrain", "keys_loaded": 484, "keys_expected": 484, "extra_in_manifest": 160}`

| inputs | shape | dtype |
|---|---|---|
| `clip` | [1,3,64,256,256] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `out` | [1,8192,1408] | float32 | 46.14 |

## `enc_vitg_384_16f`

- kind: `encode`  weights: `vitg384.bin`
- config: `{"img_size": 384, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "in_chans": 3, "embed_dim": 1408, "depth": 40, "num_heads": 22, "mlp_ratio": 4.363636363636363, "qkv_bias": true, "use_rope": true, "norm_eps": 1e-06}`
- meta: `{"seed": 1007, "clip_shape": [1, 3, 16, 384, 384], "N": 4608, "tokens": 4608, "model_img_size": 384, "input_res": 384, "dump_layers": false, "note": "vitg-384 weights (manifest), 16 frames at 384px; out only", "weights_mode": "manifest", "weights_seed": 0, "weights_kind": "pretrain", "keys_loaded": 484, "keys_expected": 484, "extra_in_manifest": 160}`

| inputs | shape | dtype |
|---|---|---|
| `clip` | [1,3,16,384,384] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `out` | [1,4608,1408] | float32 | 25.95 |

## `ac_vitg`

- kind: `ac`  weights: `ac_vitg.bin`
- config: `{"encoder": {"img_size": 256, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "in_chans": 3, "embed_dim": 1408, "depth": 40, "num_heads": 22, "mlp_ratio": 4.363636363636363, "qkv_bias": true, "use_rope": true, "norm_eps": 1e-06}, "predictor": {"img_size": 256, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "embed_dim": 1408, "predictor_embed_dim": 1024, "depth": 24, "num_heads": 16, "mlp_ratio": 4.0, "qkv_bias": true, "use_rope": true, "is_frame_causal": true, "action_dim": 7, "use_extrinsics": false, "norm_eps": 1e-06}}`
- meta: `{"weights_mode": "manifest", "weights_seed": 0, "weights_kind": "ac", "keys_loaded": 784, "keys_expected": 784, "extra_in_manifest": 0, "source": "notebooks/franka_example_traj.npz", "source_frames": 2, "tiling": "frame t uses source frame t % 2 (npz has only 2 frames)", "clip_shape": [1, 3, 8, 256, 256], "actions_shape": [1, 7, 7], "states_shape": [1, 7, 7], "actions_rule": "poses_to_diff(dxyz, deuler xyz rad, dgripper), numpy impl", "normalize_reps": true, "h_note": "h = per-frame encoder output (single frame repeated along T), NOT normalized", "loss_note": "mean(|LN(pred) - h_norm[:,HW:]|), L1, reduce all"}`

| inputs | shape | dtype |
|---|---|---|
| `clip` | [1,3,8,256,256] | float32 |
| `actions` | [1,7,7] | float32 |
| `states` | [1,7,7] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `h` | [1,2048,1408] | float32 | 11.53 |
| `h_norm` | [1,2048,1408] | float32 | 11.53 |
| `pred` | [1,1792,1408] | float32 | 10.09 |
| `pred_norm` | [1,1792,1408] | float32 | 10.09 |
| `loss_l1` | [1] | float32 | 0.00 |
| `pred_next` | [1,256,1408] | float32 | 1.44 |

## `ac_layers`

- kind: `ac`  weights: `ac_vitg.bin`
- config: `{"encoder": {"img_size": 256, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "in_chans": 3, "embed_dim": 1408, "depth": 40, "num_heads": 22, "mlp_ratio": 4.363636363636363, "qkv_bias": true, "use_rope": true, "norm_eps": 1e-06}, "predictor": {"img_size": 256, "patch_size": 16, "num_frames": 64, "tubelet_size": 2, "embed_dim": 1408, "predictor_embed_dim": 1024, "depth": 24, "num_heads": 16, "mlp_ratio": 4.0, "qkv_bias": true, "use_rope": true, "is_frame_causal": true, "action_dim": 7, "use_extrinsics": false, "norm_eps": 1e-06}}`
- meta: `{"weights_mode": "manifest", "weights_seed": 0, "weights_kind": "ac", "keys_loaded": 784, "keys_expected": 784, "extra_in_manifest": 0, "T": 2, "HW": 256, "input_res": 256, "note": "per-layer gate run: T=2 frames, 256px (grid 16, HW=256); predictor gets T-1=1 frame -> 516 tokens", "source": "notebooks/franka_example_traj.npz first 2 frames", "dump_layers": true}`

| inputs | shape | dtype |
|---|---|---|
| `clip` | [1,3,2,256,256] | float32 |
| `actions` | [1,1,7] | float32 |
| `states` | [1,1,7] | float32 |

| outputs | shape | dtype | MB |
|---|---|---|---|
| `h` | [1,512,1408] | float32 | 2.88 |
| `h_norm` | [1,512,1408] | float32 | 2.88 |
| `pred` | [1,256,1408] | float32 | 1.44 |
| `pred_norm` | [1,256,1408] | float32 | 1.44 |
| `loss_l1` | [1] | float32 | 0.00 |
| `pred_next` | [1,256,1408] | float32 | 1.44 |
| `ac.block.00` | [1,258,1024] | float32 | 1.06 |
| `ac.block.01` | [1,258,1024] | float32 | 1.06 |
| `ac.block.02` | [1,258,1024] | float32 | 1.06 |
| `ac.block.03` | [1,258,1024] | float32 | 1.06 |
| `ac.block.04` | [1,258,1024] | float32 | 1.06 |
| `ac.block.05` | [1,258,1024] | float32 | 1.06 |
| `ac.block.06` | [1,258,1024] | float32 | 1.06 |
| `ac.block.07` | [1,258,1024] | float32 | 1.06 |
| `ac.block.08` | [1,258,1024] | float32 | 1.06 |
| `ac.block.09` | [1,258,1024] | float32 | 1.06 |
| `ac.block.10` | [1,258,1024] | float32 | 1.06 |
| `ac.block.11` | [1,258,1024] | float32 | 1.06 |
| `ac.block.12` | [1,258,1024] | float32 | 1.06 |
| `ac.block.13` | [1,258,1024] | float32 | 1.06 |
| `ac.block.14` | [1,258,1024] | float32 | 1.06 |
| `ac.block.15` | [1,258,1024] | float32 | 1.06 |
| `ac.block.16` | [1,258,1024] | float32 | 1.06 |
| `ac.block.17` | [1,258,1024] | float32 | 1.06 |
| `ac.block.18` | [1,258,1024] | float32 | 1.06 |
| `ac.block.19` | [1,258,1024] | float32 | 1.06 |
| `ac.block.20` | [1,258,1024] | float32 | 1.06 |
| `ac.block.21` | [1,258,1024] | float32 | 1.06 |
| `ac.block.22` | [1,258,1024] | float32 | 1.06 |
| `ac.block.23` | [1,258,1024] | float32 | 1.06 |
| `ac.predictor_embed` | [1,258,1024] | float32 | 1.06 |
| `ac.norm` | [1,256,1024] | float32 | 1.05 |
| `ac.proj` | [1,256,1408] | float32 | 1.44 |


---

# 附录：生成环境、验证结果、确定性 seed 与已知偏差（手工补充）

> 上面的逐 run 清单由 `python tools/export_golden.py --manifest-md results/golden_manifest.md`
> 自动生成；本附录为手工补充，重新生成清单后需重新追加。

## 生成环境

- 参考实现：`/home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2`（commit `204698b`，只读），
  golden 直接调用官方 `src.models.vision_transformer` / `src.models.predictor` /
  `src.models.ac_predictor` 前向（不是复刻实现）。
- Python：`.setup/venv/bin/python`（torch 2.8.0+cpu，CPU fp32，无 GPU）。
- 权重：`data/weights/{vitl,vitg,vitg384,ac_vitg}.bin|.json`（官方 state_dict 清洗后的
  **random-init** manifest，seed=0，由 `tools/export_weights.py` 生成）。
  本机无外网，无法下载官方 `.pt`（`download.pytorch.org` / `dl.fbaipublicfiles.com` 不通），
  因此数值验证采用"官方 PyTorch 代码 + 随机初始化权重 + 金标准对拍"；真实权重路径代码同样支持
  （见 `docs/SPEC.md` §0）。
- 权重载入方式：**每一个 run** 都用 `tools/vjepa2_ref.assign_manifest`（流式逐 tensor、
  strict=True）把 manifest 严格载回参考模型，`weights_mode=manifest`、`keys_loaded` 见上表；
  缺失键/形状不符会直接报错（enc-only 载入时的 `predictor.*` 额外键被忽略）。
- 所有随机输入用 `torch.Generator` 固定 seed（不依赖全局 RNG）；模型 `eval()` + `no_grad()`。

## 验证结果（`python tools/export_golden.py --verify`）

- 全量 20 个 run 重新构建模型、**重新载入同一份 manifest 权重**并重算全部输出，
  与磁盘上的 golden 逐元素比较：**全部 max|Δ| < 1e-6（fp32），通过**。
- 共 150 个输出张量（含逐层），20 个 run 的 inputs.json/inputs.bin 也一并重读校验
  （名字/形状/dtype/数值一致）。
- `enc_vitl_256` / `enc_vitl_masked` / `pred_vitl` 另做了"手写前向循环 == 官方 `model(...)`"
  双跑一致性检查（max|Δ| = 0）。
- 生成耗时（CPU）：全量 20 run 的 export 约 4 分钟（不含 64 帧的额外 ~2 分钟），
  `--verify` 约 6 分钟；其中
  `enc_vitg_64f_256` export ~114s / verify ~160s，`enc_vitg_384_16f` export ~54s / verify ~49s。

## 确定性输入 seed

| run | 输入来源 / seed |
|---|---|
| `ops/rope_basic` | x seed 2001 |
| `ops/rope_dup` | x seed 2002 |
| `ops/rope_3d` | q seed 2003, ids=arange(6) |
| `ops/rope_action` | q seed 2004 |
| `ops/sdpa_bool` | q/k/v seed 2005/2006/2007, mask=tril(ones) |
| `ops/conv3d` | x seed 2006, weight seed 2007×0.02, bias seed 2008×0.02 |
| `ops/ln` | x seed 2009, weight 2010, bias 2011, eps=1e-6 |
| `ops/gelu` | x seed 2012 |
| `ops/mlp` | x 2013, fc1w 2014, fc1b 2015, fc2w 2016, fc2b 2017（各 ×0.02，x 除外） |
| `enc_vitl_256` | clip seed 1001, [1,3,16,256,256] |
| `enc_vitl_masked` | clip seed 1002, [2,3,8,256,256], mask_ctx=arange(512)[2,512] |
| `enc_vitl_small_layers` | clip seed 1003, [1,3,4,128,128] |
| `enc_vitl_128in` | clip seed 1004, [1,3,4,128,128] |
| `enc_vitl_bf16` | clip 同 1001（cast bf16） |
| `enc_vitg_256` | clip seed 1005, [1,3,16,256,256] |
| `enc_vitg_64f_256` | clip seed 1006, [1,3,64,256,256] |
| `enc_vitg_384_16f` | clip seed 1007, [1,3,16,384,384] |
| `pred_vitl` | clip seed 1006, [2,3,16,256,256], mask_ctx=arange(1024), mask_tgt=arange(1024,2048), mask_index=1 |
| `ac_vitg` | `notebooks/franka_example_traj.npz` 2 帧，确定性平铺 t%2 到 T=8（无随机） |
| `ac_layers` | 同上，取前 2 帧（T=2, 256px） |

## SKIP 与已知偏差

1. **SKIP：`enc_vitg_64f_384`（64 帧 × 384px，N=32·24·24=18432 token）未生成。**
   原因：CPU fp32 下 SDPA/注意力矩阵规模为 22 heads × 18432² × 4B ≈ **30 GB**，
   超出本机 22 GB RAM（时间也不可接受）。按 Lead 指示在测试矩阵中记为 SKIP；
   `enc_vitg_64f_256`（N=8192）与 `enc_vitg_384_16f`（N=4608）已覆盖大输入路径。
2. **franka 轨迹只有 2 帧**：`observations` [1,2,256,256,3] uint8、`states` [1,2,7] float32
   （任务文档写 8 帧是笔误）。`ac_vitg` 的 T=8 用确定性平铺规则 **帧 t ← 源帧 t % 2**
   构造，states 同规则；动作按 `poses_to_diff`（Δxyz、Δ欧拉角 xyz(rad)、Δgripper）用
   numpy 实现（等价 SciPy `Rotation.from_euler("xyz")`，以 SciPy 1.8.0 参考值自检，
   误差 < 2e-16）。各 run 的 meta 已注明。
3. `enc_vitg_256` / `enc_vitg_64f_256` / `enc_vitg_384_16f` **只 dump `out`**（逐层体积/耗时过大）；
   逐层覆盖由 vitl 的 `enc_vitl_256` / `enc_vitl_128in` / `enc_vitl_small_layers`
   （各 27 个 `tr.*`+`out` 输出）提供。
4. `ac_vitg` 主 run 只 dump out 级张量（h/h_norm/pred/pred_norm/loss_l1/pred_next），
   **AC 逐层在 `ac_layers`**（T=2、256px）里做：官方 AC predictor 的 `HW` 由构建时的
   `img_size` 决定（代码硬编码 `view(B,T,grid²,D)`），256px 与 `ac_vitg` 权重 meta 的
   `img_size=256` 一致，C++ 侧零特判（128px 会需要非默认 config，故未采用）。
5. **编码器 RoPE 不做 `grid_size/H` 缩放**（`RoPEAttention` 只做位置拆分；只有
   `ACRoPEAttention` 缩放，且 AC 的 grid/H=16/16=1）。`enc_vitl_128in` / `enc_vitl_small_layers`
   的输入是 128px 而模型按 `img_size=256` 构建，正是校验该路径；SPEC §6.4 已按此更正。
6. `pred_vitl` 的 inputs 在 SPEC §5 的 `x_ctx/mask_ctx/mask_tgt/mask_index` 之外**额外含
   `clip`**（C++ 可用 target_encoder 复算 x_ctx 并与 golden 对齐）；`x_ctx = encoder(clip,
   masks=[mask_ctx])` 未归一化；`mask_index` 为 int32 [1]、值 1；`pred.proj` 为 proj **之前**、
   已反排序到 target 顺序的 [2,1024,384]。
7. `enc_vitl_bf16`：权重与输入 cast bf16 后前向，输出以 fp32 dump；CPU bf16 的
   conv3d/linear/sdpa/layernorm 均实测可用（探针通过），未跳过。
8. `ops` 的 sdpa_bool 直接调用 `F.scaled_dot_product_attention(q,k,v,attn_mask=bool_mask)`，
   未手写 softmax；所有 ops 输出名统一 `y`，`H/W/grid_size/T/eps` 写在 `meta.config`。
9. `ac_vitg` 的 `h` 是**逐帧编码**（每帧 `[B,3,1,H,W]` 沿 T 复制 2 次 → encoder → `[B,HW,D]`）
   拼接，与官方 `notebooks/utils/world_model_wrapper.py::encode` 一致；`h` 未归一化，
   `h_norm = F.layer_norm(h,(D,))`（无 affine，eps=1e-5）；`loss_l1` 定义与
   `app/vjepa_droid/train.py` teacher-forcing 一致：`mean(|LN(pred) - h_norm[:,HW:]|)`，
   形状 [1]；`pred_next = pred` 的首帧。
10. `data/golden/` 里另有 `smoke_*` 目录为其他 teammate 的冒烟用例，不属于本清单。
    本清单 20 个 run 的逻辑体积：**输出 531.2 MB + 输入 172.1 MB = 703.3 MB**
    （`du -sh data/golden` 约 676 MiB，含 smoke 目录与目录开销）。
    `data/samples/` 由 `tools/prepare_samples.py` + export 生成（见 `data/samples/README.md`）。

---

## 附：真实官方权重 golden（2026-12-03 收尾新增，不逆生成自 export_golden.py）

生成器：`tools/export_golden_real.py`（官方 PyTorch 前向 + 官方 ViT-L 真实权重
`data/weights/vitl_real.bin`，严格 `assign_manifest` 452/452）。

| run | kind | weights | inputs | outputs | 输出体积 | 说明 |
|---|---|---|---|---|---|---|
| `enc_vitl_real` | encode | `vitl_real.bin` | 1 | 27 | 239.1 MB | ViT-L target_encoder(EMA)，clip [1,3,16,256,256]，逐层 |
| `pred_vitl_real` | predict | `vitl_real.bin` | 5 | 16 | 130.0 MB | 预训练 predictor，clip [2,3,16,256,256]，mask 50/50 |

对应 C++ 真实权重 parity：`enc_vitl_real` 27/27、`pred_vitl_real` 16/16，全部 max|Δ|=0
（`results/enc_vitl_real_parity.json` / `results/pred_vitl_real_parity.json`）。
