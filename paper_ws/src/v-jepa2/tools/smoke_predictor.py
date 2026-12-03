#!/usr/bin/env python3
"""Smoke test for the C++ *pretraining* predictor (src/model/predictor.cpp + main_predict).

Pipeline (mirrors .setup/smoke_enc.py, which the encoder used for bit-exact parity):
  1. build a small official PyTorch encoder + VisionTransformerPredictor
  2. export the weights to data/weights/smoke_pred.{bin,json} (kind="pretrain")
  3. strictly re-load the manifest into *fresh* modules (bit-identical weights)
  4. run the official predictor forward with per-layer hooks -> data/golden/smoke_pred_{fp32,bf16}
     (inputs: clip, x_ctx, mask_ctx, mask_tgt, mask_index)
  5. run ./build/vjepa2_predict --inputs-from ... --compare ... --dump ... and check
     exit code + max|d|/cos on every dumped tensor (fp32 threshold 1e-5, bf16 1e-2)
  6. extra CLI checks: --help (0), missing args (1), parity mismatch (2),
     explicit --input/--mask-ctx/--mask-tgt mode (same result as --inputs-from).

Usage (from vjepa2_cpp/, after `cmake --build build`):
    /home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/bin/python tools/smoke_predictor.py
    /home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/bin/python tools/smoke_predictor.py --big-bf16
        (adds the real ViT-L predictor bf16 cross-check against the official bf16 forward;
         needs data/weights/vitl.bin and data/golden/pred_vitl)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from functools import partial
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn

ROOT = Path(__file__).resolve().parents[1]          # .../vjepa2_cpp
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))
import vjepa2_ref as R  # noqa: E402  (inserts the official repo into sys.path)

from src.models.predictor import VisionTransformerPredictor  # noqa: E402
from src.models.vision_transformer import VisionTransformer  # noqa: E402

WEIGHTS = ROOT / "data" / "weights"
GOLDEN = ROOT / "data" / "golden"
OUT = ROOT / "data" / "out"
SAMPLES = OUT / "smoke_pred_samples"
CXX = ROOT / "build" / "vjepa2_predict"
TORCH_LIB = Path(torch.__file__).resolve().parent / "lib"

# Small but structurally complete model: 2x2 patch grid x 2 time steps = 32 tokens,
# 64-d encoder features -> 48-d predictor (head_dim=12 -> d/h/w RoPE dims=4),
# 2 layers / 4 heads, 10 mask tokens.
IMG, PATCH, FRAMES, TUBELET = 64, 16, 4, 2
ENC_DIM, PRED_DIM, DEPTH, HEADS = 64, 48, 2, 4
NUM_MASK_TOKENS = 10
B, N = 2, (FRAMES // TUBELET) * (IMG // PATCH) ** 2   # 2*16 = 32 tokens
N_CTX = N // 2                                        # 16
N_TGT = N - N_CTX                                     # 16

ENC_CFG = dict(img_size=IMG, patch_size=PATCH, num_frames=FRAMES, tubelet_size=TUBELET,
               in_chans=3, embed_dim=ENC_DIM, depth=DEPTH, num_heads=HEADS, mlp_ratio=4.0,
               qkv_bias=True, use_rope=True, norm_eps=1e-6)
PRED_CFG = dict(img_size=IMG, patch_size=PATCH, num_frames=FRAMES, tubelet_size=TUBELET,
                embed_dim=ENC_DIM, predictor_embed_dim=PRED_DIM, out_embed_dim=ENC_DIM,
                depth=DEPTH, num_heads=HEADS, mlp_ratio=4.0, qkv_bias=True, use_rope=True,
                num_mask_tokens=NUM_MASK_TOKENS, norm_eps=1e-6)

RESULTS: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""), flush=True)


def build_models(seed: int) -> dict[str, torch.nn.Module]:
    torch.manual_seed(seed)
    enc = VisionTransformer(
        img_size=(IMG, IMG), patch_size=PATCH, num_frames=FRAMES, tubelet_size=TUBELET,
        embed_dim=ENC_DIM, depth=DEPTH, num_heads=HEADS, mlp_ratio=4, qkv_bias=True,
        use_rope=True, norm_layer=partial(nn.LayerNorm, eps=1e-6)).eval()
    pred = VisionTransformerPredictor(
        img_size=(IMG, IMG), patch_size=PATCH, num_frames=FRAMES, tubelet_size=TUBELET,
        embed_dim=ENC_DIM, predictor_embed_dim=PRED_DIM, out_embed_dim=None, depth=DEPTH,
        num_heads=HEADS, mlp_ratio=4.0, qkv_bias=True, use_mask_tokens=True,
        num_mask_tokens=NUM_MASK_TOKENS, use_rope=True, uniform_power=False, use_sdpa=True,
        use_silu=False, wide_silu=True, norm_layer=partial(nn.LayerNorm, eps=1e-6)).eval()
    # The reference initialises all mask tokens to zero (`zero_init_mask_tokens=True`),
    # which would make mask_index irrelevant.  Give the 10 tokens distinct deterministic
    # values; they are exported to the manifest, so C++ runs with identical weights.
    with torch.no_grad():
        for i, mt in enumerate(pred.mask_tokens):
            g = torch.Generator()
            g.manual_seed(seed * 1000 + i)
            mt.copy_(torch.randn(mt.shape, generator=g) * 0.02)
    return {"target_encoder": enc, "predictor": pred}


def export_weights() -> tuple[Path, Path]:
    prefix = WEIGHTS / "smoke_pred"
    bin_path, json_path = R.export_model_weights(
        build_models(seed=42), prefix, "pretrain",
        encoder_cfg=ENC_CFG, predictor_cfg=PRED_CFG,
        meta_extra={"source": "random-init", "seed": 42, "name": "smoke_pred"})
    print(f"[weights] {bin_path} ({bin_path.stat().st_size} bytes)\n          {json_path}", flush=True)
    return bin_path, json_path


def write_golden(run_dir: Path, inputs: dict[str, tuple[np.ndarray, str]],
                 outputs: dict[str, torch.Tensor], dtype_name: str, extra_meta: dict) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    for p in run_dir.iterdir():
        if p.is_file():
            p.unlink()
    offset = 0
    inputs_meta: dict[str, dict] = {}
    with open(run_dir / "inputs.bin", "wb") as fh:
        for name, (arr, dt) in inputs.items():
            raw = np.ascontiguousarray(arr).tobytes()
            inputs_meta[name] = {"file": "inputs.bin", "offset": int(offset),
                                 "shape": [int(s) for s in arr.shape], "dtype": dt}
            fh.write(raw)
            offset += len(raw)
    tensors_meta: dict[str, dict] = {}
    for name, t in outputs.items():
        t = t.detach().to(torch.float32).cpu().contiguous()
        (run_dir / f"{name}.bin").write_bytes(t.numpy().tobytes())
        tensors_meta[name] = {"file": f"{name}.bin", "shape": list(t.shape), "dtype": "float32"}
    meta = {"kind": "predict",
            "weights": "smoke_pred.bin",
            "config": {"encoder": ENC_CFG, "predictor": PRED_CFG},
            "dtype": dtype_name,
            "argv": "tools/smoke_predictor.py"}
    meta.update(extra_meta)
    (run_dir / "index.json").write_text(
        json.dumps({"format": "vjepa2-golden-v1", "meta": meta, "tensors": tensors_meta}, indent=1))
    (run_dir / "inputs.json").write_text(
        json.dumps({"format": "vjepa2-inputs-v1", "tensors": inputs_meta}, indent=1))


def default_masks():
    """Reference golden layout: context=arange(N/2), target=arange(N/2,N) (already sorted)."""
    ctx = torch.arange(0, N_CTX, dtype=torch.int64).unsqueeze(0).repeat(B, 1)
    tgt = torch.arange(N_CTX, N, dtype=torch.int64).unsqueeze(0).repeat(B, 1)
    return ctx, tgt, 1


def shuffled_masks():
    """Hard case: per-row random disjoint masks (target ids NOT monotonic) + non-default
    mask token.  Exercises argsort / reverse-argsort / mask-token gather, which the
    monotonic pred_vitl golden does not."""
    g = torch.Generator()
    g.manual_seed(7003)
    ctx_rows, tgt_rows = [], []
    for _ in range(B):
        perm = torch.randperm(N, generator=g)
        ctx_rows.append(torch.sort(perm[:N_CTX]).values)
        tgt_rows.append(perm[N_CTX:])          # random order on purpose
    return torch.stack(ctx_rows), torch.stack(tgt_rows), 3


def run_dtype(bin_path: Path, run_name: str, dtype_name: str, dtype: torch.dtype,
              mask_ctx: torch.Tensor, mask_tgt: torch.Tensor,
              mask_index: int) -> dict[str, torch.Tensor]:
    """Official forward with hooks -> golden dir; returns the golden outputs."""
    models = build_models(seed=0)  # fresh modules, then load the exported manifest
    counts = R.assign_manifest(models, bin_path, bin_path.with_suffix(".json"))
    assert counts["extra_in_manifest"] == 0, counts
    enc = models["target_encoder"].to(dtype)
    pred = models["predictor"].to(dtype)

    g = torch.Generator()
    g.manual_seed(5001)
    clip = torch.randn(B, 3, FRAMES, IMG, IMG, generator=g).to(dtype)
    mask_index_t = torch.tensor([mask_index], dtype=torch.int32)

    store: dict[str, torch.Tensor] = {}

    def hook(name: str, take_input: bool = False):
        def fn(_m, i, o):
            store[name] = (i[0] if take_input else o).detach()
        return fn

    handles = [pred.predictor_embed.register_forward_hook(hook("pred.predictor_embed"))]
    for i, blk in enumerate(pred.predictor_blocks):
        handles.append(blk.register_forward_hook(hook(f"pred.block.{i:02d}")))
    handles.append(pred.predictor_norm.register_forward_hook(hook("pred.norm")))
    # SPEC section 5: pred.proj == the *input* of predictor_proj (already un-sorted)
    handles.append(pred.predictor_proj.register_forward_hook(hook("pred.proj", take_input=True)))
    with torch.no_grad():
        x_ctx = enc(clip, masks=[mask_ctx])
        out = pred(x_ctx, [mask_ctx], [mask_tgt], mask_index=mask_index)
    for h in handles:
        h.remove()

    golden_out: dict[str, torch.Tensor] = {}
    for k, v in store.items():
        golden_out[k] = v.float().cpu()
    golden_out["out"] = out.float().cpu()
    print(f"[golden {run_name}] x_ctx={tuple(x_ctx.shape)} out={tuple(out.shape)} "
          f"mask_index={mask_index} layers={sorted(golden_out)}", flush=True)

    # sanity: the hooked run must reproduce the plain module output (no silent hook bug)
    with torch.no_grad():
        ref = pred(x_ctx, [mask_ctx], [mask_tgt], mask_index=mask_index)
    assert torch.equal(ref, out), "hook run differs from plain forward"

    inputs = {
        "clip": (clip.float().cpu().numpy(), "float32"),
        "x_ctx": (x_ctx.float().cpu().numpy(), "float32"),
        "mask_ctx": (mask_ctx.to(torch.int32).cpu().numpy(), "int32"),
        "mask_tgt": (mask_tgt.to(torch.int32).cpu().numpy(), "int32"),
        "mask_index": (mask_index_t.cpu().numpy(), "int32"),
    }
    run_dir = GOLDEN / run_name
    write_golden(run_dir, inputs, golden_out, dtype_name,
                 {"seed": 5001, "N": N, "N_ctx": N_CTX, "N_tgt": N_TGT,
                  "mask_index": mask_index})
    return golden_out


# ---------------------------------------------------------------------------
# dump readers / metrics
# ---------------------------------------------------------------------------
def read_dump(directory: Path) -> dict[str, np.ndarray]:
    index = json.loads((directory / "index.json").read_text())
    out: dict[str, np.ndarray] = {}
    for name, spec in index["tensors"].items():
        arr = np.fromfile(directory / spec["file"], dtype=np.float32)
        out[name] = arr.reshape(spec["shape"])
    return out


def metric(got: np.ndarray, ref: np.ndarray) -> tuple[float, float]:
    assert got.shape == ref.shape, (got.shape, ref.shape)
    d = np.abs(got.astype(np.float64) - ref.astype(np.float64))
    a = got.astype(np.float64).ravel()
    b = ref.astype(np.float64).ravel()
    denom = np.linalg.norm(a) * np.linalg.norm(b)
    cos = float(np.dot(a, b) / denom) if denom > 0 else 1.0
    return float(d.max()), cos


def cxx(args: list[str], expect: int) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = f"{TORCH_LIB}:" + env.get("LD_LIBRARY_PATH", "")
    proc = subprocess.run([str(CXX)] + args, cwd=str(ROOT), env=env,
                          capture_output=True, text=True)
    return proc


# ---------------------------------------------------------------------------
# optional: ViT-L (official pred_vitl golden) bf16 cross-check
# ---------------------------------------------------------------------------
def read_golden_input_tensors(golden_dir: Path) -> dict[str, torch.Tensor]:
    inp = json.loads((golden_dir / "inputs.json").read_text())["tensors"]
    out: dict[str, torch.Tensor] = {}
    for name, t in inp.items():
        dt = np.int32 if t["dtype"] == "int32" else np.float32
        arr = np.fromfile(golden_dir / t["file"], dtype=dt,
                          count=int(np.prod(t["shape"])), offset=t["offset"])
        out[name] = torch.from_numpy(arr.reshape(t["shape"]))
    return out


def big_bf16_check() -> None:
    """bf16 C++ predictor vs official PyTorch bf16 predictor on the real ViT-L run.

    The official `pred_vitl` golden is fp32, so comparing `--dtype bf16` against it
    shows plain bf16 rounding (max|d| ~1e-1), not a porting error.  Here we rebuild
    the official 12-layer predictor in bf16 from the same manifest and compare it
    with the C++ bf16 dump: this is the apples-to-apples bf16 parity gate.
    """
    wbin = WEIGHTS / "vitl.bin"
    gdir = GOLDEN / "pred_vitl"
    if not (wbin.exists() and (gdir / "index.json").exists()):
        record("pred_vitl bf16: inputs available", False, "SKIP (weights/golden missing)")
        return
    dump_dir = OUT / "pred_vitl_bf16"
    proc = cxx(["--weights", str(wbin), "--inputs-from", str(gdir), "--dtype", "bf16",
                "--dump-layers", "--dump", str(dump_dir)], expect=0)
    record("pred_vitl bf16: C++ forward exit 0", proc.returncode == 0,
           f"exit={proc.returncode}")
    if proc.returncode != 0:
        print(proc.stdout, proc.stderr, file=sys.stderr)
        return

    pred = R.build_predictor("vitl")
    R.assign_manifest({"predictor": pred}, wbin, wbin.with_suffix(".json"))
    pred = pred.to(torch.bfloat16).eval()
    tensors = read_golden_input_tensors(gdir)
    x_ctx = tensors["x_ctx"].to(torch.bfloat16)
    mask_ctx, mask_tgt = tensors["mask_ctx"].to(torch.int64), tensors["mask_tgt"].to(torch.int64)
    mask_index = int(tensors["mask_index"].reshape(-1)[0])

    store: dict[str, torch.Tensor] = {}

    def hook(name: str, take_input: bool = False):
        def fn(_m, i, o):
            store[name] = (i[0] if take_input else o).detach().float()
        return fn

    handles = [pred.predictor_embed.register_forward_hook(hook("pred.predictor_embed"))]
    for i, blk in enumerate(pred.predictor_blocks):
        handles.append(blk.register_forward_hook(hook(f"pred.block.{i:02d}")))
    handles.append(pred.predictor_norm.register_forward_hook(hook("pred.norm")))
    handles.append(pred.predictor_proj.register_forward_hook(hook("pred.proj", take_input=True)))
    with torch.no_grad():
        out = pred(x_ctx, [mask_ctx], [mask_tgt], mask_index=mask_index)
    for h in handles:
        h.remove()
    store["out"] = out.detach().float()

    dumped = read_dump(dump_dir)
    ok = set(dumped) == set(store)
    worst, all_ok = 0.0, ok
    for name, ref_t in store.items():
        if name not in dumped:
            continue
        maxd, cos = metric(dumped[name], ref_t.numpy())
        worst = max(worst, maxd)
        row_ok = maxd <= 1e-2 and cos >= 0.999
        all_ok = all_ok and row_ok
        print(f"    {name:24s} max|d|={maxd:.3e}  cos={cos:.10f}  {'OK' if row_ok else 'FAIL'}")
    record("pred_vitl bf16: C++ vs official-bf16 max|d|<=1e-2", all_ok, f"worst={worst:.3e}")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main() -> int:
    if not CXX.exists():
        print(f"error: {CXX} not found -- run `cmake --build build` first", file=sys.stderr)
        return 1
    print(f"C++ binary: {CXX}")

    bin_path, json_path = export_weights()
    manifests = json.loads(json_path.read_text())
    keys = manifests["tensors"]
    record("manifest has predictor keys",
           "predictor.predictor_embed.weight" in keys and
           "predictor.mask_tokens.0" in keys and
           "predictor.predictor_blocks.1.attn.qkv.weight" in keys and
           "predictor.predictor_norm.weight" in keys and
           "predictor.predictor_proj.bias" in keys,
           f"{len(keys)} tensors")
    record("manifest skips predictor_pos_embed",
           not any("pos_embed" in k for k in keys))

    # (run_name, dtype label, torch dtype, atol, min_cos, mask factory)
    cases = [
        ("smoke_pred_fp32", "fp32", torch.float32, 1e-5, 0.99999, default_masks),
        ("smoke_pred_bf16", "bf16", torch.bfloat16, 1e-2, 0.999, default_masks),
        ("smoke_pred_shuffled_fp32", "fp32", torch.float32, 1e-5, 0.99999, shuffled_masks),
        ("smoke_pred_shuffled_bf16", "bf16", torch.bfloat16, 1e-2, 0.999, shuffled_masks),
    ]
    for run_name, dtype_name, dtype, atol, min_cos, mask_factory in cases:
        golden_dir = GOLDEN / run_name
        mask_ctx, mask_tgt, mask_index = mask_factory()
        golden = run_dtype(bin_path, run_name, dtype_name, dtype,
                           mask_ctx, mask_tgt, mask_index)

        dump_dir = OUT / run_name
        args = ["--weights", str(bin_path), "--inputs-from", str(golden_dir),
                "--compare", str(golden_dir), "--dump", str(dump_dir)]
        if dtype_name == "bf16":
            args += ["--dtype", "bf16"]
        proc = cxx(args, expect=0)
        print(proc.stdout, end="")
        if proc.returncode != 0:
            print(proc.stderr, file=sys.stderr)
        record(f"{run_name}: --inputs-from --compare exit 0", proc.returncode == 0,
               f"exit={proc.returncode}")

        # --dump readback: names/shapes must match golden, values within threshold
        dumped = read_dump(dump_dir)
        expected_names = set(golden) | {"out"}
        ok_names = set(dumped) == expected_names
        record(f"{run_name}: --dump readback names", ok_names,
               f"{len(dumped)} tensors" if ok_names else f"got {sorted(dumped)}")
        worst = 0.0
        all_ok = True
        for name, ref in golden.items():
            if name not in dumped:
                all_ok = False
                continue
            maxd, cos = metric(dumped[name], ref.numpy())
            worst = max(worst, maxd)
            ok = maxd <= atol and cos >= min_cos
            all_ok = all_ok and ok
            print(f"    {name:24s} max|d|={maxd:.3e}  cos={cos:.10f}  "
                  f"{'OK' if ok else 'FAIL'}")
        record(f"{run_name}: layer parity max|d|<={atol:.0e} cos>={min_cos}",
               all_ok, f"worst={worst:.3e}")

        # explicit-input mode must give the identical result
        inputs = json.loads((golden_dir / "inputs.json").read_text())
        SAMPLES.mkdir(parents=True, exist_ok=True)

        def sample(name: str) -> tuple[Path, list[int], str]:
            t = inputs["tensors"][name]
            arr = np.fromfile(golden_dir / t["file"], dtype="int32" if t["dtype"] == "int32"
                              else np.float32, count=int(np.prod(t["shape"])), offset=t["offset"])
            p = SAMPLES / f"{run_name}_{name}.bin"
            p.write_bytes(np.ascontiguousarray(arr).tobytes())
            return p, t["shape"], t["dtype"]

        x_path, x_shape, _ = sample("x_ctx")
        mc_path, mc_shape, _ = sample("mask_ctx")
        mt_path, mt_shape, _ = sample("mask_tgt")
        args = ["--weights", str(bin_path),
                "--input", str(x_path), "--input-shape", ",".join(map(str, x_shape)),
                "--mask-ctx", str(mc_path), "--mask-ctx-shape", ",".join(map(str, mc_shape)),
                "--mask-tgt", str(mt_path), "--mask-tgt-shape", ",".join(map(str, mt_shape)),
                "--mask-index", str(mask_index), "--compare", str(golden_dir)]
        if dtype_name == "bf16":
            args += ["--dtype", "bf16"]
        proc = cxx(args, expect=0)
        record(f"{run_name}: explicit --input/--mask-* mode", proc.returncode == 0,
               f"exit={proc.returncode}")
        if proc.returncode != 0:
            print(proc.stdout, proc.stderr, file=sys.stderr)

    if "--big-bf16" in sys.argv:
        print("\n[big bf16] real ViT-L predictor: C++ bf16 vs official PyTorch bf16")
        big_bf16_check()

    # ---- CLI contract checks ---------------------------------------------
    proc = cxx(["--help"], expect=0)
    record("--help exit 0", proc.returncode == 0 and "usage:" in proc.stdout.lower())
    proc = cxx([], expect=1)
    record("missing --weights exit 1", proc.returncode == 1, f"exit={proc.returncode}")
    proc = cxx(["--weights", str(bin_path), "--inputs-from", str(GOLDEN / "smoke_pred_fp32"),
                "--compare", str(GOLDEN / "smoke_pred_fp32"), "--min-cos", "2.0"], expect=2)
    record("parity mismatch exit 2", proc.returncode == 2, f"exit={proc.returncode}")
    # explicit --mask-index must override the golden's mask_index=1; with distinct mask
    # tokens this changes the output -> parity must fail (exit 2).  Also proves the golden
    # really depends on mask_index (i.e. our token selection is being exercised).
    proc = cxx(["--weights", str(bin_path), "--inputs-from", str(GOLDEN / "smoke_pred_fp32"),
                "--mask-index", "3", "--compare", str(GOLDEN / "smoke_pred_fp32"),
                "--atol", "1e-5"], expect=2)
    record("--mask-index overrides golden mask_index (exit 2)", proc.returncode == 2,
           f"exit={proc.returncode}")
    proc = cxx(["--weights", str(bin_path), "--inputs-from", str(GOLDEN / "smoke_pred_fp32"),
                "--compare", str(GOLDEN / "smoke_pred_fp32"),
                "--atol", "1e-5", "--min-cos", "0.99999"], expect=0)
    record("explicit thresholds exit 0", proc.returncode == 0, f"exit={proc.returncode}")

    # ---- summary ----------------------------------------------------------
    failed = [r for r in RESULTS if not r[1]]
    print("\n" + "=" * 78)
    for name, ok, detail in RESULTS:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    print("=" * 78)
    print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
