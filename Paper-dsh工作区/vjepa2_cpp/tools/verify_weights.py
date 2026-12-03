#!/usr/bin/env python
"""Verify V-JEPA 2 C++ weight manifests (docs/SPEC.md §2).

Checks, per manifest (``<name>.json`` + ``<name>.bin``):

1. file-level: JSON parses, ``format`` is ``vjepa2-cpp-weights-v1``,
   ``total_bytes`` equals the real ``.bin`` size;
2. tensor table: every ``shape`` has positive dims, ``dtype == float32``,
   ``offset`` / ``numel`` are consistent, tensors are laid out back-to-back in
   manifest order with **no gaps and no overlaps**, and the last tensor ends
   exactly at EOF;
3. key set + shapes match an independent closed-form schema derived from the
   frozen ``meta.encoder`` / ``meta.predictor`` configs (SPEC §2.2) — this
   catches missing / renamed / truncated / wrong-config weights;
4. parameter-count consistency (sum of numel * 4 == total_bytes);
5. sampled finiteness of values (``--deep`` scans every element for NaN/Inf);
6. optional: build the reference PyTorch modules (``--build-model``) and check
   the manifest key set/shapes against the real ``state_dict``; with
   ``--check-values`` additionally compare every tensor bit-exactly against the
   freshly built reproducible random-init model (``source == "random-init"``).

Exit code 0 iff every requested manifest passes.

Usage
-----
    python tools/verify_weights.py                      # vitl, vitg, ac_vitg
    python tools/verify_weights.py vitl --build-model --check-values --deep
    python tools/verify_weights.py --dir data/weights/real vitl_real
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Dict, List, Mapping, Tuple

import numpy as np
import torch

TOOLS = Path(__file__).resolve().parent
PROJECT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import vjepa2_ref as R  # noqa: E402
import export_weights as EW  # noqa: E402

FORMAT = "vjepa2-cpp-weights-v1"
DEFAULT_TARGETS = ["vitl", "vitg", "ac_vitg"]

ENC_REQUIRED = ["img_size", "patch_size", "num_frames", "tubelet_size", "in_chans",
                "embed_dim", "depth", "num_heads", "mlp_ratio", "qkv_bias", "use_rope", "norm_eps"]
PRED_REQUIRED = {
    "pretrain": ["img_size", "patch_size", "num_frames", "tubelet_size", "embed_dim",
                 "predictor_embed_dim", "out_embed_dim", "depth", "num_heads", "mlp_ratio",
                 "qkv_bias", "use_rope", "num_mask_tokens", "norm_eps"],
    "ac": ["img_size", "patch_size", "num_frames", "tubelet_size", "embed_dim",
           "predictor_embed_dim", "depth", "num_heads", "mlp_ratio", "qkv_bias",
           "use_rope", "is_frame_causal", "action_dim", "use_extrinsics", "norm_eps"],
}


class Report:
    def __init__(self, name: str):
        self.name = name
        self.errors: List[str] = []
        self.warnings: List[str] = []
        self.stats: Dict[str, object] = {}

    def err(self, msg: str) -> None:
        self.errors.append(msg)

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)

    @property
    def ok(self) -> bool:
        return not self.errors

    def lines(self) -> List[str]:
        out = []
        if self.stats:
            bits = " ".join(f"{k}={v}" for k, v in self.stats.items())
            out.append(f"    {bits}")
        for w in self.warnings:
            out.append(f"    WARN {w}")
        for e in self.errors:
            out.append(f"    FAIL {e}")
        if self.ok:
            out.append("    PASS")
        return out


# ---------------------------------------------------------------------------
# structure checks
# ---------------------------------------------------------------------------
def verify_manifest(json_path: Path, rep: Report, deep: bool = False,
                    sample_values: int = 8) -> dict | None:
    bin_path = json_path.with_suffix(".bin")
    rep.stats["bin"] = bin_path.name
    if not bin_path.is_file():
        rep.err(f"missing {bin_path.name}")
        return None
    try:
        manifest = json.loads(json_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        rep.err(f"cannot parse json: {exc}")
        return None

    if manifest.get("format") != FORMAT:
        rep.err(f"bad format {manifest.get('format')!r} != {FORMAT!r}")
    total_bytes = manifest.get("total_bytes")
    bin_size = bin_path.stat().st_size
    if not isinstance(total_bytes, int):
        rep.err("total_bytes missing / not an int")
        total_bytes = bin_size
    elif total_bytes != bin_size:
        rep.err(f"total_bytes={total_bytes} != bin size={bin_size}")

    meta = manifest.get("meta") or {}
    kind = meta.get("kind")
    if kind not in ("pretrain", "ac"):
        rep.err(f"meta.kind={kind!r} not in ('pretrain','ac')")
        return manifest
    rep.stats["kind"] = kind
    rep.stats["source"] = str(meta.get("source", "?"))[:40]
    seed = meta.get("seed")
    if not isinstance(seed, int):
        rep.err(f"meta.seed={seed!r} is not an int")
    name = meta.get("name")
    if not isinstance(name, str) or not name:
        rep.err(f"meta.name={name!r} invalid")
    elif name != json_path.stem:
        rep.warn(f"meta.name={name!r} != file stem {json_path.stem!r}")
    enc_cfg = meta.get("encoder")
    pred_cfg = meta.get("predictor")
    if not isinstance(enc_cfg, dict):
        rep.err("meta.encoder missing")
        return manifest
    if not isinstance(pred_cfg, dict):
        rep.err("meta.predictor missing")
        return manifest
    for k in ENC_REQUIRED:
        if k not in enc_cfg:
            rep.err(f"meta.encoder missing {k!r}")
    for k in PRED_REQUIRED[kind]:
        if k not in pred_cfg:
            rep.err(f"meta.predictor missing {k!r}")
    for k in ("variant", "arch", "img_size", "num_frames"):
        if k not in meta:
            rep.warn(f"meta missing optional {k!r}")
    if enc_cfg.get("embed_dim") != pred_cfg.get("embed_dim"):
        rep.err(f"encoder.embed_dim={enc_cfg.get('embed_dim')} != predictor.embed_dim={pred_cfg.get('embed_dim')}")
    if kind == "pretrain" and int(pred_cfg.get("out_embed_dim", -1)) != int(enc_cfg.get("embed_dim", -2)):
        rep.err("pretrain predictor.out_embed_dim != encoder.embed_dim")

    tensors = manifest.get("tensors")
    if not isinstance(tensors, dict) or not tensors:
        rep.err("manifest has no tensors")
        return manifest
    rep.stats["keys"] = len(tensors)

    # -- tensor table: shape / dtype / offset layout -------------------------
    allowed_prefixes = {"pretrain": ("target_encoder.", "predictor."),
                        "ac": ("encoder.", "predictor.")}[kind]
    entries = sorted(tensors.items(), key=lambda kv: int(kv[1].get("offset", -1)))
    expected_offset = 0
    total_elems = 0
    bad = 0
    for key, spec in entries:
        if not isinstance(spec, dict):
            rep.err(f"{key}: spec is not an object")
            bad += 1
            continue
        if not key.startswith(allowed_prefixes):
            rep.err(f"{key}: prefix not allowed for kind={kind}")
            bad += 1
        if "pos_embed" in key:
            rep.err(f"{key}: pos_embed must not be exported (RoPE model)")
        dtype = spec.get("dtype")
        if dtype != "float32":
            rep.err(f"{key}: dtype={dtype!r} != 'float32'")
        shape = spec.get("shape")
        if not isinstance(shape, list) or not shape:
            rep.err(f"{key}: bad shape {shape!r}")
            bad += 1
            continue
        if any((not isinstance(d, int)) or d <= 0 for d in shape):
            rep.err(f"{key}: non-positive shape {shape}")
            bad += 1
            continue
        numel = 1
        for d in shape:
            numel *= int(d)
        nbytes = numel * 4
        off = spec.get("offset")
        if not isinstance(off, int) or off < 0:
            rep.err(f"{key}: bad offset {off!r}")
            bad += 1
            continue
        if off != expected_offset:
            rep.err(f"{key}: offset {off} != expected {expected_offset} "
                    f"({'gap' if off > expected_offset else 'overlap'})")
            bad += 1
        expected_offset = off + nbytes
        total_elems += numel
    if expected_offset != bin_size:
        rep.err(f"tensor table ends at {expected_offset} but bin is {bin_size} bytes")
    rep.stats["params"] = f"{total_elems:,}"
    rep.stats["bytes"] = f"{bin_size:,}"

    # -- closed-form schema check -------------------------------------------
    schema = EW.expected_schema(kind, enc_cfg, pred_cfg)
    shapes = {k: tuple(v.get("shape", ())) for k, v in tensors.items()}
    problems = EW.compare_schema(shapes, schema, restrict_prefixes=allowed_prefixes)
    for p in problems:
        rep.err(p)
    schema_elems = sum(int(np.prod(v)) for v in schema.values())
    if schema_elems != total_elems:
        rep.err(f"schema param count {schema_elems:,} != manifest {total_elems:,}")

    if bad == 0 and rep.ok and bin_size == expected_offset:
        # -- value sanity ----------------------------------------------------
        check_values(bin_path, entries, rep, deep=deep, sample_values=sample_values)

    return manifest


def _tensor_bytes(fh, offset: int, numel: int, start: int, count: int) -> np.ndarray:
    fh.seek(offset + start * 4)
    raw = fh.read(count * 4)
    if len(raw) != count * 4:
        raise IOError(f"short read at {offset + start*4} (wanted {count} floats)")
    return np.frombuffer(raw, dtype="<f4")


def check_values(bin_path: Path, entries, rep: Report, deep: bool, sample_values: int) -> None:
    bad = 0
    checked = 0
    with open(bin_path, "rb") as fh:
        for key, spec in entries:
            shape = spec["shape"]
            numel = 1
            for d in shape:
                numel *= int(d)
            off = spec["offset"]
            if deep:
                # scan the whole tensor in chunks
                remaining = numel
                pos = 0
                while remaining > 0:
                    cnt = min(remaining, 1 << 21)  # 8 MiB float32 chunks
                    arr = _tensor_bytes(fh, off, numel, pos, cnt)
                    checked += cnt
                    if not np.isfinite(arr).all():
                        bad_n = int((~np.isfinite(arr)).sum())
                        rep.err(f"{key}: {bad_n} non-finite values in chunk {pos}")
                        bad += 1
                        break
                    pos += cnt
                    remaining -= cnt
            else:
                n = min(numel, sample_values)
                starts = [0]
                if numel > n:
                    starts = [0, numel // 2, numel - n]
                for st in starts:
                    arr = _tensor_bytes(fh, off, numel, st, n)
                    checked += n
                    if not np.isfinite(arr).all():
                        rep.err(f"{key}: non-finite values at element {st}")
                        bad += 1
                        break
    rep.stats["value_scan"] = f"{checked:,} floats" + (" (deep)" if deep else " (sampled)")
    if bad:
        rep.err(f"{bad} tensors with non-finite values")


# ---------------------------------------------------------------------------
# optional: compare against the real PyTorch modules
# ---------------------------------------------------------------------------
def verify_against_model(json_path: Path, rep: Report, check_values_flag: bool) -> None:
    manifest = json.loads(json_path.read_text(encoding="utf-8"))
    meta = manifest["meta"]
    kind = meta["kind"]
    variant = meta.get("variant")
    if variant not in EW.MODELS:
        rep.warn(f"meta.variant={variant!r} unknown; skipping --build-model (pass --variant)")
        return
    spec = EW.MODELS[variant]
    img_size = int(meta["encoder"]["img_size"])
    num_frames = int(meta["encoder"]["num_frames"])
    seed = int(meta.get("seed", 0))
    if seed < 0:
        seed = 0  # real ckpt manifest: key/shape check only, any init works
    t0 = time.time()
    if kind == "pretrain":
        enc = R.build_encoder(spec["arch"], img_size=img_size, num_frames=num_frames, seed=seed)
        pred = R.build_predictor(spec["arch"], img_size=img_size, num_frames=num_frames, seed=seed + 1)
        models = {"target_encoder": enc, "predictor": pred}
    else:
        enc, pred = R.build_ac(spec["arch"], img_size=img_size, num_frames=num_frames, seed=seed)
        models = {"encoder": enc, "predictor": pred}
    rep.stats["model_build_s"] = f"{time.time()-t0:.1f}"

    expected = EW.expected_state_dict(models)
    got = set(manifest["tensors"])
    missing = sorted(set(expected) - got)
    extra = sorted(got - set(expected))
    if missing:
        rep.err(f"vs model: missing {len(missing)} keys, first {missing[:6]}")
    if extra:
        rep.err(f"vs model: extra {len(extra)} keys, first {extra[:6]}")
    shape_bad = []
    for k in sorted(set(expected) & got):
        want_shape, _ = expected[k]
        have = tuple(manifest["tensors"][k]["shape"])
        if want_shape != have:
            shape_bad.append((k, have, want_shape))
    if shape_bad:
        rep.err(f"vs model: {len(shape_bad)} shape mismatches, first {shape_bad[:4]}")

    if check_values_flag:
        if meta.get("source") != "random-init" or int(meta.get("seed", -1)) < 0:
            rep.warn("skipping value check: weights are not from a reproducible random-init manifest")
            return
        sd = {}
        for prefix, module in models.items():
            for k, v in module.state_dict().items():
                if "pos_embed" in k:
                    continue
                sd[f"{prefix}.{R.clean_key(k)}"] = v
        bin_path = json_path.with_suffix(".bin")
        mism = 0
        for key, t in R.iter_manifest_tensors(bin_path, manifest):
            ref = sd[key]
            if not torch.equal(t.reshape(-1), ref.detach().reshape(-1)):
                mism += 1
                if mism <= 4:
                    d = (t - ref).abs().max().item()
                    rep.err(f"vs model value mismatch {key}: max|d|={d}")
        rep.stats["value_check"] = f"{len(sd) - mism}/{len(sd)} tensors bit-exact"
        if mism:
            rep.err(f"vs model: {mism}/{len(sd)} tensors differ from the reproducible init")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Verify V-JEPA 2 .bin/.json weight manifests (SPEC §2)")
    ap.add_argument("targets", nargs="*", default=None,
                    help=f"manifest stems or .json paths (default: {DEFAULT_TARGETS})")
    ap.add_argument("--dir", default=None, help="weight directory (default: data/weights)")
    ap.add_argument("--deep", action="store_true", help="scan every float for NaN/Inf (slower)")
    ap.add_argument("--build-model", action="store_true",
                    help="also build the reference PyTorch modules and compare state_dict keys/shapes")
    ap.add_argument("--check-values", action="store_true",
                    help="with --build-model: compare random-init weights bit-exactly")
    args = ap.parse_args(argv)

    weights_dir = Path(args.dir) if args.dir else (PROJECT / "data" / "weights")
    weights_dir = weights_dir if weights_dir.is_absolute() else (PROJECT / weights_dir)
    targets = args.targets if args.targets else list(DEFAULT_TARGETS)

    reports: List[Report] = []
    t_all = time.time()
    for target in targets:
        p = Path(target)
        if p.suffix == ".json":
            json_path = p if p.is_absolute() else (PROJECT / p)
        elif p.is_absolute() or os.sep in target:
            json_path = (p if p.is_absolute() else PROJECT / p).with_suffix(".json")
        else:
            json_path = weights_dir / f"{target}.json"
        json_path = json_path.resolve()
        rep = Report(json_path.stem)
        print(f"[verify] {json_path}", flush=True)
        if not json_path.is_file():
            rep.err(f"missing manifest {json_path}")
        else:
            manifest = verify_manifest(json_path, rep, deep=args.deep)
            if manifest is not None and (args.build_model or args.check_values):
                try:
                    verify_against_model(json_path, rep, args.check_values)
                except Exception as exc:  # noqa: BLE001
                    rep.err(f"model build / comparison failed: {type(exc).__name__}: {exc}")
        for line in rep.lines():
            print(line, flush=True)
        reports.append(rep)

    print(f"\n[summary] {len(reports)} manifest(s) in {time.time()-t_all:.1f}s")
    width = max(len(r.name) for r in reports)
    for r in reports:
        status = "PASS" if r.ok else "FAIL"
        kind = r.stats.get("kind", "?")
        keys = r.stats.get("keys", "?")
        params = r.stats.get("params", "?")
        nbytes = r.stats.get("bytes", "?")
        err = "" if r.ok else f"  ({len(r.errors)} errors)"
        print(f"  {r.name:<{width}}  {status}  kind={kind:<8} keys={keys:<5} params={params:<16} bytes={nbytes}{err}")
    failed = [r.name for r in reports if not r.ok]
    if failed:
        print(f"[summary] FAILED: {failed}", flush=True)
        return 1
    print("[summary] ALL GREEN", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
