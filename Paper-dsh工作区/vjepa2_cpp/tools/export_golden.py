#!/usr/bin/env python
"""Export golden tensors for the V-JEPA 2 C++ port.

The golden values are produced by running the **official facebookresearch/vjepa2
modules** (read-only checkout, commit 204698b) on CPU fp32 with weights loaded
from ``data/weights/<name>.bin|.json`` (written by ``tools/export_weights.py``).
The C++ port is therefore compared against the upstream PyTorch implementation,
not against a re-implementation.

Layout (docs/SPEC.md section 3)::

    data/golden/<run>/index.json     {"format":"vjepa2-golden-v1","meta":{...},"tensors":{...}}
    data/golden/<run>/inputs.json    {"format":"vjepa2-inputs-v1","tensors":{...}}
    data/golden/<run>/inputs.bin
    data/golden/<run>/<output>.bin   one float32 C-order file per output

Runs (see docs/SPEC.md sections 3-6 and results/golden_manifest.md):

  ops/rope_basic, rope_dup, rope_3d, rope_action, sdpa_bool, conv3d, ln, gelu, mlp
  enc_vitl_256         vitl, clip [1,3,16,256,256], out + tr.* layers (N=2048)
  enc_vitl_masked      vitl, clip [2,3,8,256,256], mask_ctx [2,512] arange, out
  enc_vitl_small_layers vitl, clip [1,3,4,128,128], out + tr.* layers (N=128)
  enc_vitl_128in       same but distinct seed / explicit grid-scaling meta
  enc_vitg_256         vitg, clip [1,3,16,256,256], out only (layer volume too big)
  enc_vitg_64f_256     vitg, clip [1,3,64,256,256] (N=8192), out only, fp32
  enc_vitg_384_16f     vitg384, clip [1,3,16,384,384] (N=4608), out only, fp32
  pred_vitl            vitl encoder + pretrain predictor, clip [2,3,16,256,256],
                       mask_ctx=arange(1024), mask_tgt=arange(1024,2048)
  ac_vitg              ac vitg, franka clip [1,3,8,256,256], actions/states [1,7,7]
  ac_layers            ac vitg, clip [1,3,2,256,256] (T=2, 256px), per-layer dumps
  enc_vitl_bf16        vitl weights+input cast bf16, out dumped fp32

All random inputs use ``torch.Generator`` with fixed seeds (never the global RNG).

Usage::

    python tools/prepare_samples.py           # samples + preprocessing self-check
    python tools/export_golden.py             # write data/golden/* (needs data/weights)
    python tools/export_golden.py --verify    # reload weights, recompute, max|d|<1e-6
    python tools/export_golden.py --manifest-md results/golden_manifest.md
    python tools/export_golden.py --list
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import shutil
import sys
import time
import types
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

_THIS = Path(__file__).resolve()
ROOT = _THIS.parents[1]                              # <workspace>/vjepa2_cpp
WORKSPACE = ROOT.parent
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import vjepa2_ref as R  # noqa: E402  (inserts the reference repo into sys.path)
import prepare_samples as PS  # noqa: E402

from src.masks.utils import apply_masks  # noqa: E402
from src.models.utils.modules import rotate_queries_or_keys  # noqa: E402

GOLDEN_DIR = ROOT / "data" / "golden"
WEIGHTS_DIR = ROOT / "data" / "weights"
SAMPLES_DIR = ROOT / "data" / "samples"

FORMAT_OUT = "vjepa2-golden-v1"
FORMAT_IN = "vjepa2-inputs-v1"
VERIFY_ATOL = 1e-6

# `pred.proj`: dump the *input* of predictor_proj (docs/SPEC.md section 5 says the
# tokens are already un-sorted into target order before proj).  Set to False to
# dump the projection output instead (then pred.proj == out).
PRED_PROJ_DUMP_INPUT = True

OPS_CASES = [
    "rope_basic", "rope_dup", "rope_3d", "rope_action", "sdpa_bool",
    "conv3d", "ln", "gelu", "mlp",
]

# run groups loaded together (one weight bundle stays resident at a time)
GROUPS = [
    ("ops", ["ops/" + c for c in OPS_CASES]),
    ("vitl", [
        "enc_vitl_256", "enc_vitl_masked", "enc_vitl_small_layers",
        "enc_vitl_128in", "pred_vitl", "enc_vitl_bf16",
    ]),
    ("vitg", ["enc_vitg_256", "enc_vitg_64f_256"]),
    ("vitg384", ["enc_vitg_384_16f"]),
    ("ac", ["ac_vitg", "ac_layers"]),
]
RUN_NAMES = [r for _, runs in GROUPS for r in runs]


def log(msg: str) -> None:
    print(f"[export_golden {time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ---------------------------------------------------------------------------
# run writer
# ---------------------------------------------------------------------------
class GoldenRun:
    """Collects inputs/outputs of one run and writes the SPEC section 3 layout."""

    def __init__(self, name: str, kind: str, weights: str | None, config: dict, meta_extra: dict | None = None):
        self.name = name
        self.kind = kind
        self.weights = weights
        self.config = config
        self.meta_extra = dict(meta_extra or {})
        self.inputs: dict[str, tuple[torch.Tensor, str]] = {}
        self.outputs: dict[str, torch.Tensor] = {}

    # -- data ---------------------------------------------------------------
    def add_input(self, name: str, tensor: torch.Tensor, dtype: str | None = None) -> None:
        t = tensor.detach().cpu().contiguous()
        if dtype is None:
            dtype = "int32" if t.dtype in (torch.int32, torch.int64) else "float32"
        if dtype == "int32":
            t = t.to(torch.int32)
        elif dtype == "float32":
            t = t.to(torch.float32)
        else:
            raise ValueError(f"unsupported input dtype {dtype}")
        self.inputs[name] = (t, dtype)

    def add_output(self, name: str, tensor: torch.Tensor) -> None:
        self.outputs[name] = tensor.detach().to(torch.float32).cpu().contiguous()

    # -- write --------------------------------------------------------------
    def _meta(self) -> dict:
        meta = {
            "kind": self.kind,
            "weights": self.weights,
            "config": self.config,
            "argv": " ".join([Path(sys.argv[0]).name] + sys.argv[1:]),
        }
        meta.update(self.meta_extra)
        return meta

    def save(self) -> dict:
        run_dir = GOLDEN_DIR / self.name
        run_dir.mkdir(parents=True, exist_ok=True)
        # drop stale files from a previous (possibly different) export
        for p in run_dir.iterdir():
            if p.is_file():
                p.unlink()

        inputs_meta = {}
        offset = 0
        with open(run_dir / "inputs.bin", "wb") as fh:
            for name, (t, dtype) in self.inputs.items():
                raw = t.numpy().tobytes()
                inputs_meta[name] = {
                    "file": "inputs.bin",
                    "offset": int(offset),
                    "shape": [int(s) for s in t.shape],
                    "dtype": dtype,
                }
                fh.write(raw)
                offset += len(raw)

        tensors_meta = {}
        for name, t in self.outputs.items():
            fname = name + ".bin"
            (run_dir / fname).write_bytes(t.numpy().tobytes())
            tensors_meta[name] = {
                "file": fname,
                "shape": [int(s) for s in t.shape],
                "dtype": "float32",
            }

        (run_dir / "index.json").write_text(
            json.dumps({"format": FORMAT_OUT, "meta": self._meta(), "tensors": tensors_meta}, indent=1),
            encoding="utf-8",
        )
        (run_dir / "inputs.json").write_text(
            json.dumps({"format": FORMAT_IN, "tensors": inputs_meta}, indent=1), encoding="utf-8"
        )
        # per-run reproduction command (Lead request: one cmd.txt inside every golden dir)
        (run_dir / "cmd.txt").write_text(
            f"# {self.name}\n"
            f"cd vjepa2_cpp\n"
            f"python tools/export_golden.py --only {self.name}\n"
            f"python tools/export_golden.py --verify --only {self.name}\n"
            f"# full argv of the export process that wrote this directory:\n"
            f"# {self._meta()['argv']}\n",
            encoding="utf-8",
        )
        total = sum(int(np.prod(s["shape"])) * 4 for s in tensors_meta.values())
        total += offset
        return {"run": self.name, "bytes": total, "n_inputs": len(inputs_meta), "n_outputs": len(tensors_meta)}


# ---------------------------------------------------------------------------
# weight bundles
# ---------------------------------------------------------------------------
_CACHE: dict[str, "Bundle"] = {}


class Bundle:
    def __init__(self, kind, weights_name, models, info, config):
        self.kind = kind
        self.weights_name = weights_name
        self.models = models
        self.info = info
        self.config = config

    @property
    def enc(self):
        return self.models.get("target_encoder") or self.models["encoder"]

    @property
    def pred(self):
        return self.models["predictor"]


def _expected_keys(models: dict) -> int:
    n = 0
    for module in models.values():
        n += sum(1 for k in module.state_dict() if "pos_embed" not in k)
    return n


def _strict_assign(models: dict, bin_path: Path, json_path: Path) -> dict:
    """Strictly load the exported manifest into the reference modules.

    ``vjepa2_ref.assign_manifest`` streams tensor-by-tensor (peak RAM ~= model),
    raises on any missing/shape-mismatched key, and returns counters.  We
    additionally assert that *every* parameter we are going to run was loaded.
    """
    expected = _expected_keys(models)
    stats = R.assign_manifest(models, bin_path, json_path, strict=True)
    if stats["skipped"] != 0:
        raise RuntimeError(f"manifest {json_path.name} did not cover {stats['skipped']} model keys: "
                           f"{stats.get('missing_keys')}")
    if stats["loaded"] != expected:
        raise RuntimeError(f"loaded {stats['loaded']} keys but expected {expected} for {list(models)}")
    return {"loaded": stats["loaded"], "expected": expected,
            "extra_in_manifest": stats["extra_in_manifest"]}


def get_bundle(kind: str, require_weights: bool = True) -> Bundle:
    if kind in _CACHE:
        return _CACHE[kind]
    t0 = time.time()
    if kind == "vitl":
        enc = R.build_encoder("vitl")
        pred = R.build_predictor("vitl")
        models = {"target_encoder": enc, "predictor": pred}
        weights_name = "vitl"
        config = {"encoder": R.encoder_config("vitl"), "predictor": R.predictor_config("vitl")}
    elif kind == "vitg":
        enc = R.build_encoder("vitg")
        models = {"target_encoder": enc}
        weights_name = "vitg"
        config = {"encoder": R.encoder_config("vitg")}
    elif kind == "vitg384":
        enc = R.build_encoder("vitg", img_size=384)
        models = {"target_encoder": enc}
        weights_name = "vitg384"
        config = {"encoder": R.encoder_config("vitg", img_size=384)}
    elif kind == "ac":
        enc, pred = R.build_ac("vitg")
        models = {"encoder": enc, "predictor": pred}
        weights_name = "ac_vitg"
        config = {
            "encoder": R.encoder_config("vitg"),
            "predictor": R.ac_predictor_config("vitg"),
        }
    else:
        raise ValueError(f"unknown bundle kind {kind!r}")

    bin_path = WEIGHTS_DIR / f"{weights_name}.bin"
    json_path = WEIGHTS_DIR / f"{weights_name}.json"
    if bin_path.exists() and json_path.exists():
        stats = _strict_assign(models, bin_path, json_path)
        wmeta = R.read_manifest(json_path).get("meta", {})
        info = {
            "weights": f"{weights_name}.bin",
            "weights_mode": "manifest",
            "weights_seed": wmeta.get("seed"),
            "weights_kind": wmeta.get("kind"),
            "keys_loaded": stats["loaded"],
            "keys_expected": stats["expected"],
            "extra_in_manifest": stats["extra_in_manifest"],
        }
        log(f"bundle {kind}: loaded {stats['loaded']} tensors from {weights_name}.bin "
            f"(seed={wmeta.get('seed')}, {time.time()-t0:.1f}s)")
    else:
        if require_weights:
            raise FileNotFoundError(
                f"missing weight manifest {bin_path}/{json_path}; run tools/export_weights.py first "
                f"(or pass --allow-direct-build to develop without it)"
            )
        info = {
            "weights": f"{weights_name}.bin (MISSING -> direct-build)",
            "weights_mode": "direct-build",
            "weights_seed": R.DEFAULT_SEED,
            "keys_loaded": 0,
            "keys_expected": _expected_keys(models),
            "extra_in_manifest": 0,
        }
        log(f"bundle {kind}: WARNING weights missing, using direct-build random init ({time.time()-t0:.1f}s)")

    bundle = Bundle(kind, weights_name, models, info, config)
    _CACHE[kind] = bundle
    return bundle


def release_bundle(kind: str) -> None:
    bundle = _CACHE.pop(kind, None)
    if bundle is not None:
        del bundle.models
        del bundle
        gc.collect()


# ---------------------------------------------------------------------------
# official-module forwards (replicating the upstream forward loops exactly)
# ---------------------------------------------------------------------------
def encoder_forward(model, x: torch.Tensor, masks: torch.Tensor | list | None = None,
                    collect: dict | None = None) -> torch.Tensor:
    """Exact replica of ``VisionTransformer.forward`` with optional layer capture.

    ``collect`` receives the outputs of patch_embed / every block / final norm.
    """
    patch = int(model.patch_size)
    tubelet = int(model.tubelet_size)
    if x.ndim == 4:
        _, _, Hh, Ww = x.shape
        T = 1
    else:
        _, _, Tt, Hh, Ww = x.shape
        T = Tt // tubelet
    Hp = Hh // patch
    Wp = Ww // patch

    x = model.patch_embed(x)
    if collect is not None:
        collect["tr.patch_embed"] = x

    mask_cat = None
    if masks is not None:
        mlist = masks if isinstance(masks, (list, tuple)) else [masks]
        x = apply_masks(x, list(mlist))
        mask_cat = torch.cat(list(mlist), dim=0)

    for i, blk in enumerate(model.blocks):
        x = blk(x, mask=mask_cat, attn_mask=None, T=T, H_patches=Hp, W_patches=Wp)
        if collect is not None:
            collect[f"tr.block.{i:02d}"] = x

    x = model.norm(x)
    if collect is not None:
        collect["tr.norm"] = x
    return x


def _hook(module, name: str, store: dict, take_output: bool = True):
    def fn(_m, inputs, output):
        store[name] = output if take_output else inputs[0]
    return module.register_forward_hook(fn)


def predictor_forward(model, x_ctx: torch.Tensor, mask_ctx: torch.Tensor, mask_tgt: torch.Tensor,
                      mask_index: int = 1, collect: dict | None = None) -> torch.Tensor:
    """Call the official pretrain predictor, optionally capturing per-layer tensors."""
    hooks = []
    store: dict = {}
    if collect is not None:
        hooks.append(_hook(model.predictor_embed, "pred.predictor_embed", store))
        for i, blk in enumerate(model.predictor_blocks):
            hooks.append(_hook(blk, f"pred.block.{i:02d}", store))
        hooks.append(_hook(model.predictor_norm, "pred.norm", store))
        hooks.append(_hook(model.predictor_proj, "pred.proj", store, take_output=not PRED_PROJ_DUMP_INPUT))
    try:
        out = model(x_ctx, [mask_ctx], [mask_tgt], mask_index=mask_index)
    finally:
        for h in hooks:
            h.remove()
    if collect is not None:
        collect.update(store)
    return out


def ac_predictor_forward(model, x: torch.Tensor, actions: torch.Tensor, states: torch.Tensor,
                         collect: dict | None = None) -> torch.Tensor:
    """Call the official AC predictor, optionally capturing per-layer tensors."""
    hooks = []
    store: dict = {}
    if collect is not None:
        # Lead-frozen semantics: ac.predictor_embed is the *block-0 input*, i.e. the
        # predictor_embed output with the action/state tokens concatenated
        # -> [B, T*(2+HW), predictor_embed_dim].
        hooks.append(_hook(model.predictor_blocks[0], "ac.predictor_embed", store, take_output=False))
        for i, blk in enumerate(model.predictor_blocks):
            hooks.append(_hook(blk, f"ac.block.{i:02d}", store))
        hooks.append(_hook(model.predictor_norm, "ac.norm", store))
        hooks.append(_hook(model.predictor_proj, "ac.proj", store))
    try:
        out = model(x, actions, states)
    finally:
        for h in hooks:
            h.remove()
    if collect is not None:
        collect.update(store)
    return out


def ac_encode_frames(enc, clip: torch.Tensor) -> torch.Tensor:
    """Official AC single-frame encoding (SPEC section 6.13).

    [B,3,T,H,W] -> per-frame [B,3,1,H,W] -> repeat along T (tubelet=2) -> encode
    -> [B, T*HW, D].  Matches ``notebooks/utils/world_model_wrapper.py::encode``.
    """
    B, C, T, Hh, Ww = clip.shape
    outs = []
    for t in range(T):
        f = clip[:, :, t:t + 1].repeat(1, 1, 2, 1, 1)
        outs.append(enc(f))
    return torch.cat(outs, dim=1)


def _no_grad():
    return torch.no_grad()


# ---------------------------------------------------------------------------
# ops runs (definitions per the Lead's frozen spec message)
# ---------------------------------------------------------------------------
def run_ops(case: str) -> GoldenRun:
    def run(name: str, config: dict, meta_extra: dict | None = None) -> GoldenRun:
        return GoldenRun(f"ops/{name}", kind="ops", weights=None, config=config, meta_extra=meta_extra)

    if case == "rope_basic":
        r = run("rope_basic", {"case": "rope_basic", "B": 2, "heads": 2, "N": 5, "D": 8})
        x = R.randn([2, 2, 5, 8], seed=2001)
        pos = torch.arange(5, dtype=torch.float32)
        r.add_input("x", x)
        r.add_input("pos", pos)
        r.add_output("y", rotate_queries_or_keys(x, pos))
        return r

    if case == "rope_dup":
        r = run("rope_dup", {"case": "rope_dup", "B": 1, "heads": 1, "N": 4, "D": 8,
                             "note": "repeat-bug check: freq duplicated as [f0..f3,f0..f3]"})
        x = R.randn([1, 1, 4, 8], seed=2002)
        pos = torch.arange(4, dtype=torch.float32)
        r.add_input("x", x)
        r.add_input("pos", pos)
        r.add_output("y", rotate_queries_or_keys(x, pos))
        return r

    if case == "rope_3d":
        N, Hd, Wd, grid = 6, 3, 2, 4
        r = run("rope_3d", {"case": "rope_3d", "H": Hd, "W": Wd, "grid_size": grid, "N": N,
                            "head_dim": 60, "rot_dim": 20,
                            "note": "h *= grid_size/H, w *= grid_size/W; ids -> (frame,h,w)"},
                {"H": Hd, "W": Wd, "grid_size": grid})
        q = R.randn([1, 2, N, 60], seed=2003)
        ids = torch.arange(N, dtype=torch.int64)
        tokens_per_frame = Hd * Wd
        frame = (ids // tokens_per_frame)
        hpos = ((ids % tokens_per_frame) // Wd).to(torch.float32) * (grid / Hd)
        wpos = (ids % Wd).to(torch.float32) * (grid / Wd)
        qd = rotate_queries_or_keys(q[..., 0:20], frame.to(torch.float32))
        qh = rotate_queries_or_keys(q[..., 20:40], hpos)
        qw = rotate_queries_or_keys(q[..., 40:60], wpos)
        y = torch.cat([qd, qh, qw], dim=-1)
        r.add_input("q", q)
        r.add_input("ids", ids)
        r.add_output("y", y)
        return r

    if case == "rope_action":
        T = 3
        r = run("rope_action", {"case": "rope_action", "T": T, "heads": 2, "D": 64,
                                "rot_dim": 20, "note": "AC action tokens: 1D temporal RoPE on first 20 dims"},
                {"T": T})
        q = R.randn([1, 2, T, 64], seed=2004)
        pos = torch.arange(T, dtype=torch.float32)
        y = torch.cat([rotate_queries_or_keys(q[..., :20], pos), q[..., 20:]], dim=-1)
        r.add_input("q", q)
        r.add_output("y", y)
        return r

    if case == "sdpa_bool":
        N = 7
        r = run("sdpa_bool", {"case": "sdpa_bool", "B": 1, "heads": 3, "N": N, "D": 8,
                              "note": "bool mask, True=visible, mask=tril(ones)"},
                {"N": N})
        q = R.randn([1, 3, N, 8], seed=2005)
        k = R.randn([1, 3, N, 8], seed=2006)
        v = R.randn([1, 3, N, 8], seed=2007)
        mask_bool = torch.tril(torch.ones(N, N, dtype=torch.bool))
        y = F.scaled_dot_product_attention(q, k, v, attn_mask=mask_bool)
        r.add_input("q", q)
        r.add_input("k", k)
        r.add_input("v", v)
        r.add_input("mask", mask_bool.to(torch.int32))
        r.add_output("y", y)
        return r

    if case == "conv3d":
        r = run("conv3d", {"case": "conv3d", "kernel": [2, 16, 16], "stride": [2, 16, 16],
                           "note": "patch-embed Conv3d"},
                {"kernel": [2, 16, 16], "stride": [2, 16, 16]})
        x = R.randn([1, 3, 4, 32, 32], seed=2006)
        w = R.randn([8, 3, 2, 16, 16], seed=2007) * 0.02
        b = R.randn([8], seed=2008) * 0.02
        y = F.conv3d(x, w, b, stride=(2, 16, 16), padding=0)
        r.add_input("x", x)
        r.add_input("weight", w)
        r.add_input("bias", b)
        r.add_output("y", y)
        return r

    if case == "ln":
        eps = 1e-6
        r = run("ln", {"case": "ln", "eps": eps}, {"eps": eps})
        x = R.randn([2, 5, 16], seed=2009)
        w = R.randn([16], seed=2010)
        b = R.randn([16], seed=2011)
        y = F.layer_norm(x, (16,), w, b, eps)
        r.add_input("x", x)
        r.add_input("weight", w)
        r.add_input("bias", b)
        r.add_output("y", y)
        return r

    if case == "gelu":
        r = run("gelu", {"case": "gelu", "approx": "none", "note": "exact erf GELU"})
        x = R.randn([3, 7, 16], seed=2012)
        r.add_input("x", x)
        r.add_output("y", F.gelu(x))
        return r

    if case == "mlp":
        r = run("mlp", {"case": "mlp", "in_features": 32, "hidden_features": 64, "out_features": 32,
                        "note": "Linear-GELU-Linear, dropout=0"})
        x = R.randn([2, 4, 32], seed=2013)
        fc1w = R.randn([64, 32], seed=2014) * 0.02
        fc1b = R.randn([64], seed=2015) * 0.02
        fc2w = R.randn([32, 64], seed=2016) * 0.02
        fc2b = R.randn([32], seed=2017) * 0.02
        y = F.linear(F.gelu(F.linear(x, fc1w, fc1b)), fc2w, fc2b)
        r.add_input("x", x)
        r.add_input("fc1.weight", fc1w)
        r.add_input("fc1.bias", fc1b)
        r.add_input("fc2.weight", fc2w)
        r.add_input("fc2.bias", fc2b)
        r.add_output("y", y)
        return r

    raise KeyError(f"unknown ops case {case!r}")


# ---------------------------------------------------------------------------
# encoder runs
# ---------------------------------------------------------------------------
def run_encode(bundle: Bundle, name: str, clip: torch.Tensor, layers: bool,
               meta_extra: dict, weights_label: str | None = None,
               ref_check: bool = True) -> GoldenRun:
    enc = bundle.enc
    run = GoldenRun(
        name, kind="encode",
        weights=weights_label or f"{bundle.weights_name}.bin",
        config=bundle.config["encoder"],
        meta_extra=dict(meta_extra, **bundle.info),
    )
    collect = {} if layers else None
    with _no_grad():
        out = encoder_forward(enc, clip, masks=None, collect=collect)
        if ref_check:
            # cross-check against the untouched official forward
            ref = enc(clip)
            max_delta = float((out - ref).abs().max().item())
            if max_delta > 1e-6:
                raise AssertionError(f"{name}: replicated forward differs from official model(): {max_delta}")
        else:
            log(f"{name}: ref_check skipped (heavy run); forward replica is the official loop")
    run.add_input("clip", clip)
    if collect:
        for k in ["tr.patch_embed"] + [f"tr.block.{i:02d}" for i in range(len(enc.blocks))] + ["tr.norm"]:
            run.add_output(k, collect[k])
    run.add_output("out", out)
    return run


def run_enc_vitl_256(bundle: Bundle) -> GoldenRun:
    clip = R.randn([1, 3, 16, 256, 256], seed=1001)
    return run_encode(bundle, "enc_vitl_256", clip, layers=True, meta_extra={
        "seed": 1001, "tokens": int(clip.shape[2] // 2 * (clip.shape[3] // 16) ** 2),
        "dump_layers": True,
    })


def run_enc_vitl_masked(bundle: Bundle) -> GoldenRun:
    clip = R.randn([2, 3, 8, 256, 256], seed=1002)
    N = (clip.shape[2] // 2) * (clip.shape[3] // 16) * (clip.shape[4] // 16)   # 4*256 = 1024
    K = N // 2                                                                # 512
    mask_ctx = torch.arange(K, dtype=torch.int64).unsqueeze(0).repeat(clip.shape[0], 1).contiguous()
    enc = bundle.enc
    run = GoldenRun("enc_vitl_masked", kind="encode", weights=f"{bundle.weights_name}.bin",
                    config=R.encoder_config("vitl"),
                    meta_extra=dict(bundle.info, seed=1002, N=N, K=K,
                                    mask_desc="first K tokens, ascending (arange(K) per batch row)",
                                    tokens=int(K)))
    with _no_grad():
        out = encoder_forward(enc, clip, masks=[mask_ctx])
        ref = enc(clip, masks=[mask_ctx])
    max_delta = float((out - ref).abs().max().item())
    if max_delta > 1e-6:
        raise AssertionError(f"enc_vitl_masked: replicated forward differs from official model(): {max_delta}")
    run.add_input("clip", clip)
    run.add_input("mask_ctx", mask_ctx)
    run.add_output("out", out)
    return run


def run_enc_vitl_small_layers(bundle: Bundle, name: str = "enc_vitl_small_layers", seed: int = 1003) -> GoldenRun:
    clip = R.randn([1, 3, 4, 128, 128], seed=seed)
    return run_encode(bundle, name, clip, layers=True, meta_extra={
        "seed": seed,
        "model_img_size": 256,
        "input_res": 128,
        "grid_size": 16,
        "tokens": int(clip.shape[2] // 2 * (clip.shape[3] // 16) ** 2),
        "note": "model built with img_size=256 (grid_size=16), input 128px. Official encoder "
                "RoPEAttention does NOT scale h/w by grid_size/H (only ACRoPEAttention does, and its "
                "factor is 16/16=1 here); positions are plain H_patches/W_patches based.",
        "dump_layers": True,
    })


# ---------------------------------------------------------------------------
# predictor run
# ---------------------------------------------------------------------------
def run_pred_vitl(bundle: Bundle) -> GoldenRun:
    enc, pred = bundle.enc, bundle.pred
    clip = R.randn([2, 3, 16, 256, 256], seed=1006)              # N = 8*256 = 2048
    N = (clip.shape[2] // 2) * (clip.shape[3] // 16) * (clip.shape[4] // 16)
    half = N // 2                                                # 1024
    B = clip.shape[0]
    mask_ctx = torch.arange(0, half, dtype=torch.int64).unsqueeze(0).repeat(B, 1).contiguous()
    mask_tgt = torch.arange(half, N, dtype=torch.int64).unsqueeze(0).repeat(B, 1).contiguous()
    mask_index = torch.tensor([1], dtype=torch.int32)

    run = GoldenRun("pred_vitl", kind="predict", weights=f"{bundle.weights_name}.bin",
                    config={"encoder": R.encoder_config("vitl"),
                            "predictor": R.predictor_config("vitl")},
                    meta_extra=dict(bundle.info, seed=1006, N=N, N_ctx=half, N_tgt=N - half,
                                    mask_desc="mask_ctx=arange(N/2), mask_tgt=arange(N/2,N), 50/50 monotonic",
                                    mask_index=1,
                                    x_ctx_note="x_ctx = target_encoder(clip, masks=[mask_ctx]), not normalized"))
    with _no_grad():
        x_ctx = encoder_forward(enc, clip, masks=[mask_ctx])
        collect: dict = {}
        out = predictor_forward(pred, x_ctx, mask_ctx, mask_tgt, mask_index=1, collect=collect)
        ref = pred(x_ctx, [mask_ctx], [mask_tgt], mask_index=1)
    max_delta = float((out - ref).abs().max().item())
    if max_delta > 1e-6:
        raise AssertionError(f"pred_vitl: hooked predictor differs from official forward: {max_delta}")

    run.add_input("clip", clip)
    run.add_input("x_ctx", x_ctx)
    run.add_input("mask_ctx", mask_ctx)
    run.add_input("mask_tgt", mask_tgt)
    run.add_input("mask_index", mask_index)
    for k in ["pred.predictor_embed"] + [f"pred.block.{i:02d}" for i in range(len(pred.predictor_blocks))] \
            + ["pred.norm", "pred.proj"]:
        run.add_output(k, collect[k])
    run.add_output("out", out)
    return run


# ---------------------------------------------------------------------------
# AC runs
# ---------------------------------------------------------------------------
def _ac_common_outputs(run: GoldenRun, enc, pred, clip, actions, states, layers: bool):
    HW = (clip.shape[3] // 16) * (clip.shape[4] // 16)
    D = int(enc.embed_dim)
    with _no_grad():
        h = ac_encode_frames(enc, clip)                    # [B, T*HW, D]
        h_norm = F.layer_norm(h, (D,))
        T = clip.shape[2]
        x_ctx = h_norm[:, : (T - 1) * HW]
        collect = {} if layers else None
        pred_out = ac_predictor_forward(pred, x_ctx, actions, states, collect=collect)
        pred_norm = F.layer_norm(pred_out, (D,))
        target = h_norm[:, HW:]
        loss = (pred_norm - target).abs().mean().reshape(1)
        pred_next = pred_out[:, :HW]
    run.add_output("h", h)
    run.add_output("h_norm", h_norm)
    run.add_output("pred", pred_out)
    run.add_output("pred_norm", pred_norm)
    run.add_output("loss_l1", loss)
    run.add_output("pred_next", pred_next)
    if layers:
        for i in range(len(pred.predictor_blocks)):
            run.add_output(f"ac.block.{i:02d}", collect[f"ac.block.{i:02d}"])
        run.add_output("ac.predictor_embed", collect["ac.predictor_embed"])
        run.add_output("ac.norm", collect["ac.norm"])
        run.add_output("ac.proj", collect["ac.proj"])
    return pred_out, h, h_norm, pred_norm, loss


def run_ac_vitg(bundle: Bundle) -> GoldenRun:
    enc, pred = bundle.enc, bundle.pred
    clip_np = PS.franka_clip_8x256()                      # [1,3,8,256,256] float32
    actions_np, states_np = PS.franka_actions_states()    # [1,7,7]
    clip = torch.from_numpy(clip_np).to(torch.float32)
    actions = torch.from_numpy(actions_np).to(torch.float32)
    states = torch.from_numpy(states_np).to(torch.float32)

    run = GoldenRun("ac_vitg", kind="ac", weights=f"{bundle.weights_name}.bin",
                    config={"encoder": R.encoder_config("vitg"),
                            "predictor": R.ac_predictor_config("vitg")},
                    meta_extra=dict(bundle.info,
                                    source="notebooks/franka_example_traj.npz",
                                    source_frames=PS.T_REAL,
                                    tiling="frame t uses source frame t % 2 (npz has only 2 frames)",
                                    clip_shape=[int(s) for s in clip.shape],
                                    actions_shape=[int(s) for s in actions.shape],
                                    states_shape=[int(s) for s in states.shape],
                                    actions_rule="poses_to_diff(dxyz, deuler xyz rad, dgripper), numpy impl",
                                    normalize_reps=True,
                                    h_note="h = per-frame encoder output (single frame repeated along T), NOT normalized",
                                    loss_note="mean(|LN(pred) - h_norm[:,HW:]|), L1, reduce all"))
    run.add_input("clip", clip)
    run.add_input("actions", actions)
    run.add_input("states", states)
    _ac_common_outputs(run, enc, pred, clip, actions, states, layers=False)
    return run


def run_ac_layers(bundle: Bundle) -> GoldenRun:
    """T=2, 256px (grid 16x16, HW=256): same model config as ac_vitg (img_size=256)."""
    enc, pred = bundle.enc, bundle.pred
    clip_np = PS.franka_clip_8x256()[:, :, :2]            # [1,3,2,256,256]
    actions_np, states_np = PS.franka_actions_states()    # [1,7,7]
    clip = torch.from_numpy(np.ascontiguousarray(clip_np)).to(torch.float32)
    actions = torch.from_numpy(np.ascontiguousarray(actions_np[:, :1])).to(torch.float32)
    states = torch.from_numpy(np.ascontiguousarray(states_np[:, :1])).to(torch.float32)

    run = GoldenRun("ac_layers", kind="ac", weights=f"{bundle.weights_name}.bin",
                    config={"encoder": R.encoder_config("vitg"),
                            "predictor": R.ac_predictor_config("vitg")},
                    meta_extra=dict(bundle.info,
                                    T=2, HW=256, input_res=256,
                                    note="per-layer gate run: T=2 frames, 256px (grid 16, HW=256); "
                                         "predictor gets T-1=1 frame -> 516 tokens",
                                    source="notebooks/franka_example_traj.npz first 2 frames",
                                    dump_layers=True))
    run.add_input("clip", clip)
    run.add_input("actions", actions)
    run.add_input("states", states)
    _ac_common_outputs(run, enc, pred, clip, actions, states, layers=True)
    return run


# ---------------------------------------------------------------------------
# bf16 run
# ---------------------------------------------------------------------------
def run_enc_vitl_bf16(bundle: Bundle) -> GoldenRun:
    import copy

    enc_bf = copy.deepcopy(bundle.enc).to(torch.bfloat16).eval()
    clip_f32 = R.randn([1, 3, 16, 256, 256], seed=1001)
    clip_bf = clip_f32.to(torch.bfloat16)
    run = GoldenRun("enc_vitl_bf16", kind="encode", weights=f"{bundle.weights_name}.bin",
                    config=R.encoder_config("vitl"),
                    meta_extra=dict(bundle.info, seed=1001, dtype="bf16",
                                    input_dtype="bf16",
                                    note="weights and input cast to bfloat16, output dumped as float32; "
                                         "input tensor stored as float32 of the bf16 values"))
    with _no_grad():
        out = encoder_forward(enc_bf, clip_bf)
    run.add_input("clip", clip_bf.to(torch.float32), dtype="float32")
    run.add_output("out", out)
    del enc_bf
    gc.collect()
    return run


# ---------------------------------------------------------------------------
# dispatch
# ---------------------------------------------------------------------------
def build_run(run_name: str) -> GoldenRun:
    if run_name.startswith("ops/"):
        return run_ops(run_name.split("/", 1)[1])
    if run_name == "enc_vitl_256":
        return run_enc_vitl_256(get_bundle("vitl"))
    if run_name == "enc_vitl_masked":
        return run_enc_vitl_masked(get_bundle("vitl"))
    if run_name == "enc_vitl_small_layers":
        return run_enc_vitl_small_layers(get_bundle("vitl"))
    if run_name == "enc_vitl_128in":
        return run_enc_vitl_small_layers(get_bundle("vitl"), name="enc_vitl_128in", seed=1004)
    if run_name == "enc_vitl_bf16":
        return run_enc_vitl_bf16(get_bundle("vitl"))
    if run_name == "pred_vitl":
        return run_pred_vitl(get_bundle("vitl"))
    if run_name == "enc_vitg_256":
        bundle = get_bundle("vitg")
        clip = R.randn([1, 3, 16, 256, 256], seed=1005)
        return run_encode(bundle, "enc_vitg_256", clip, layers=False, meta_extra={
            "seed": 1005,
            "tokens": 2048,
            "dump_layers": False,
            "note": "layer dumps skipped for vitg to keep the golden volume small (out only); "
                    "per-layer coverage is provided by the vitl runs",
        })
    if run_name == "enc_vitg_64f_256":
        bundle = get_bundle("vitg")
        clip = R.randn([1, 3, 64, 256, 256], seed=1006)
        return run_encode(bundle, "enc_vitg_64f_256", clip, layers=False, ref_check=False, meta_extra={
            "seed": 1006,
            "clip_shape": [int(s) for s in clip.shape],
            "N": 32 * 16 * 16,
            "tokens": 32 * 16 * 16,
            "dump_layers": False,
            "note": "64-frame stress case of the task test matrix; out only",
        })
    if run_name == "enc_vitg_384_16f":
        bundle = get_bundle("vitg384")
        clip = R.randn([1, 3, 16, 384, 384], seed=1007)
        return run_encode(bundle, "enc_vitg_384_16f", clip, layers=False, ref_check=False, meta_extra={
            "seed": 1007,
            "clip_shape": [int(s) for s in clip.shape],
            "N": 8 * 24 * 24,
            "tokens": 8 * 24 * 24,
            "model_img_size": 384,
            "input_res": 384,
            "dump_layers": False,
            "note": "vitg-384 weights (manifest), 16 frames at 384px; out only",
        })
    if run_name == "ac_vitg":
        return run_ac_vitg(get_bundle("ac"))
    if run_name == "ac_layers":
        return run_ac_layers(get_bundle("ac"))
    raise KeyError(f"unknown run {run_name!r}")


def group_of(run_name: str) -> str:
    for g, runs in GROUPS:
        if run_name in runs:
            return g
    raise KeyError(run_name)


# ---------------------------------------------------------------------------
# export / verify
# ---------------------------------------------------------------------------
def write_samples_from_runs(runs: dict[str, GoldenRun]) -> None:
    """Mirror a few golden inputs into data/samples for the C++ demos."""
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)

    def save(name: str, t: torch.Tensor) -> None:
        (SAMPLES_DIR / name).write_bytes(t.detach().cpu().contiguous().numpy().tobytes())

    enc = runs.get("enc_vitl_256")
    if enc is not None:
        save("clip_16x256.bin", enc.inputs["clip"][0])
    pred = runs.get("pred_vitl")
    if pred is not None:
        save("mask_ctx.bin", pred.inputs["mask_ctx"][0])
        save("mask_tgt.bin", pred.inputs["mask_tgt"][0])
    # actions/states/clip_8x256 written by tools/prepare_samples.py


def export(run_names: list[str], allow_direct_build: bool = False) -> list[dict]:
    infos = []
    for run_name in run_names:
        t0 = time.time()
        _ensure_group_bundle(run_name, allow_direct_build)
        run = build_run(run_name)
        info = run.save()
        info["seconds"] = round(time.time() - t0, 2)
        infos.append(info)
        log(f"run {run_name:30s} wrote {info['n_outputs']:3d} outputs / {info['bytes']/1e6:8.2f} MB "
            f"({info['seconds']:.1f}s)")
        # keep samples in sync
        if run_name in ("enc_vitl_256", "enc_vitl_masked", "pred_vitl"):
            write_samples_from_runs({run_name: run})
    for kind in list(_CACHE):
        release_bundle(kind)
    return infos


def _group_bundle_kind(group: str) -> str:
    return {"vitl": "vitl", "vitg": "vitg", "vitg384": "vitg384", "ac": "ac", "ops": ""}[group]


def _ensure_group_bundle(run_name: str, allow_direct_build: bool) -> None:
    """Load the bundle needed by ``run_name`` and release every other one (RAM)."""
    kind = _group_bundle_kind(group_of(run_name))
    for other in list(_CACHE):
        if other != kind:
            release_bundle(other)
    if kind and kind not in _CACHE:
        get_bundle(kind, require_weights=not allow_direct_build)


def build_run_with_policy(run_name: str, allow_direct_build: bool) -> GoldenRun:
    _ensure_group_bundle(run_name, allow_direct_build)
    return build_run(run_name)


def _read_input_tensors(run_dir: Path, inputs_doc: dict) -> dict[str, np.ndarray]:
    files: dict[str, bytes] = {}
    out = {}
    for name, spec in inputs_doc["tensors"].items():
        fname = spec.get("file", "inputs.bin")
        if fname not in files:
            files[fname] = (run_dir / fname).read_bytes()
        dtype = np.int32 if spec["dtype"] == "int32" else np.float32
        n = int(np.prod(spec["shape"])) if spec["shape"] else 1
        out[name] = np.frombuffer(files[fname], dtype=dtype, count=n,
                                  offset=int(spec["offset"])).reshape(spec["shape"]).copy()
    return out


def verify(run_names: list[str], allow_direct_build: bool = False) -> int:
    failures = []
    checked = 0
    for run_name in run_names:
        t0 = time.time()
        _ensure_group_bundle(run_name, allow_direct_build)
        run = build_run(run_name)
        run_dir = GOLDEN_DIR / run_name
        index = json.loads((run_dir / "index.json").read_text(encoding="utf-8"))
        inputs_doc = json.loads((run_dir / "inputs.json").read_text(encoding="utf-8"))

        # -- inputs: shapes/dtypes on disk must match the regenerated tensors ----
        disk_inputs = _read_input_tensors(run_dir, inputs_doc)
        if set(disk_inputs) != set(run.inputs):
            failures.append(f"{run_name}: input names differ: disk={sorted(disk_inputs)} new={sorted(run.inputs)}")
        for name, (t, dtype) in run.inputs.items():
            if name not in disk_inputs:
                continue
            disk = disk_inputs[name]
            if list(disk.shape) != list(t.shape) or inputs_doc["tensors"][name]["dtype"] != dtype:
                failures.append(f"{run_name}: input {name} shape/dtype mismatch")
                continue
            new = t.numpy()
            d = float(np.max(np.abs(disk.astype(np.float64) - new.astype(np.float64)))) if disk.size else 0.0
            if d > VERIFY_ATOL:
                failures.append(f"{run_name}: input {name} value drift {d:.3e}")
        # -- outputs -----------------------------------------------------------
        if set(index["tensors"]) != set(run.outputs):
            failures.append(f"{run_name}: output names differ: disk={sorted(index['tensors'])} new={sorted(run.outputs)}")
        for name, t in run.outputs.items():
            if name not in index["tensors"]:
                continue
            spec = index["tensors"][name]
            disk = np.fromfile(run_dir / spec["file"], dtype=np.float32).reshape(spec["shape"])
            if list(disk.shape) != list(t.shape):
                failures.append(f"{run_name}: output {name} shape {spec['shape']} vs {list(t.shape)}")
                continue
            delta = float(np.max(np.abs(disk - t.numpy()))) if disk.size else 0.0
            checked += 1
            if delta > VERIFY_ATOL:
                failures.append(f"{run_name}: output {name} max|delta|={delta:.3e} > {VERIFY_ATOL}")
        log(f"verify {run_name:30s} inputs={len(run.inputs):3d} outputs={len(run.outputs):3d} "
            f"({time.time()-t0:.1f}s)")

    if failures:
        print("\n[export_golden] VERIFY FAILED:", file=sys.stderr)
        for f in failures:
            print("  -", f, file=sys.stderr)
        return 1
    print(f"[export_golden] VERIFY OK: {len(run_names)} runs, {checked} output tensors, max|delta| < {VERIFY_ATOL}")
    return 0


# ---------------------------------------------------------------------------
# manifest markdown
# ---------------------------------------------------------------------------
def _fmt_shape(shape) -> str:
    return "[" + ",".join(str(s) for s in shape) + "]"


def write_manifest_md(path: Path) -> None:
    lines = []
    lines.append("# Golden 数据清单（data/golden）")
    lines.append("")
    lines.append("本文件由 `tools/export_golden.py --manifest-md results/golden_manifest.md` 生成；")
    lines.append("每个 run 一行摘要，后面是逐 tensor 清单。格式契约见 `docs/SPEC.md` §3/§5。")
    lines.append("")
    lines.append("## 总览")
    lines.append("")
    lines.append("| run | kind | weights | weights_mode | keys_loaded | inputs | outputs | 输出体积 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    total_bytes = 0
    for run_name in RUN_NAMES:
        run_dir = GOLDEN_DIR / run_name
        if not (run_dir / "index.json").exists():
            lines.append(f"| `{run_name}` | - | - | - | - | **MISSING** |")
            continue
        index = json.loads((run_dir / "index.json").read_text(encoding="utf-8"))
        inputs_doc = json.loads((run_dir / "inputs.json").read_text(encoding="utf-8"))
        meta = index["meta"]
        nbytes = sum(int(np.prod(s["shape"])) * 4 for s in index["tensors"].values())
        total_bytes += nbytes
        nbytes += sum(int(np.prod(s["shape"])) * (4 if s["dtype"] == "float32" else 4)
                      for s in inputs_doc["tensors"].values())
        weights = meta.get("weights") or "–"
        if weights != "–":
            weights = f"`{weights}`"
        lines.append(
            f"| `{run_name}` | {meta.get('kind')} | {weights} | {meta.get('weights_mode', '–')} | "
            f"{meta.get('keys_loaded', '–')} | {len(inputs_doc['tensors'])} | "
            f"{len(index['tensors'])} | {nbytes/1e6:.1f} MB |"
        )
    lines.append("")
    lines.append(f"合计约 {total_bytes/1e6:.1f} MB（仅输出；不含 inputs.bin 冗余）。")
    lines.append("")
    lines.append("复现命令：")
    lines.append("")
    lines.append("```bash")
    lines.append("cd vjepa2_cpp")
    lines.append("PY=/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/bin/python")
    lines.append("$PY tools/prepare_samples.py            # data/samples + 预处理自检")
    lines.append("$PY tools/export_golden.py             # 生成 data/golden/*（需 data/weights 已就绪）")
    lines.append("$PY tools/export_golden.py --verify    # 重新载入权重复算，断言 max|Δ| < 1e-6")
    lines.append("```")
    lines.append("")
    lines.append("C++ 对拍（例）：")
    lines.append("")
    lines.append("```bash")
    lines.append("./build/vjepa2_encode --weights data/weights/vitl.bin --inputs-from data/golden/enc_vitl_256 \\")
    lines.append("    --compare data/golden/enc_vitl_256 --dump-layers")
    lines.append("./build/vjepa2_predict --weights data/weights/vitl.bin --inputs-from data/golden/pred_vitl \\")
    lines.append("    --compare data/golden/pred_vitl --dump-layers")
    lines.append("./build/vjepa2_ac --ckpt data/weights/ac_vitg.bin --inputs-from data/golden/ac_vitg \\")
    lines.append("    --compare data/golden/ac_vitg")
    lines.append("./build/vjepa2_ops_test --golden data/golden/ops")
    lines.append("```")
    lines.append("")
    for run_name in RUN_NAMES:
        run_dir = GOLDEN_DIR / run_name
        if not (run_dir / "index.json").exists():
            continue
        index = json.loads((run_dir / "index.json").read_text(encoding="utf-8"))
        inputs_doc = json.loads((run_dir / "inputs.json").read_text(encoding="utf-8"))
        meta = index["meta"]
        lines.append(f"## `{run_name}`")
        lines.append("")
        lines.append(f"- kind: `{meta.get('kind')}`  weights: `{meta.get('weights')}`")
        lines.append(f"- config: `{json.dumps(meta.get('config'), ensure_ascii=False)}`")
        extra = {k: v for k, v in meta.items() if k not in ("kind", "weights", "config", "argv")}
        if extra:
            lines.append(f"- meta: `{json.dumps(extra, ensure_ascii=False)}`")
        lines.append("")
        lines.append("| inputs | shape | dtype |")
        lines.append("|---|---|---|")
        for name, spec in inputs_doc["tensors"].items():
            lines.append(f"| `{name}` | {_fmt_shape(spec['shape'])} | {spec['dtype']} |")
        lines.append("")
        lines.append("| outputs | shape | dtype | MB |")
        lines.append("|---|---|---|---|")
        for name, spec in index["tensors"].items():
            mb = int(np.prod(spec["shape"])) * 4 / 1e6
            lines.append(f"| `{name}` | {_fmt_shape(spec['shape'])} | {spec['dtype']} | {mb:.2f} |")
        lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[export_golden] wrote manifest markdown to {path}")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", default="", help="comma separated run names (default: all)")
    ap.add_argument("--verify", action="store_true", help="reload weights, recompute and compare (no writes)")
    ap.add_argument("--list", action="store_true", help="list run names and exit")
    ap.add_argument("--allow-direct-build", action="store_true",
                    help="development fallback: build models from seeds when data/weights is missing")
    ap.add_argument("--manifest-md", default="", help="write markdown manifest to this path and exit")
    args = ap.parse_args(argv)

    if args.list:
        for r in RUN_NAMES:
            print(r)
        return 0
    if args.manifest_md:
        write_manifest_md(Path(args.manifest_md))
        return 0

    run_names = [r.strip() for r in args.only.split(",") if r.strip()] if args.only else list(RUN_NAMES)
    unknown = [r for r in run_names if r not in RUN_NAMES]
    if unknown:
        print(f"unknown runs: {unknown}", file=sys.stderr)
        return 2

    torch.set_grad_enabled(False)
    t0 = time.time()
    if args.verify:
        rc = verify(run_names, allow_direct_build=args.allow_direct_build)
    else:
        infos = export(run_names, allow_direct_build=args.allow_direct_build)
        total = sum(i["bytes"] for i in infos)
        log(f"wrote {len(infos)} runs, {total/1e6:.1f} MB in {time.time()-t0:.1f}s")
        rc = 0
    log(f"done in {time.time()-t0:.1f}s")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
