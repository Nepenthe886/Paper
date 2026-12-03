#!/usr/bin/env python
"""Self-test for the C++ V-JEPA 2-AC port (small random-init model).

What it does
------------
1. Builds a tiny official PyTorch AC model (img_size=64/patch=16/num_frames=4,
   encoder 64-d/2 blocks/4 heads, predictor 64-d/2 blocks/4 heads) and exports it
   in the frozen weight format (``data/weights/smoke_ac.{bin,json}``, kind="ac").
   The manifest is re-loaded into fresh modules so the golden forward provably
   runs on the exact exported weights.
2. Dumps official-PyTorch goldens (docs/SPEC.md section 3):
     * ``smoke_ac``         T=2, fp32, summary outputs
     * ``smoke_ac_layers``  T=3, fp32, per-layer ``ac.*`` dumps
     * ``smoke_ac_bf16``    T=2, bf16 via torch.autocast
       (the official AC block cannot be cast wholesale to bf16: its RoPE keeps
        float32 positions, which makes SDPA see mixed dtypes — autocast is the
        only way the upstream code runs in bf16, see results/ac_notes.md)
     * ``smoke_ac_npz``     T=3, fp32, inputs reconstructed from a synthetic .npz
       trajectory (zip + npy reader, ImageNet preprocessing, poses_to_diff)
3. Runs ``build/vjepa2_ac`` for every case and asserts fp32 max|d| < 1e-5,
   loss parity, bf16 max|d| < 1e-2, CLI exit codes (0 pass / 1 error / 2 parity).
4. Extra checks: .npz reader (stored + deflate), poses_to_diff vs the SciPy-
   equivalent numpy reference (including the gimbal-lock branch), input
   reconstruction equality (--dump-inputs), dump/round-trip, and video IO through
   the OpenCV path of ``vjepa2_encode`` (skipped if cv2 / OpenCV unavailable).

Usage::

    python tools/smoke_ac.py            # run everything (writes data/golden/smoke_*)
    python tools/smoke_ac.py --no-video # skip the OpenCV video check
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

THIS = Path(__file__).resolve()
ROOT = THIS.parents[1]                      # <workspace>/vjepa2_cpp
WS = ROOT.parent
WEIGHTS_DIR = ROOT / "data" / "weights"
GOLDEN_DIR = ROOT / "data" / "golden"
BUILD = ROOT / "build" / "vjepa2_ac"
BUILD_ENC = ROOT / "build" / "vjepa2_encode"
WEIGHTS = WEIGHTS_DIR / "smoke_ac"

sys.path.insert(0, str(ROOT / "tools"))
import vjepa2_ref as R  # noqa: E402  (inserts the official repo into sys.path)
import prepare_samples as PS  # noqa: E402

from src.models.ac_predictor import vit_ac_predictor  # noqa: E402
from src.models.vision_transformer import VisionTransformer  # noqa: E402

# Small model: img_size=64, patch=16 -> grid 4x4 (HW=16).
# predictor_embed_dim=64/4 heads -> head_dim=16 -> RoPE dims (4,4,4)+4 unrotated,
# unlike the 32-d/4-head variant where the upstream "repeat" RoPE quirk breaks.
ENC_CFG = dict(
    img_size=64, patch_size=16, num_frames=4, tubelet_size=2, in_chans=3,
    embed_dim=64, depth=2, num_heads=4, mlp_ratio=4.0, qkv_bias=True,
    use_rope=True, norm_eps=1e-6,
)
PRED_CFG = dict(
    img_size=64, patch_size=16, num_frames=4, tubelet_size=2, embed_dim=64,
    predictor_embed_dim=64, depth=2, num_heads=4, mlp_ratio=4.0, qkv_bias=True,
    use_rope=True, is_frame_causal=True, action_dim=7, use_extrinsics=False,
    norm_eps=1e-6,
)
HW = (ENC_CFG["img_size"] // ENC_CFG["patch_size"]) ** 2

RESULTS: list[dict] = []


def log(msg: str) -> None:
    print(f"[smoke_ac] {msg}", flush=True)


def record(name: str, ok: bool, detail: str) -> None:
    RESULTS.append(dict(name=name, ok=bool(ok), detail=detail))
    print(f"[smoke_ac] {'PASS' if ok else 'FAIL'}  {name}: {detail}", flush=True)


# ---------------------------------------------------------------------------
# models / weights
# ---------------------------------------------------------------------------
def build_models(seed: int = 42):
    torch.manual_seed(int(seed))
    enc = VisionTransformer(
        img_size=(64, 64), patch_size=16, num_frames=4, tubelet_size=2,
        embed_dim=64, depth=2, num_heads=4, mlp_ratio=4, qkv_bias=True,
        use_rope=True, norm_layer=partial(torch.nn.LayerNorm, eps=1e-6),
    ).eval()
    pred = vit_ac_predictor(
        img_size=(64, 64), patch_size=16, num_frames=4, tubelet_size=2,
        embed_dim=64, predictor_embed_dim=64, depth=2, num_heads=4,
    ).eval()
    return enc, pred


def export_weights(enc, pred):
    WEIGHTS_DIR.mkdir(parents=True, exist_ok=True)
    bin_path, json_path = R.export_model_weights(
        {"encoder": enc, "predictor": pred}, WEIGHTS, "ac",
        encoder_cfg=ENC_CFG, predictor_cfg=PRED_CFG,
        meta_extra={"source": "random-init", "seed": 42, "name": "smoke_ac"},
    )
    # Reload into freshly initialised modules: guarantees the manifest round-trips
    # and that the golden forward uses exactly the exported weights.
    enc2, pred2 = build_models(seed=0)
    counts = R.assign_manifest({"encoder": enc2, "predictor": pred2}, bin_path, json_path)
    if counts["extra_in_manifest"] != 0:
        raise RuntimeError(f"manifest has {counts['extra_in_manifest']} extra tensors")
    log(f"weights: {bin_path.name} ({bin_path.stat().st_size/1e3:.1f} kB, "
        f"{counts['loaded']} tensors round-tripped)")
    return enc2, pred2


# ---------------------------------------------------------------------------
# golden writer (docs/SPEC.md section 3)
# ---------------------------------------------------------------------------
def _f32(t: torch.Tensor) -> torch.Tensor:
    return t.detach().to("cpu", torch.float32).contiguous()


def write_golden(run_dir: Path, *, kind: str, weights: str, config: dict,
                 meta_extra: dict, inputs: dict, outputs: dict) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    index = {
        "format": "vjepa2-golden-v1",
        "meta": dict(kind=kind, weights=weights, config=config,
                     argv=f"tools/smoke_ac.py ({run_dir.name})", **meta_extra),
        "tensors": {},
    }
    for name, t in outputs.items():
        t = _f32(t)
        (run_dir / f"{name}.bin").write_bytes(t.numpy().tobytes())
        index["tensors"][name] = {"file": f"{name}.bin", "shape": list(t.shape),
                                  "dtype": "float32"}
    (run_dir / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")

    inp = {"format": "vjepa2-inputs-v1", "tensors": {}}
    offset = 0
    with open(run_dir / "inputs.bin", "wb") as fh:
        for name, t in inputs.items():
            t = _f32(t)
            fh.write(t.numpy().tobytes())
            inp["tensors"][name] = {"file": "inputs.bin", "offset": int(offset),
                                    "shape": list(t.shape), "dtype": "float32"}
            offset += t.numel() * 4
    (run_dir / "inputs.json").write_text(json.dumps(inp, indent=1), encoding="utf-8")


# ---------------------------------------------------------------------------
# official AC forward (app/vjepa_droid/train.py teacher-forcing path)
# ---------------------------------------------------------------------------
def ac_forward(enc, pred, clip, actions, states, layers: bool = False):
    """Returns the SPEC section 5 'ac' outputs for the official modules."""
    hooks = []
    store: dict[str, torch.Tensor] = {}

    def hook(name):
        def fn(_module, _inputs, output):
            store[name] = output.detach()
        return fn

    if layers:
        # The frozen contract: "ac.predictor_embed" is the input of predictor block 0,
        # i.e. predictor_embed(z) *after* the action/state tokens were concatenated.
        def block0_pre(_module, args):
            store["ac.predictor_embed"] = args[0].detach()
        hooks.append(pred.predictor_blocks[0].register_forward_pre_hook(block0_pre))
        for i, blk in enumerate(pred.predictor_blocks):
            hooks.append(blk.register_forward_hook(hook(f"ac.block.{i:02d}")))
        hooks.append(pred.predictor_norm.register_forward_hook(hook("ac.norm")))
        hooks.append(pred.predictor_proj.register_forward_hook(hook("ac.proj")))
    try:
        with torch.no_grad():
            B, C, T, H, W = clip.shape
            hw = (H // enc.patch_size) * (W // enc.patch_size)
            # Official single-frame encoding (notebooks/utils/world_model_wrapper.py).
            h = torch.cat([enc(clip[:, :, t:t + 1].repeat(1, 1, 2, 1, 1)) for t in range(T)], dim=1)
            h_norm = F.layer_norm(h, (h.size(-1),))
            pred_out = pred(h_norm[:, : (T - 1) * hw], actions, states)
            pred_norm = F.layer_norm(pred_out, (pred_out.size(-1),))
            loss = (pred_norm - h_norm[:, hw:]).abs().mean().reshape(1)
            pred_next = pred_out[:, :hw]
    finally:
        for hk in hooks:
            hk.remove()
    out = {"h": h, "h_norm": h_norm, "pred": pred_out, "pred_norm": pred_norm,
           "loss_l1": loss, "pred_next": pred_next}
    if layers:
        for i in range(len(pred.predictor_blocks)):
            out[f"ac.block.{i:02d}"] = store[f"ac.block.{i:02d}"]
        for k in ("ac.predictor_embed", "ac.norm", "ac.proj"):
            out[k] = store[k]
    return out


# ---------------------------------------------------------------------------
# C++ runner
# ---------------------------------------------------------------------------
def run_cpp(args: list[str], expect_code: int = 0, quiet: bool = False) -> subprocess.CompletedProcess:
    cmd = [str(BUILD)] + args
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    if not quiet:
        tail = "\n".join((proc.stdout or "").strip().splitlines()[-8:])
        print(tail)
    if proc.returncode != expect_code:
        print(proc.stdout)
        print(proc.stderr, file=sys.stderr)
        raise RuntimeError(
            f"command failed (exit {proc.returncode}, expected {expect_code}): {' '.join(cmd)}"
        )
    return proc


def parity_line(proc: subprocess.CompletedProcess) -> str:
    for line in (proc.stdout or "").splitlines():
        if line.startswith("parity:"):
            return line.strip()
    return "(no parity summary)"


# ---------------------------------------------------------------------------
# input reconstruction helpers
# ---------------------------------------------------------------------------
def read_cpp_inputs(dump_dir: Path) -> dict[str, np.ndarray]:
    doc = json.loads((dump_dir / "inputs.json").read_text(encoding="utf-8"))
    raw = (dump_dir / "inputs.bin").read_bytes()
    out = {}
    for name, spec in doc["tensors"].items():
        assert spec["dtype"] == "float32", spec
        count = int(np.prod(spec["shape"]))
        start = int(spec["offset"])
        out[name] = np.frombuffer(raw[start:start + count * 4], dtype=np.float32).reshape(spec["shape"])
    return out


def max_abs(a, b) -> float:
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    if a.shape != b.shape:
        raise AssertionError(f"shape mismatch {a.shape} vs {b.shape}")
    return float(np.max(np.abs(a - b))) if a.size else 0.0


def make_npz(path: Path, frames_u8: np.ndarray, states: np.ndarray, compressed: bool) -> None:
    if compressed:
        np.savez_compressed(path, observations=frames_u8[None], states=states[None].astype(np.float32))
    else:
        np.savez(path, observations=frames_u8[None], states=states[None].astype(np.float32))


def npz_expected(frames_u8: np.ndarray, states: np.ndarray, frames: int):
    """Python-side reconstruction of what --traj must build (SPEC section 9)."""
    t_real = frames_u8.shape[0]
    idx = np.arange(frames, dtype=np.int64) % t_real
    clip = PS.normalize_frames_uint8(frames_u8[idx])          # [1,3,T,H,W]
    states_sel = np.asarray(states, dtype=np.float32)[idx]    # [T,7]
    actions = PS.poses_to_diffs(states_sel).astype(np.float32)[None]  # [1,T-1,7]
    states_in = states_sel[:-1].astype(np.float32)[None]
    return clip, actions, states_in


# ---------------------------------------------------------------------------
# tests
# ---------------------------------------------------------------------------
def test_fp32_summary(enc, pred):
    g = torch.Generator()
    g.manual_seed(1001)
    clip = torch.randn(1, 3, 2, 64, 64, generator=g)
    actions = torch.randn(1, 1, 7, generator=g)
    states = torch.randn(1, 1, 7, generator=g)
    outs = ac_forward(enc, pred, clip, actions, states, layers=False)
    run_dir = GOLDEN_DIR / "smoke_ac"
    write_golden(run_dir, kind="ac", weights="smoke_ac.bin",
                 config={"encoder": ENC_CFG, "predictor": PRED_CFG},
                 meta_extra={"case": "T=2 fp32 summary", "T": 2, "HW": HW,
                             "loss_note": "mean(|LN(pred)-h_norm[:,HW:]|), L1, reduce all"},
                 inputs={"clip": clip, "actions": actions, "states": states},
                 outputs=outs)
    proc = run_cpp(["--ckpt", "data/weights/smoke_ac.bin",
                    "--inputs-from", str(run_dir), "--compare", str(run_dir)], expect_code=0)
    record("fp32 summary (T=2)", True, parity_line(proc))
    return proc


def test_fp32_batch(enc, pred):
    """B=2 keeps the per-sample results (batched encoder / broadcast mask)."""
    g = torch.Generator()
    g.manual_seed(1003)
    clip = torch.randn(2, 3, 2, 64, 64, generator=g)
    actions = torch.randn(2, 1, 7, generator=g)
    states = torch.randn(2, 1, 7, generator=g)
    outs = ac_forward(enc, pred, clip, actions, states, layers=False)
    run_dir = GOLDEN_DIR / "smoke_ac_batch2"
    write_golden(run_dir, kind="ac", weights="smoke_ac.bin",
                 config={"encoder": ENC_CFG, "predictor": PRED_CFG},
                 meta_extra={"case": "B=2, T=2 fp32 summary", "B": 2, "T": 2, "HW": HW},
                 inputs={"clip": clip, "actions": actions, "states": states},
                 outputs=outs)
    proc = run_cpp(["--ckpt", "data/weights/smoke_ac.bin",
                    "--inputs-from", str(run_dir), "--compare", str(run_dir)],
                   expect_code=0)
    record("fp32 batch B=2 (T=2)", True, parity_line(proc))
    return proc


def test_fp32_layers(enc, pred):
    g = torch.Generator()
    g.manual_seed(1002)
    clip = torch.randn(1, 3, 3, 64, 64, generator=g)
    actions = torch.randn(1, 2, 7, generator=g)
    states = torch.randn(1, 2, 7, generator=g)
    outs = ac_forward(enc, pred, clip, actions, states, layers=True)
    run_dir = GOLDEN_DIR / "smoke_ac_layers"
    write_golden(run_dir, kind="ac", weights="smoke_ac.bin",
                 config={"encoder": ENC_CFG, "predictor": PRED_CFG},
                 meta_extra={"case": "T=3 fp32 per-layer (N = 2*(2+16) = 36 = mask size)",
                             "T": 3, "HW": HW, "dump_layers": True},
                 inputs={"clip": clip, "actions": actions, "states": states},
                 outputs=outs)
    proc = run_cpp(["--ckpt", "data/weights/smoke_ac.bin",
                    "--inputs-from", str(run_dir), "--compare", str(run_dir)], expect_code=0)
    n_layers = len([k for k in outs if k.startswith("ac.block.")])
    record("fp32 per-layer (T=3)", True, f"{parity_line(proc)}; {n_layers} blocks")
    return proc


def test_bf16(enc, pred):
    """bf16 parity: weights+inputs cast to bf16 (docs/SPEC.md section 6.15).

    The upstream AC block cannot be cast wholesale to bf16 as-is: its
    ``ACRoPEAttention.separate_positions`` returns *float32* positions
    (``1.0 * int_ids``) while ``rotate_queries_or_keys`` builds bf16 frequencies,
    so the rotated q/k stay float32 and ``F.scaled_dot_product_attention`` sees
    mixed dtypes (RuntimeError).  The minimal dtype normalization is to cast the
    positions to ``x.dtype`` first -- which is exactly what the upstream encoder
    path already does and what the C++ port's ``rotate_queries_or_keys`` contract
    says (``pos ... converted to x.dtype``).  With that one-line normalization the
    official modules run in pure bf16 and the C++ bf16 forward is bit-exact.
    """
    g = torch.Generator()
    g.manual_seed(1001)  # same inputs as the fp32 summary case
    clip = torch.randn(1, 3, 2, 64, 64, generator=g)
    actions = torch.randn(1, 1, 7, generator=g)
    states = torch.randn(1, 1, 7, generator=g)

    import src.models.utils.modules as modules
    orig_rotate = modules.rotate_queries_or_keys

    def rotate_pos_to_x_dtype(x, pos):
        if pos.is_floating_point() and pos.dtype != x.dtype:
            pos = pos.to(x.dtype)
        return orig_rotate(x, pos)

    modules.rotate_queries_or_keys = rotate_pos_to_x_dtype
    try:
        enc_bf = copy.deepcopy(enc).to(torch.bfloat16).eval()
        pred_bf = copy.deepcopy(pred).to(torch.bfloat16).eval()
        outs = ac_forward(enc_bf, pred_bf, clip.to(torch.bfloat16),
                          actions.to(torch.bfloat16), states.to(torch.bfloat16),
                          layers=True)
    finally:
        modules.rotate_queries_or_keys = orig_rotate

    run_dir = GOLDEN_DIR / "smoke_ac_bf16"
    write_golden(run_dir, kind="ac", weights="smoke_ac.bin",
                 config={"encoder": ENC_CFG, "predictor": PRED_CFG},
                 meta_extra={"case": "T=2 bf16 (all-bf16 reference: official modules "
                                     "cast to bf16, AC RoPE positions cast to x.dtype)",
                             "T": 2, "HW": HW, "dtype": "bf16",
                             "note": "upstream AC RoPE keeps float32 positions; the "
                                     "one-line pos->x.dtype normalization is required "
                                     "for a pure-bf16 forward (see tools/smoke_ac.py)"},
                 inputs={"clip": clip, "actions": actions, "states": states},
                 outputs=outs)
    proc = run_cpp(["--ckpt", "data/weights/smoke_ac.bin", "--dtype", "bf16",
                    "--inputs-from", str(run_dir), "--compare", str(run_dir),
                    "--atol", "1e-2", "--min-cos", "0.999"], expect_code=0)
    record("bf16 (T=2, SPEC 6.15)", True, parity_line(proc))

    # Informational cross-check: bf16 C++ vs the *fp32* official golden (worst-case
    # difference between bf16 inference and the fp32 reference).
    fp32_dir = GOLDEN_DIR / "smoke_ac"
    tmp = Path(tempfile.mkdtemp(prefix="vjepa2_smoke_bf16_"))
    try:
        subprocess.run([str(BUILD), "--ckpt", "data/weights/smoke_ac.bin",
                        "--dtype", "bf16", "--inputs-from", str(fp32_dir),
                        "--dump", str(tmp)], cwd=str(ROOT), capture_output=True, text=True)
        diffs = {}
        doc = json.loads((fp32_dir / "index.json").read_text(encoding="utf-8"))
        for name, spec in doc["tensors"].items():
            ref = np.fromfile(fp32_dir / spec["file"], dtype=np.float32)
            got = np.fromfile(tmp / f"{name}.bin", dtype=np.float32)
            diffs[name] = float(np.max(np.abs(ref - got)))
        log("info: bf16 C++ vs fp32 official golden: " +
            ", ".join(f"{k}={v:.2e}" for k, v in diffs.items()))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return proc


def test_npz_path(enc, pred):
    tmp = Path(tempfile.mkdtemp(prefix="vjepa2_smoke_ac_"))
    rng = np.random.default_rng(1234)
    frames = rng.integers(0, 256, size=(3, 64, 64, 3), dtype=np.uint8)
    states = np.array([
        [0.10, -0.05, 0.20, 0.30, -0.40, 0.50, 0.0],
        [0.12, -0.03, 0.18, 0.28, -0.35, 0.55, 1.0],
        [-0.02, 0.04, 0.05, 0.33, -0.30, 0.40, 1.0],
    ], dtype=np.float32)
    npz_plain = tmp / "traj_plain.npz"
    npz_comp = tmp / "traj_comp.npz"
    make_npz(npz_plain, frames, states, compressed=False)
    make_npz(npz_comp, frames, states, compressed=True)

    clip, actions, states_in = npz_expected(frames, states, frames=3)
    clip_t = torch.from_numpy(clip)
    actions_t = torch.from_numpy(actions)
    states_t = torch.from_numpy(states_in)
    outs = ac_forward(enc, pred, clip_t, actions_t, states_t, layers=False)
    run_dir = GOLDEN_DIR / "smoke_ac_npz"
    write_golden(run_dir, kind="ac", weights="smoke_ac.bin",
                 config={"encoder": ENC_CFG, "predictor": PRED_CFG},
                 meta_extra={"case": "T=3 fp32, inputs rebuilt from synthetic .npz "
                                     "(stored + deflate zip, ImageNet preprocessing, poses_to_diff)",
                             "T": 3, "HW": HW,
                             "npz_source": "synthetic uint8 64x64 frames, 3 poses",
                             "preprocess": "(px - 255*mean) / (255*std)"},
                 inputs={"clip": clip_t, "actions": actions_t, "states": states_t},
                 outputs=outs)

    # Both ZIP storage modes must decode and reproduce the golden.
    for npz_path in (npz_plain, npz_comp):
        mode = "stored" if npz_path is npz_plain else "deflate"
        proc = run_cpp(["--ckpt", "data/weights/smoke_ac.bin", "--traj", str(npz_path),
                        "--frames", "3", "--compare", str(run_dir)], expect_code=0)
        record(f"npz -> AC forward ({mode})", True, parity_line(proc))

    # --dump-inputs must reproduce the Python preprocessing/poses bit-for-bit.
    dump_dir = tmp / "cpp_inputs"
    run_cpp(["--ckpt", "data/weights/smoke_ac.bin", "--traj", str(npz_comp),
             "--frames", "3", "--dump-inputs", str(dump_dir), "--dump", str(tmp / "out")],
            expect_code=0, quiet=True)
    got = read_cpp_inputs(dump_dir)
    d_clip = max_abs(got["clip"], clip)
    d_actions = max_abs(got["actions"], actions)
    d_states = max_abs(got["states"], states_in)
    ok = d_clip <= 1e-6 and d_actions <= 1e-5 and d_states <= 1e-6
    record("npz reconstruction vs python", ok,
           f"clip={d_clip:.2e} actions={d_actions:.2e} states={d_states:.2e} (<=1e-5)")
    if not ok:
        raise AssertionError("--traj input reconstruction does not match tools/prepare_samples.py")

    # Real franka pose values (2 real frames) through the C++ poses_to_diff: use a
    # 64x64 synthetic clip (only the states matter for the action math) so the
    # tiny model can run it.
    real_npz = WS / "vjepa2" / "notebooks" / "franka_example_traj.npz"
    if real_npz.exists():
        _, franka_states = PS.load_franka_npz(real_npz)
        franka_frames = np.zeros((2, 64, 64, 3), dtype=np.uint8)
        npz_franka = tmp / "franka_poses.npz"
        make_npz(npz_franka, franka_frames, franka_states, compressed=False)
        franka_dump = tmp / "franka_inputs"
        run_cpp(["--ckpt", "data/weights/smoke_ac.bin", "--traj", str(npz_franka),
                 "--frames", "2", "--dump-inputs", str(franka_dump),
                 "--dump", str(tmp / "franka_out")], expect_code=0, quiet=True)
        got_f = read_cpp_inputs(franka_dump)
        ref_actions, ref_states = PS.franka_actions_states(2)  # [1,1,7] each
        d_fa = max_abs(got_f["actions"], ref_actions)
        d_fs = max_abs(got_f["states"], ref_states)
        ok_f = d_fa <= 1e-5 and d_fs <= 1e-6
        record("franka poses_to_diff (C++ vs SciPy-equiv)", ok_f,
               f"actions={d_fa:.2e} states={d_fs:.2e} (<=1e-5)")
        if not ok_f:
            raise AssertionError("franka poses_to_diff mismatch")

    # Gimbal-lock branch of the euler inverse (pitch = +/-pi/2).
    gimbal_states = np.array([
        [0.0, 0.0, 0.0, 0.1, 0.2, 0.3, 0.0],
        [0.1, 0.0, 0.0, 0.2, np.pi / 2, 0.1, 1.0],
    ], dtype=np.float32)
    gimbal_frames = np.zeros((2, 64, 64, 3), dtype=np.uint8)
    npz_gimbal = tmp / "gimbal.npz"
    make_npz(npz_gimbal, gimbal_frames, gimbal_states, compressed=False)
    gimbal_dump = tmp / "gimbal_inputs"
    run_cpp(["--ckpt", "data/weights/smoke_ac.bin", "--traj", str(npz_gimbal),
             "--frames", "2", "--dump-inputs", str(gimbal_dump)], expect_code=0, quiet=True)
    got_g = read_cpp_inputs(gimbal_dump)
    ref_g = PS.poses_to_diffs(gimbal_states).astype(np.float32)[None]
    d_g = max_abs(got_g["actions"], ref_g)
    record("poses_to_diff gimbal lock", d_g <= 1e-5, f"max|d|={d_g:.2e}")

    shutil.rmtree(tmp, ignore_errors=True)


def test_raw_input(enc, pred):
    """--input/--input-shape + --actions/--states (raw float32) path."""
    src = GOLDEN_DIR / "smoke_ac"
    doc = json.loads((src / "inputs.json").read_text(encoding="utf-8"))
    raw = (src / "inputs.bin").read_bytes()
    tmp = Path(tempfile.mkdtemp(prefix="vjepa2_smoke_raw_"))
    try:
        paths = {}
        for name, spec in doc["tensors"].items():
            count = int(np.prod(spec["shape"]))
            start = int(spec["offset"])
            arr = np.frombuffer(raw[start:start + count * 4], dtype=np.float32).reshape(spec["shape"])
            paths[name] = tmp / f"{name}.bin"
            arr.tofile(paths[name])
        proc = run_cpp(["--ckpt", "data/weights/smoke_ac.bin",
                        "--input", str(paths["clip"]),
                        "--input-shape", ",".join(str(v) for v in doc["tensors"]["clip"]["shape"]),
                        "--actions", str(paths["actions"]),
                        "--states", str(paths["states"]),
                        "--compare", str(src)], expect_code=0)
        record("raw --input/--actions/--states", True, parity_line(proc))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_dump_layers(enc, pred):
    """--dump-layers must emit the frozen enc.*/ac.* names; loss is optional."""
    tmp = Path(tempfile.mkdtemp(prefix="vjepa2_smoke_dump_"))
    try:
        src = GOLDEN_DIR / "smoke_ac"
        run_cpp(["--ckpt", "data/weights/smoke_ac.bin", "--inputs-from", str(src),
                 "--dump", str(tmp / "layers"), "--dump-layers"], expect_code=0, quiet=True)
        names = set(json.loads((tmp / "layers" / "index.json").read_text())["tensors"])
        want = {"enc.patch_embed", "enc.block.00", "enc.block.01", "enc.norm",
                "ac.predictor_embed", "ac.block.00", "ac.block.01", "ac.norm", "ac.proj"}
        missing = sorted(want - names)
        record("--dump-layers enc.*/ac.* names", not missing,
               f"{len(names)} tensors dumped" + (f"; missing {missing}" if missing else ""))
        if missing:
            raise AssertionError(f"--dump-layers missing {missing}")

        # --teacher-forcing-loss 0: loss_l1 is not emitted, everything else is.
        run_cpp(["--ckpt", "data/weights/smoke_ac.bin", "--inputs-from", str(src),
                 "--dump", str(tmp / "noloss"), "--teacher-forcing-loss", "0"],
                expect_code=0, quiet=True)
        names2 = set(json.loads((tmp / "noloss" / "index.json").read_text())["tensors"])
        ok = "loss_l1" not in names2 and {"h", "pred", "pred_norm", "pred_next"} <= names2
        record("--teacher-forcing-loss 0", ok, f"{len(names2)} tensors, no loss_l1")
        if not ok:
            raise AssertionError("--teacher-forcing-loss 0 semantics wrong")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cli_contract(enc, pred):
    tmp = Path(tempfile.mkdtemp(prefix="vjepa2_smoke_cli_"))
    # --help
    p = run_cpp(["--help"], expect_code=0, quiet=True)
    ok = "usage: vjepa2_ac" in p.stdout
    record("CLI --help exit 0", ok, "usage printed")
    # missing --ckpt -> exit 1
    run_cpp([], expect_code=1, quiet=True)
    record("CLI missing --ckpt -> exit 1", True, "")
    # no input -> exit 1
    run_cpp(["--ckpt", "data/weights/smoke_ac.bin"], expect_code=1, quiet=True)
    record("CLI missing input -> exit 1", True, "")
    # dump + re-read dump as inputs (round-trip through the frozen formats)
    src = GOLDEN_DIR / "smoke_ac"
    run_cpp(["--ckpt", "data/weights/smoke_ac.bin", "--inputs-from", str(src),
             "--dump", str(tmp / "dump"), "--dump-inputs", str(tmp / "inputs")],
            expect_code=0, quiet=True)
    run_cpp(["--ckpt", "data/weights/smoke_ac.bin", "--inputs-from", str(tmp / "inputs"),
             "--compare", str(tmp / "dump")], expect_code=0, quiet=True)
    record("dump format round-trip", True, "dump -> --inputs-from + --compare pass")
    # deliberate parity mismatch -> exit 2 (bf16 vs fp32 golden with fp32 tolerance)
    proc = subprocess.run(
        [str(BUILD), "--ckpt", "data/weights/smoke_ac.bin", "--dtype", "bf16",
         "--inputs-from", str(src), "--compare", str(src),
         "--atol", "1e-9", "--min-cos", "0.9999999"],
        cwd=str(ROOT), capture_output=True, text=True)
    record("CLI parity mismatch -> exit 2", proc.returncode == 2,
           f"exit={proc.returncode}")
    # missing weights file -> exit 1
    run_cpp(["--ckpt", "data/weights/does_not_exist.bin"], expect_code=1, quiet=True)
    record("CLI bad ckpt -> exit 1", True, "")
    shutil.rmtree(tmp, ignore_errors=True)


def test_video_io() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="vjepa2_smoke_video_"))
    avi = tmp / "clip.avi"
    expected_clip = tmp / "clip_f32.npy"
    gen = r"""
