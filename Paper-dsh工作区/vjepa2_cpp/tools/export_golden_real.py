#!/usr/bin/env python3
"""Generate *real-weight* goldens from the official ViT-L checkpoint.

The checkpoint ``data/weights/_ckpt/vitl.pt`` was downloaded from the official
Meta HuggingFace repository (``facebook/vjepa2-vitl-fpc64-256``,
``original/model.pth``, sha256 5346856e...) and exported to
``data/weights/vitl_real.bin|json`` by ``tools/export_weights.py --ckpt``.

This script loads that manifest into the *official* PyTorch modules (strict
streaming assign, same code path as the random-init goldens) and dumps two
golden runs:

  * ``enc_vitl_real``  -- ViT-L target encoder (EMA), 16f/256^2, per-layer
  * ``pred_vitl_real`` -- pretraining predictor, 50/50 context/target masks

Both are then compared against the C++ implementation, giving a real
(official pretrained weights) parity check in addition to the random-init one.

Run with the memory guard:

    tools/heavy_run.sh -- .setup/venv/bin/python tools/export_golden_real.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import torch
from torch.nn import functional as F

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import export_golden as E  # noqa: E402
import vjepa2_ref as R  # noqa: E402

WEIGHTS = ROOT / "data" / "weights"
REAL_BIN = WEIGHTS / "vitl_real.bin"
REAL_JSON = WEIGHTS / "vitl_real.json"


def main() -> int:
    if not REAL_BIN.exists():
        raise SystemExit(f"missing {REAL_BIN}; run tools/export_weights.py --model vitl --ckpt ... --out data/weights/vitl_real")
    meta = json.loads(REAL_JSON.read_text(encoding="utf-8"))["meta"]
    ckpt_sha = meta.get("ckpt_sha256", "")

    enc = R.build_encoder("vitl")
    pred = R.build_predictor("vitl")
    models = {"target_encoder": enc, "predictor": pred}
    stats = R.assign_manifest(models, REAL_BIN, REAL_JSON, strict=True)
    print(f"[real] assign_manifest: loaded={stats['loaded']} skipped={stats['skipped']} "
          f"extra_in_manifest={stats['extra_in_manifest']}")
    assert stats["skipped"] == 0

    cfg = {"encoder": R.encoder_config("vitl"), "predictor": R.predictor_config("vitl")}
    info = {
        "weights_mode": "manifest",
        "weights_kind": "pretrain",
        "source": "official ViT-L checkpoint (target_encoder EMA + predictor)",
        "ckpt_sha256": ckpt_sha,
        "keys_loaded": int(stats["loaded"]),
        "keys_expected": int(stats["loaded"]),
        "real_weights": True,
    }
    bundle = E.Bundle("vitl", "vitl_real", models, info, cfg)

    # ---- enc_vitl_real -----------------------------------------------------
    clip = R.randn([1, 3, 16, 256, 256], seed=2001)
    run = E.run_encode(
        bundle, "enc_vitl_real", clip, layers=True,
        meta_extra={
            "seed": 2001, "tokens": 2048, "dump_layers": True,
            "note": "real official ViT-L target_encoder (EMA) weights; C++ loads data/weights/vitl_real.bin",
        },
    )
    print("[real] enc_vitl_real:", run.save())

    # ---- pred_vitl_real ----------------------------------------------------
    clip2 = R.randn([2, 3, 16, 256, 256], seed=2002)
    N = (clip2.shape[2] // 2) * (clip2.shape[3] // 16) * (clip2.shape[4] // 16)
    half = N // 2
    B = clip2.shape[0]
    mask_ctx = torch.arange(0, half, dtype=torch.int64).unsqueeze(0).repeat(B, 1).contiguous()
    mask_tgt = torch.arange(half, N, dtype=torch.int64).unsqueeze(0).repeat(B, 1).contiguous()
    mask_index = torch.tensor([1], dtype=torch.int32)

    run2 = E.GoldenRun(
        "pred_vitl_real", kind="predict", weights="vitl_real.bin",
        config=cfg,
        meta_extra=dict(
            info, seed=2002, N=N, N_ctx=half, N_tgt=N - half, mask_index=1,
            mask_desc="mask_ctx=arange(N/2), mask_tgt=arange(N/2,N), 50/50 monotonic",
            x_ctx_note="x_ctx = target_encoder(clip, masks=[mask_ctx]) with real weights, not normalized",
        ),
    )
    with E._no_grad():
        x_ctx = E.encoder_forward(enc, clip2, masks=[mask_ctx])
        collect: dict = {}
        out = E.predictor_forward(pred, x_ctx, mask_ctx, mask_tgt, mask_index=1, collect=collect)
        ref = pred(x_ctx, [mask_ctx], [mask_tgt], mask_index=1)
    delta = float((out - ref).abs().max().item())
    if delta > 1e-6:
        raise AssertionError(f"pred_vitl_real: hooked predictor differs from official forward: {delta}")
    run2.add_input("clip", clip2)
    run2.add_input("x_ctx", x_ctx)
    run2.add_input("mask_ctx", mask_ctx)
    run2.add_input("mask_tgt", mask_tgt)
    run2.add_input("mask_index", mask_index)
    for k in ["pred.predictor_embed"] + [f"pred.block.{i:02d}" for i in range(len(pred.predictor_blocks))] \
            + ["pred.norm", "pred.proj"]:
        run2.add_output(k, collect[k])
    run2.add_output("out", out)
    print("[real] pred_vitl_real:", run2.save())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
