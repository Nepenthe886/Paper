#!/usr/bin/env python
"""Export V-JEPA 2 weights to the frozen C++ weight format (docs/SPEC.md §2).

Two sources are supported:

  * ``--random-init`` (default): build the official PyTorch modules from
    ``tools/vjepa2_ref.py`` with a fixed ``torch.manual_seed`` and export them.
    Same seed + same code => bit-identical ``.bin`` (see results/weights_manifest.md).
  * ``--ckpt FILE.pt``: load an official pretrain / AC checkpoint (nested
    ``model.pth``/``vitl.pt`` layout: top-level ``target_encoder``/``predictor``
    for pretrain, ``encoder``/``predictor`` for AC), clean keys
    (``module.``/``backbone.`` stripped, ``*pos_embed*`` dropped) and export the
    float32 tensors exactly as the C++ ``WeightLoader`` expects.

Output: ``<out>.bin`` (little-endian float32, manifest order) + ``<out>.json``.

Examples
--------
    python tools/export_weights.py --model vitl --random-init
    python tools/export_weights.py --model ac  --random-init --seed 0
    python tools/export_weights.py --model vitl --ckpt data/weights/_ckpt/vitl.pt \\
        --out data/weights/real/vitl_real --ckpt-sha256 <sha256>

Memory note: weights are written one tensor at a time; no full ``.numpy()``
copy of the model is made.  For multi-GB checkpoints ``torch.load(mmap=True)``
is used so the checkpoint is page-faulted instead of being fully materialised
in RAM (the host has 22 GB total).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Dict, Mapping, Tuple

import torch

TOOLS = Path(__file__).resolve().parent
PROJECT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import vjepa2_ref as R  # noqa: E402

FORMAT = "vjepa2-cpp-weights-v1"

# --model -> architecture / manifest conventions.  ``ac`` keeps the historical
# file name ``ac_vitg`` (SPEC §2.2 / task doc §7.1 use data/weights/vjepa2-ac-vitg).
MODELS: Dict[str, dict] = {
    "vitl": dict(arch="vitl", kind="pretrain", name="vitl", img_size=256),
    "vith": dict(arch="vith", kind="pretrain", name="vith", img_size=256),
    "vitg": dict(arch="vitg", kind="pretrain", name="vitg", img_size=256),
    "vitg384": dict(arch="vitg", kind="pretrain", name="vitg384", img_size=384),
    "ac": dict(arch="vitg", kind="ac", name="ac_vitg", img_size=256),
}

TOP_KEYS = {"pretrain": ("target_encoder", "predictor"), "ac": ("encoder", "predictor")}


# ---------------------------------------------------------------------------
# 0) closed-form key/shape schema (independent of the PyTorch modules)
# ---------------------------------------------------------------------------
def expected_schema(kind: str, enc_cfg: Mapping, pred_cfg: Mapping) -> Dict[str, tuple]:
    """Expected manifest key -> shape for a given (encoder, predictor) config.

    Mirrors the official module structure (vision_transformer.py / predictor.py /
    ac_predictor.py) so export-time and verify-time checks do not need a second
    multi-GB PyTorch model in RAM.
    """
    if kind not in ("pretrain", "ac"):
        raise ValueError(f"bad kind {kind!r}")
    D = int(enc_cfg["embed_dim"])
    depth = int(enc_cfg["depth"])
    hidden = int(D * float(enc_cfg["mlp_ratio"]))
    patch = int(enc_cfg["patch_size"])
    tubelet = int(enc_cfg["tubelet_size"])
    in_ch = int(enc_cfg["in_chans"])
    ep = "target_encoder" if kind == "pretrain" else "encoder"

    s: Dict[str, tuple] = {
        f"{ep}.patch_embed.proj.weight": (D, in_ch, tubelet, patch, patch),
        f"{ep}.patch_embed.proj.bias": (D,),
    }
    for i in range(depth):
        b = f"{ep}.blocks.{i}"
        s.update({
            f"{b}.norm1.weight": (D,), f"{b}.norm1.bias": (D,),
            f"{b}.attn.qkv.weight": (3 * D, D), f"{b}.attn.qkv.bias": (3 * D,),
            f"{b}.attn.proj.weight": (D, D), f"{b}.attn.proj.bias": (D,),
            f"{b}.norm2.weight": (D,), f"{b}.norm2.bias": (D,),
            f"{b}.mlp.fc1.weight": (hidden, D), f"{b}.mlp.fc1.bias": (hidden,),
            f"{b}.mlp.fc2.weight": (D, hidden), f"{b}.mlp.fc2.bias": (D,),
        })
    s[f"{ep}.norm.weight"] = (D,)
    s[f"{ep}.norm.bias"] = (D,)

    P = int(pred_cfg["predictor_embed_dim"])
    pdepth = int(pred_cfg["depth"])
    ph = int(P * float(pred_cfg["mlp_ratio"]))
    s["predictor.predictor_embed.weight"] = (P, D)
    s["predictor.predictor_embed.bias"] = (P,)
    if kind == "pretrain":
        for j in range(int(pred_cfg["num_mask_tokens"])):
            s[f"predictor.mask_tokens.{j}"] = (1, 1, P)
    else:
        ad = int(pred_cfg["action_dim"])
        s["predictor.action_encoder.weight"] = (P, ad)
        s["predictor.action_encoder.bias"] = (P,)
        s["predictor.state_encoder.weight"] = (P, ad)
        s["predictor.state_encoder.bias"] = (P,)
        # always present, even when use_extrinsics is false (SPEC §2.1)
        s["predictor.extrinsics_encoder.weight"] = (P, ad - 1)
        s["predictor.extrinsics_encoder.bias"] = (P,)
    for i in range(pdepth):
        b = f"predictor.predictor_blocks.{i}"
        s.update({
            f"{b}.norm1.weight": (P,), f"{b}.norm1.bias": (P,),
            f"{b}.attn.qkv.weight": (3 * P, P), f"{b}.attn.qkv.bias": (3 * P,),
            f"{b}.attn.proj.weight": (P, P), f"{b}.attn.proj.bias": (P,),
            f"{b}.norm2.weight": (P,), f"{b}.norm2.bias": (P,),
            f"{b}.mlp.fc1.weight": (ph, P), f"{b}.mlp.fc1.bias": (ph,),
            f"{b}.mlp.fc2.weight": (P, ph), f"{b}.mlp.fc2.bias": (P,),
        })
    s["predictor.predictor_norm.weight"] = (P,)
    s["predictor.predictor_norm.bias"] = (P,)
    out = int(pred_cfg["out_embed_dim"]) if kind == "pretrain" else D
    s["predictor.predictor_proj.weight"] = (out, P)
    s["predictor.predictor_proj.bias"] = (out,)
    return s


def compare_schema(keys_shapes: Mapping[str, tuple], schema: Mapping[str, tuple],
                   restrict_prefixes=None) -> list:
    """Return a list of human-readable problems comparing key->shape to ``schema``."""
    keys = set(keys_shapes)
    if restrict_prefixes is not None:
        prefixes = {str(p).rstrip(".") for p in restrict_prefixes}
        present = {k.split(".", 1)[0] for k in keys} & prefixes
        schema = {k: v for k, v in schema.items() if k.split(".", 1)[0] in present}
    problems = []
    missing = sorted(set(schema) - keys)
    extra = sorted(keys - set(schema))
    if missing:
        problems.append(f"missing {len(missing)} keys, first: {missing[:6]}")
    if extra:
        problems.append(f"unexpected {len(extra)} keys, first: {extra[:6]}")
    bad = [(k, tuple(schema[k]), tuple(keys_shapes[k]))
           for k in sorted(set(schema) & keys) if tuple(schema[k]) != tuple(keys_shapes[k])]
    if bad:
        problems.append(f"shape mismatch for {len(bad)} keys, first: {bad[:4]}")
    return problems


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def log(msg: str) -> None:
    print(msg, flush=True)


def human(n: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024.0 or unit == "TiB":
            return f"{n:,.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024.0
    return str(n)


def sha256_file(path: Path, chunk: int = 1 << 22, label: str = "") -> str:
    h = hashlib.sha256()
    size = path.stat().st_size
    done = 0
    t0 = time.time()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(chunk)
            if not b:
                break
            h.update(b)
            done += len(b)
            if label and done % (1 << 30) < chunk:
                log(f"  sha256 {label}: {done/1e9:.1f}/{size/1e9:.1f} GB")
    if label:
        log(f"  sha256 {label}: done in {time.time()-t0:.1f}s")
    return h.hexdigest()


def _as_f32_cpu(t: torch.Tensor) -> torch.Tensor:
    """Detach / cast to float32 on CPU, keep contiguity without extra copies."""
    t = t.detach()
    if t.is_sparse:
        t = t.to_dense()
    if t.dtype != torch.float32:
        t = t.to(torch.float32)
    if t.device.type != "cpu":
        t = t.cpu()
    if not t.is_contiguous():
        t = t.contiguous()
    return t


class _StateDictView:
    """Duck-typed ``nn.Module`` wrapper so we can reuse ``vjepa2_ref.flatten_state_dict``.

    ``vjepa2_ref.flatten_state_dict`` only calls ``module.state_dict()`` and
    prefixes the (already cleaned) keys, which is exactly what we want for a
    checkpoint that has been re-keyed to the SPEC §2.1 names.
    """

    def __init__(self, sd: Mapping[str, torch.Tensor]):
        self._sd = sd

    def state_dict(self):  # noqa: D401 - nn.Module-like API
        return self._sd


# ---------------------------------------------------------------------------
# 1) random init (reproducible)
# ---------------------------------------------------------------------------
def build_random_models(
    variant: str, kind: str, img_size: int, num_frames: int, seed: int
) -> Tuple[Dict[str, torch.nn.Module], dict, dict]:
    """Build reference modules exactly like tools/vjepa2_ref.py, with fixed seeds."""
    if kind == "pretrain":
        t0 = time.time()
        enc = R.build_encoder(variant, img_size=img_size, num_frames=num_frames, seed=seed)
        log(f"[build] encoder {variant} img={img_size} T={num_frames} seed={seed}: {time.time()-t0:.1f}s")
        t0 = time.time()
        pred = R.build_predictor(variant, img_size=img_size, num_frames=num_frames, seed=seed + 1)
        log(f"[build] predictor {variant} seed={seed+1}: {time.time()-t0:.1f}s")
        models = {"target_encoder": enc, "predictor": pred}
        enc_cfg = R.encoder_config(variant, img_size, num_frames)
        pred_cfg = R.predictor_config(variant, img_size, num_frames)
    else:
        t0 = time.time()
        enc, pred = R.build_ac(variant, img_size=img_size, num_frames=num_frames, seed=seed)
        log(
            f"[build] AC encoder+predictor {variant} img={img_size} T={num_frames} "
            f"seed={seed}/{seed+1}: {time.time()-t0:.1f}s"
        )
        models = {"encoder": enc, "predictor": pred}
        enc_cfg = R.encoder_config(variant, img_size, num_frames)
        pred_cfg = R.ac_predictor_config(variant, img_size, num_frames)
    return models, enc_cfg, pred_cfg


# ---------------------------------------------------------------------------
# 2) official checkpoint (pretrain .pt / AC .pt)  and  HF safetensors
# ---------------------------------------------------------------------------
def _torch_load(path: Path):
    """Load a checkpoint, preferring mmap for > 1 GiB files (22 GB host RAM)."""
    size = path.stat().st_size
    attempts = []
    if size > (1 << 30):
        attempts.append(dict(mmap=True, weights_only=True))
        attempts.append(dict(mmap=True, weights_only=False))
    attempts.append(dict(weights_only=True))
    attempts.append(dict(weights_only=False))
    last = None
    for kw in attempts:
        try:
            log(f"[ckpt] torch.load({path.name}, {kw}) ...")
            sd = torch.load(path, map_location="cpu", **kw)
            log(f"[ckpt] loaded ({size/1e9:.2f} GB on disk) via {kw}")
            return sd
        except Exception as exc:  # noqa: BLE001 - we probe several load modes
            last = exc
            log(f"[ckpt]   failed: {type(exc).__name__}: {str(exc)[:200]}")
    raise RuntimeError(f"cannot load checkpoint {path}: {last}")


def _is_tensor(x) -> bool:
    return torch.is_tensor(x)


def ckpt_tensors(path: Path, kind: str) -> Tuple[Dict[str, torch.Tensor], dict]:
    """Return {"<prefix>.<cleaned_key>": tensor} plus diagnostics for a ckpt."""
    sd = _torch_load(path)
    if not isinstance(sd, dict):
        raise TypeError(f"checkpoint root is {type(sd)}, expected a dict of state dicts")

    tops = TOP_KEYS[kind]
    tensors: Dict[str, torch.Tensor] = {}
    nested: Dict[str, int] = {}
    skipped_pos: Dict[str, int] = {}
    non_tensor = 0

    for top in tops:
        if top not in sd:
            continue
        sub = sd[top]
        if not isinstance(sub, dict):
            continue
        n = 0
        sp = 0
        for k, v in sub.items():
            if not _is_tensor(v):
                non_tensor += 1
                continue
            ck = R.clean_key(str(k))
            if R._is_pos_embed(ck):
                sp += 1
                continue
            tensors[f"{top}.{ck}"] = _as_f32_cpu(v)
            n += 1
        nested[top] = n
        skipped_pos[top] = sp
        log(f"[ckpt] {top}: {n} tensors kept, {sp} pos_embed skipped")

    if not tensors:
        # Some checkpoints are saved flat (``target_encoder.blocks...`` at top
        # level).  Fall back to prefix matching.
        log("[ckpt] no nested top-level dicts found; trying flat key layout")
        for k, v in sd.items():
            if not isinstance(k, str) or not _is_tensor(v):
                continue
            ck = R.clean_key(k)
            if R._is_pos_embed(ck):
                continue
            for top in tops:
                if ck.startswith(top + "."):
                    tensors[ck] = _as_f32_cpu(v)
                    break

    if not tensors:
        keys = list(sd.keys())[:20]
        raise KeyError(
            f"no tensors with expected top-level prefixes {tops} in {path}; root keys: {keys}"
        )

    layout = "nested" if nested else "flat"
    diag = dict(
        layout=layout,
        top_level_keys=list(sd.keys())[:32],
        kept=nested or {t: sum(1 for k in tensors if k.startswith(t + ".")) for t in tops},
        skipped_pos_embed=skipped_pos,
        non_tensor_entries=non_tensor,
        ckpt_bytes=int(path.stat().st_size),
    )
    return tensors, diag


# ---------------------------------------------------------------------------
# 3) Hugging Face safetensors (transformers port; keys are renamed)
# ---------------------------------------------------------------------------
# The official facebook/vjepa2-* HF repos ship the *original* checkpoint under
# original/model.pth, but they also ship a transformers-format model.safetensors
# that is 4x smaller (no optimizer state).  transformers renames the modules:
#
#   encoder.embeddings.patch_embeddings.proj.*  ->  target_encoder.patch_embed.proj.*
#   encoder.layer.{i}.norm1|norm2.*             ->  target_encoder.blocks.{i}.norm1|norm2.*
#   encoder.layer.{i}.attention.query|key|value ->  target_encoder.blocks.{i}.attn.qkv (cat q,k,v)
#   encoder.layer.{i}.attention.proj.*          ->  target_encoder.blocks.{i}.attn.proj.*
#   encoder.layer.{i}.mlp.fc1|fc2.*             ->  target_encoder.blocks.{i}.mlp.fc1|fc2.*
#   encoder.layer.{i}.drop_path (no weights)    ->  (dropped)
#   encoder.layernorm.*                         ->  target_encoder.norm.*
#   predictor.embeddings.predictor_embeddings.* ->  predictor.predictor_embed.*
#   predictor.embeddings.mask_tokens            ->  predictor.mask_tokens.{j}  (split on dim 0)
#   predictor.layer.{i}.attention.query|key|value -> predictor.predictor_blocks.{i}.attn.qkv
#   predictor.layer.{i}.*                       ->  predictor.predictor_blocks.{i}.*
#   predictor.layernorm.* / predictor.proj.*    ->  predictor.predictor_norm.* / predictor.predictor_proj.*
#
# The mapping below is the inverse of transformers'
# src/transformers/models/vjepa2/convert_vjepa2_to_hf.py and is validated
# bit-exactly against the original .pth (see results/weights_manifest.md).
_ENC_LAYER_RE = re.compile(r"^encoder\.layer\.(\d+)\.(.+)$")
_PRED_LAYER_RE = re.compile(r"^predictor\.layer\.(\d+)\.(.+)$")


def _hf_cat_weight(sd: Mapping[str, torch.Tensor], prefix: str, leaf: str, n: int = 3) -> torch.Tensor:
    parts = [sd[f"{prefix}.{name}.{leaf}"] for name in ("query", "key", "value")[:n]]
    return torch.cat(parts, dim=0)


def hf_pretrain_to_official(sd: Mapping[str, torch.Tensor]) -> Dict[str, torch.Tensor]:
    """Map a transformers-format V-JEPA 2 pretrain state dict to official keys.

    Returns a dict whose keys are the frozen SPEC §2.1 names
    (``target_encoder.*`` + ``predictor.*``), in canonical model order.
    """
    def need(k: str) -> torch.Tensor:
        if k not in sd:
            raise KeyError(f"HF checkpoint missing expected tensor {k!r}")
        return sd[k]

    enc_ids = sorted({int(m.group(1)) for k in sd for m in [_ENC_LAYER_RE.match(k)] if m})
    pred_ids = sorted({int(m.group(1)) for k in sd for m in [_PRED_LAYER_RE.match(k)] if m})
    if not enc_ids:
        raise KeyError("not a transformers-format V-JEPA 2 state dict (no encoder.layer.* keys)")
    for ids, name in ((enc_ids, "encoder"), (pred_ids, "predictor")):
        if ids and ids != list(range(len(ids))):
            raise KeyError(f"non-contiguous {name} layer indices: {ids[:8]}...")

    out: Dict[str, torch.Tensor] = {}
    out["target_encoder.patch_embed.proj.weight"] = need("encoder.embeddings.patch_embeddings.proj.weight")
    out["target_encoder.patch_embed.proj.bias"] = need("encoder.embeddings.patch_embeddings.proj.bias")
    block_map = [("norm1.weight", "norm1.weight"), ("norm1.bias", "norm1.bias"),
                 ("attn.proj.weight", "attention.proj.weight"), ("attn.proj.bias", "attention.proj.bias"),
                 ("norm2.weight", "norm2.weight"), ("norm2.bias", "norm2.bias"),
                 ("mlp.fc1.weight", "mlp.fc1.weight"), ("mlp.fc1.bias", "mlp.fc1.bias"),
                 ("mlp.fc2.weight", "mlp.fc2.weight"), ("mlp.fc2.bias", "mlp.fc2.bias")]
    for i in enc_ids:
        hf, orig = f"encoder.layer.{i}", f"target_encoder.blocks.{i}"
        out[f"{orig}.attn.qkv.weight"] = _hf_cat_weight(sd, f"{hf}.attention", "weight")
        out[f"{orig}.attn.qkv.bias"] = _hf_cat_weight(sd, f"{hf}.attention", "bias")
        for dst, src in block_map:
            out[f"{orig}.{dst}"] = need(f"{hf}.{src}")
    out["target_encoder.norm.weight"] = need("encoder.layernorm.weight")
    out["target_encoder.norm.bias"] = need("encoder.layernorm.bias")

    out["predictor.predictor_embed.weight"] = need("predictor.embeddings.predictor_embeddings.weight")
    out["predictor.predictor_embed.bias"] = need("predictor.embeddings.predictor_embeddings.bias")
    mt = need("predictor.embeddings.mask_tokens")
    for j in range(int(mt.shape[0])):
        out[f"predictor.mask_tokens.{j}"] = mt[j]
    for i in pred_ids:
        hf, orig = f"predictor.layer.{i}", f"predictor.predictor_blocks.{i}"
        out[f"{orig}.attn.qkv.weight"] = _hf_cat_weight(sd, f"{hf}.attention", "weight")
        out[f"{orig}.attn.qkv.bias"] = _hf_cat_weight(sd, f"{hf}.attention", "bias")
        for dst, src in block_map:
            out[f"{orig}.{dst}"] = need(f"{hf}.{src}")
    out["predictor.predictor_norm.weight"] = need("predictor.layernorm.weight")
    out["predictor.predictor_norm.bias"] = need("predictor.layernorm.bias")
    out["predictor.predictor_proj.weight"] = need("predictor.proj.weight")
    out["predictor.predictor_proj.bias"] = need("predictor.proj.bias")
    return out


def _safetensors_load(path: Path):
    from safetensors import safe_open  # optional dependency (installed with timm)

    handle = safe_open(str(path), framework="pt", device="cpu")
    return handle, list(handle.keys())


def safetensors_tensors(path: Path, kind: str) -> Tuple[Dict[str, torch.Tensor], dict]:
    """Read a .safetensors checkpoint (HF transformers port or official-key layout)."""
    handle, keys = _safetensors_load(path)
    if kind == "ac":
        raise KeyError("the HF transformers port only ships the pretrain encoder+predictor; "
                       "AC checkpoints are only distributed as the official .pt (dl.fbaipublicfiles.com)")
    if any(k.startswith("encoder.embeddings.patch_embeddings.") for k in keys):
        sd = {k: handle.get_tensor(k) for k in keys}
        tensors = hf_pretrain_to_official(sd)
        for k, v in tensors.items():
            tensors[k] = _as_f32_cpu(v)
        diag = dict(layout="hf-safetensors", hf_keys=len(keys), kept=len(tensors),
                    skipped_pos_embed=0, ckpt_bytes=int(path.stat().st_size))
        log(f"[ckpt] HF safetensors -> official keys: {len(keys)} HF tensors -> {len(tensors)} tensors")
        return tensors, diag
    # already in official key layout
    tensors = {k: _as_f32_cpu(handle.get_tensor(k)) for k in keys
               if not R._is_pos_embed(k) and any(k.startswith(t + ".") for t in TOP_KEYS[kind])}
    diag = dict(layout="official-safetensors", hf_keys=len(keys), kept=len(tensors),
                skipped_pos_embed=len(keys) - len(tensors), ckpt_bytes=int(path.stat().st_size))
    return tensors, diag


# ---------------------------------------------------------------------------
# 4) export + self checks
# ---------------------------------------------------------------------------
def expected_state_dict(models: Mapping[str, torch.nn.Module]) -> Dict[str, Tuple[tuple, int]]:
    exp: Dict[str, Tuple[tuple, int]] = {}
    for prefix, module in models.items():
        for k, v in module.state_dict().items():
            if "pos_embed" in k:
                continue
            exp[f"{prefix}.{R.clean_key(k)}"] = (tuple(v.shape), int(v.numel()))
    return exp


def self_check(
    models,
    bin_path: Path,
    json_path: Path,
    expected_bytes: int,
    max_ram_copy: int,
    ref_tensors: Mapping[str, torch.Tensor] | None = None,
) -> bool:
    """Verify the on-disk manifest against the in-memory model / checkpoint.

    * random-init: small models go through ``vjepa2_ref.assign_manifest`` (real
      load-back into the reference modules); large models are compared
      tensor-by-tensor from disk (same coverage, no second full copy in RAM).
    * ``ref_tensors`` (checkpoint path): bit-exact round-trip of every written
      tensor vs. the cleaned checkpoint tensors.
    """
    if ref_tensors is not None:
        n_keys = len(ref_tensors)
        total_elems = sum(int(t.numel()) for t in ref_tensors.values())
        log(f"[check] ckpt-round-trip: {n_keys} keys / {total_elems:,} params / {human(expected_bytes)}")
        manifest = R.read_manifest(json_path)
        if set(manifest["tensors"]) != set(ref_tensors):
            missing = sorted(set(ref_tensors) - set(manifest["tensors"]))[:8]
            extra = sorted(set(manifest["tensors"]) - set(ref_tensors))[:8]
            log(f"[check] key-set mismatch missing={missing} extra={extra} => FAIL")
            return False
        loaded = 0
        mismatched = []
        for key, t in R.iter_manifest_tensors(bin_path, manifest):
            ref = ref_tensors[key]
            if tuple(t.shape) != tuple(ref.shape):
                mismatched.append(f"shape:{key}")
            elif not torch.equal(t.reshape(-1), ref.detach().to(torch.float32).reshape(-1)):
                d = (t.float() - ref.float()).abs().max().item()
                mismatched.append(f"value:{key} max|d|={d}")
            loaded += 1
        ok = loaded == n_keys and not mismatched
        log(f"[check] ckpt-round-trip: loaded={loaded}/{n_keys} mismatched={len(mismatched)} => {'PASS' if ok else 'FAIL'}")
        for m in mismatched[:8]:
            log(f"[check]   {m}")
        return ok

    exp = expected_state_dict(models)
    n_keys = len(exp)
    total_elems = sum(sz for _, sz in exp.values())
    mode = "assign_manifest" if expected_bytes <= max_ram_copy else "stream-bit-exact"
    log(f"[check] {mode}: {n_keys} keys / {total_elems:,} params / {human(expected_bytes)}")

    if mode == "assign_manifest":
        res = R.assign_manifest(models, bin_path, json_path, strict=True)
        ok = res["loaded"] == n_keys and res["extra_in_manifest"] == 0
        log(
            f"[check] assign_manifest: loaded={res['loaded']}/{n_keys} "
            f"skipped={res['skipped']} extra={res['extra_in_manifest']} "
            f"=> {'PASS' if ok else 'FAIL'}"
        )
        return ok

    # streaming, one tensor at a time
    manifest = R.read_manifest(json_path)
    sd = {}
    for prefix, module in models.items():
        for k, v in module.state_dict().items():
            if "pos_embed" in k:
                continue
            sd[f"{prefix}.{R.clean_key(k)}"] = v
    loaded = 0
    mismatched = []
    got_keys = set(manifest["tensors"])
    for key, t in R.iter_manifest_tensors(bin_path, manifest):
        ref = sd.get(key)
        if ref is None:
            mismatched.append(f"extra:{key}")
            continue
        if tuple(t.shape) != tuple(ref.shape):
            mismatched.append(f"shape:{key}")
            continue
        if not torch.equal(t.reshape(-1), ref.detach().reshape(-1)):
            d = (t - ref).abs().max().item()
            mismatched.append(f"value:{key} max|d|={d}")
        loaded += 1
    ok = loaded == n_keys and not mismatched and got_keys == set(exp)
    log(f"[check] stream-bit-exact: loaded={loaded}/{n_keys} mismatched={len(mismatched)} => {'PASS' if ok else 'FAIL'}")
    for m in mismatched[:8]:
        log(f"[check]   {m}")
    return ok


def summarize(models: Mapping[str, torch.nn.Module], manifest: dict) -> None:
    log(f"[out] tensors={len(manifest['tensors'])} total_bytes={manifest['total_bytes']:,} ({human(manifest['total_bytes'])})")
    by_prefix: Dict[str, list] = {}
    for prefix, module in models.items():
        n_keys = 0
        n_elems = 0
        for k, v in module.state_dict().items():
            if "pos_embed" in k:
                continue
            n_keys += 1
            n_elems += v.numel()
        by_prefix[prefix] = [n_keys, n_elems]
    for prefix, (nk, ne) in by_prefix.items():
        log(f"[out]   {prefix:<16} keys={nk:<5} params={ne:>15,}  bytes={nk and ne*4:,}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Export V-JEPA 2 weights to data/weights/<name>.bin|.json (SPEC §2)",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    ap.add_argument("--model", required=True, choices=sorted(MODELS), help="model variant to export")
    ap.add_argument("--out", default=None, help="output prefix (default: data/weights/<name>)")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--random-init", action="store_true", help="export a reproducible random init (default)")
    src.add_argument("--ckpt", default=None, help="official checkpoint (.pt) to export instead")
    ap.add_argument("--seed", type=int, default=0, help="random-init seed (encoder; predictor/AC use seed+1)")
    ap.add_argument("--img-size", type=int, default=None, help="override encoder img_size")
    ap.add_argument("--num-frames", type=int, default=64, help="RoPE grid frames (64 = official)")
    ap.add_argument("--ckpt-sha256", default=None, help="optional sha256 of --ckpt, recorded in meta")
    ap.add_argument("--ckpt-repo", default=None,
                    help="optional source repo id (e.g. facebook/vjepa2-vitg-fpc64-256), recorded in meta")
    ap.add_argument("--ckpt-format", choices=["auto", "official-pt", "hf-safetensors"], default="auto",
                    help="checkpoint flavor; auto detects .safetensors / HF key names")
    ap.add_argument("--no-verify", action="store_true", help="skip the post-write load-back self check")
    ap.add_argument("--no-hash", action="store_true", help="skip sha256 of the exported .bin")
    ap.add_argument("--max-ram-copy-gb", type=float, default=2.5,
                    help="models above this size are self-checked by streaming instead of a full load-back")
    args = ap.parse_args(argv)

    spec = MODELS[args.model]
    variant = spec["arch"]
    kind = spec["kind"]
    img_size = int(args.img_size if args.img_size is not None else spec["img_size"])
    num_frames = int(args.num_frames)
    out_prefix = Path(args.out) if args.out else (PROJECT / "data" / "weights" / spec["name"])
    out_prefix = out_prefix if out_prefix.is_absolute() else (PROJECT / out_prefix)
    out_prefix = out_prefix.resolve()
    out_prefix.parent.mkdir(parents=True, exist_ok=True)
    bin_path = out_prefix.with_suffix(".bin")
    json_path = out_prefix.with_suffix(".json")

    t_start = time.time()
    log(f"[cfg] model={args.model} arch={variant} kind={kind} img_size={img_size} "
        f"num_frames={num_frames} seed={args.seed} torch={torch.__version__}")
    log(f"[cfg] out={bin_path}")

    ckpt_diag = None
    if args.ckpt:
        ckpt_path = Path(args.ckpt)
        ckpt_path = ckpt_path if ckpt_path.is_absolute() else (PROJECT / ckpt_path)
        ckpt_path = ckpt_path.resolve()
        if not ckpt_path.is_file():
            log(f"[error] checkpoint not found: {ckpt_path}")
            return 2
        t0 = time.time()
        is_hf = (args.ckpt_format == "hf-safetensors"
                 or (args.ckpt_format == "auto" and ckpt_path.suffix == ".safetensors"))
        if is_hf:
            if ckpt_path.suffix != ".safetensors":
                log(f"[error] --ckpt-format hf-safetensors needs a .safetensors file, got {ckpt_path.name}")
                return 2
            tensors, ckpt_diag = safetensors_tensors(ckpt_path, kind)
        else:
            tensors, ckpt_diag = ckpt_tensors(ckpt_path, kind)
        log(f"[ckpt] {len(tensors)} tensors in {time.time()-t0:.1f}s (layout={ckpt_diag['layout']})")
        ref_tensors = tensors
        enc_cfg = R.encoder_config(variant, img_size, num_frames)
        pred_cfg = (R.predictor_config if kind == "pretrain" else R.ac_predictor_config)(
            variant, img_size, num_frames)
        # Validate the checkpoint's cleaned key set/shapes against the independent
        # closed-form schema BEFORE writing multi-GB files.
        schema = expected_schema(kind, enc_cfg, pred_cfg)
        shapes = {k: tuple(t.shape) for k, t in tensors.items()}
        problems = compare_schema(shapes, schema, restrict_prefixes=TOP_KEYS[kind])
        if problems:
            log("[error] checkpoint does not match the expected model schema:")
            for p in problems:
                log(f"[error]   {p}")
            log("[error] refusing to write an inconsistent manifest (use --no-verify to override)")
            if not args.no_verify:
                return 3
        else:
            log(f"[ckpt] schema OK: {len(tensors)} keys match the {args.model} architecture")
        models = {top: _StateDictView({k[len(top)+1:]: t for k, t in tensors.items() if k.startswith(top + ".")})
                  for top in TOP_KEYS[kind]}
        models = {k: v for k, v in models.items() if len(v.state_dict())}
        meta_extra = dict(
            source=f"ckpt:{ckpt_path}",
            seed=-1,
            name=out_prefix.name,
            variant=args.model,
            arch=R.VARIANTS[variant]["fn"],
            img_size=img_size,
            num_frames=num_frames,
            torch=torch.__version__,
            ckpt_format=ckpt_diag["layout"],
            ckpt_encoder_key="target_encoder" if kind == "pretrain" else "encoder",
        )
        if args.ckpt_repo:
            meta_extra["ckpt_repo"] = args.ckpt_repo
        if args.ckpt_sha256:
            meta_extra["ckpt_sha256"] = args.ckpt_sha256
    else:
        t0 = time.time()
        models, enc_cfg, pred_cfg = build_random_models(variant, kind, img_size, num_frames, args.seed)
        log(f"[build] all models ready in {time.time()-t0:.1f}s")
        ref_tensors = None
        meta_extra = dict(
            source="random-init",
            seed=args.seed,
            name=out_prefix.name,
            variant=args.model,
            arch=R.VARIANTS[variant]["fn"],
            img_size=img_size,
            num_frames=num_frames,
            torch=torch.__version__,
        )

    if kind == "ac":
        # meta.encoder is the (frozen) ViT-g encoder; meta.predictor is the AC predictor.
        enc_cfg = dict(enc_cfg)
        pred_cfg = dict(pred_cfg)

    t0 = time.time()
    R.export_model_weights(
        models,
        out_prefix,
        kind=kind,
        encoder_cfg=enc_cfg,
        predictor_cfg=pred_cfg,
        meta_extra=meta_extra,
    )
    log(f"[write] {bin_path.name} + {json_path.name} in {time.time()-t0:.1f}s")

    manifest = R.read_manifest(json_path)
    if manifest.get("format") != FORMAT:
        log(f"[error] bad format string in {json_path}: {manifest.get('format')!r}")
        return 2
    size = bin_path.stat().st_size
    if size != manifest["total_bytes"]:
        log(f"[error] bin size {size} != manifest total_bytes {manifest['total_bytes']}")
        return 2
    summarize(models, manifest)

    ok = True
    if not args.no_verify:
        ok = self_check(
            models, bin_path, json_path, size,
            max_ram_copy=int(args.max_ram_copy_gb * (1 << 30)),
            ref_tensors=ref_tensors,
        )
    if not args.no_hash:
        digest = sha256_file(bin_path, label=bin_path.name)
        log(f"[out] sha256({bin_path.name}) = {digest}")

    log(f"[done] {args.model} ({'ckpt' if args.ckpt else 'random-init'}) {time.time()-t_start:.1f}s "
        f"=> {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