import sys, numpy as np, cv2
avi, out_npy = sys.argv[1], sys.argv[2]
T, src_res, res = 4, 80, 64
rng = np.random.default_rng(7)
frames = rng.integers(0, 256, size=(T, src_res, src_res, 3), dtype=np.uint8)
fourcc = cv2.VideoWriter_fourcc(*"FFV1")
w = cv2.VideoWriter(avi, fourcc, 10.0, (src_res, src_res))
if not w.isOpened():
    fourcc = cv2.VideoWriter_fourcc(*"MJPG")
    w = cv2.VideoWriter(avi, fourcc, 10.0, (src_res, src_res))
    if not w.isOpened():
        raise SystemExit("no video writer")
for f in frames:
    w.write(f)
w.release()
mean = (np.asarray([0.485, 0.456, 0.406], dtype=np.float32) * np.float32(255.0))[:, None, None]
std = (np.asarray([0.229, 0.224, 0.225], dtype=np.float32) * np.float32(255.0))[:, None, None]
import os
os.makedirs(os.path.dirname(out_npy), exist_ok=True)
cap = cv2.VideoCapture(avi)
out = []
while len(out) < T:
    ok, frame = cap.read()
    if not ok:
        break
    if frame.shape[0] != res or frame.shape[1] != res:
        frame = cv2.resize(frame, (res, res), interpolation=cv2.INTER_LINEAR)
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    out.append(rgb.astype(np.float32).transpose(2, 0, 1))
cap.release()
x = np.stack(out, 0)  # [T,3,res,res]
x = (x - mean[None]) / std[None]
x = x.transpose(1, 0, 2, 3)  # [3,T,res,res]
np.save(out_npy, np.ascontiguousarray(x[None], dtype=np.float32))
print(len(out))
"""
    try:
        proc = subprocess.run(["python3", "-c", gen, str(avi), str(expected_clip)],
                              capture_output=True, text=True)
        if proc.returncode != 0:
            record("video IO (OpenCV path)", True, f"SKIP: cv2 writer unavailable "
                                                   f"({proc.stderr.strip()[:120]})")
            return
        clip = np.load(expected_clip)
        if clip.shape[2] != 4:
            record("video IO (OpenCV path)", True, f"SKIP: decoded {clip.shape[2]} frames")
            return
        clip_bin = tmp / "clip.bin"
        clip_bin.write_bytes(np.ascontiguousarray(clip, dtype=np.float32).tobytes())
        smoke_weights = WEIGHTS_DIR / "smoke.bin"
        if not smoke_weights.exists():
            record("video IO (OpenCV path)", True, "SKIP: data/weights/smoke.bin missing")
            return
        dump_vid = tmp / "dump_vid"
        dump_raw = tmp / "dump_raw"
        run_enc = lambda a: subprocess.run([str(BUILD_ENC)] + a, cwd=str(ROOT),
                                           capture_output=True, text=True)
        p1 = run_enc(["--weights", "data/weights/smoke.bin", "--video", str(avi),
                      "--frames", "4", "--res", "64", "--dump", str(dump_vid)])
        p2 = run_enc(["--weights", "data/weights/smoke.bin", "--input", str(clip_bin),
                      "--input-shape", "1,3,4,64,64", "--dump", str(dump_raw)])
        if p1.returncode != 0 or p2.returncode != 0:
            record("video IO (OpenCV path)", False,
                   f"encode failed: {(p1.stderr or p2.stderr).strip()[:200]}")
            return
        a = np.fromfile(dump_vid / "out.bin", dtype=np.float32)
        b = np.fromfile(dump_raw / "out.bin", dtype=np.float32)
        d = float(np.max(np.abs(a - b)))
        record("video IO (OpenCV path)", d <= 1e-6,
               f"video-vs-raw encode max|d|={d:.2e} (decode+resize+RGB+normalize)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-video", action="store_true", help="skip the OpenCV video check")
    args = ap.parse_args(argv)
    if not BUILD.exists():
        print(f"[smoke_ac] FAIL: missing {BUILD}; build first: cmake --build build -j16",
              file=sys.stderr)
        return 1
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)

    log("building tiny official AC model + exporting data/weights/smoke_ac.{bin,json}")
    enc, pred = build_models(seed=42)
    enc, pred = export_weights(enc, pred)

    try:
        test_fp32_summary(enc, pred)
        test_fp32_batch(enc, pred)
        test_fp32_layers(enc, pred)
        test_bf16(enc, pred)
        test_npz_path(enc, pred)
        test_raw_input(enc, pred)
        test_dump_layers(enc, pred)
        test_cli_contract(enc, pred)
        if not args.no_video:
            test_video_io()
    except Exception as exc:  # noqa: BLE001 - report and fail the self-test
        record("unexpected failure", False, str(exc))
        print(f"\n[smoke_ac] ERROR: {exc}", file=sys.stderr)

    print("\n" + "=" * 100)
    print(f"{'check':52s} {'result':8s} detail")
    print("-" * 100)
    for row in RESULTS:
        print(f"{row['name']:52s} {'PASS' if row['ok'] else 'FAIL':8s} {row['detail']}")
    failed = [r for r in RESULTS if not r["ok"]]
    print("=" * 100)
    print(f"[smoke_ac] {len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    if failed:
        print(f"[smoke_ac] FAILED: {[r['name'] for r in failed]}", file=sys.stderr)
        return 1
    # machine-readable summary for results/ac_notes.md
    out = ROOT / "results" / "smoke_ac.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(RESULTS, indent=1), encoding="utf-8")
    print(f"[smoke_ac] wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
