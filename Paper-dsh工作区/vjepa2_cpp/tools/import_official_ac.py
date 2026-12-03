#!/usr/bin/env python3
"""Import the official V-JEPA 2-AC checkpoint from a safetensors mirror.

Why this tool exists: on this machine ``dl.fbaipublicfiles.com`` is unreachable, but a
community mirror of the *official* Meta AC checkpoint is published on Hugging Face
(``lucid-dl/vjepa2-ac-vitg``, ``OFFICIAL/model.safetensors``).  Its metadata records
``source: https://dl.fbaipublicfiles.com/vjepa2/vjepa2-ac-vitg.pt`` and the tensor
set matches the official state_dict (``encoder.*`` + ``predictor.*``, 784 tensors),
except that the patch-embed conv is named ``patch_embed.weight/bias`` instead of
``patch_embed.proj.weight/bias``.

This script converts it to the frozen C++ weight format (docs/SPEC.md §2):

    data/weights/ac_vitg_real.bin / .json

and verifies that the manifest loads into the official PyTorch AC modules with
``assign_manifest(strict=True)`` (784/784 keys).

Usage (memory-safe: one tensor at a time, ~5.3 GB output):

    tools/heavy_run.sh -- .venv/bin/python tools/import_official_ac.py \
        --src data/weights/_ckpt/ac_vitg_official.safetensors \
        --out data/weights/ac_vitg_real
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import torch

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import vjepa2_ref as R  # noqa: E402

DEFAULT_SRC = ROOT / "data" / "weights" / "_ckpt" / "ac_vitg_official.safetensors"
DEFAULT_OUT = ROOT / "data" / "weights" / "ac_vitg_real"
HF_REPO = "lucid-dl/vjepa2-ac-vitg"
HF_REVISION = "688fec731b6b3e44a2538ac174629eca65487fd3"


def sha256_file(path: Path, chunk: int = 1 << 24) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def remap_key(key: str) -> str:
    # HF/converted naming -> official state_dict naming used by the C++ manifests
    return key.replace("encoder.patch_embed.weight", "encoder.patch_embed.proj.weight") \
              .replace("encoder.patch_embed.bias", "encoder.patch_embed.proj.bias")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", default=str(DEFAULT_SRC))
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="output prefix (writes .bin/.json)")
    args = ap.parse_args(argv)

    try:
        from safetensors import safe_open
    except ImportError:
        raise SystemExit("safetensors is required: pip install safetensors")

    src = Path(args.src)
    if not src.exists():
        raise SystemExit(f"missing source safetensors: {src}")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    bin_path = out.with_suffix(".bin")
    json_path = out.with_suffix(".json")

    print(f"[import] source: {src} ({src.stat().st_size/1e9:.2f} GB)")
    print("[import] hashing source ...")
    src_sha = sha256_file(src)
    print(f"[import] sha256 = {src_sha}")

    manifest: dict[str, dict] = {}
    offset = 0
    n = 0
    with safe_open(str(src), framework="pt", device="cpu") as f:
        hf_meta = f.metadata() or {}
        keys = list(f.keys())
        print(f"[import] {len(keys)} tensors; hf metadata format={hf_meta.get('format')} "
              f"source={hf_meta.get('source')}")
        with open(bin_path, "wb") as fh:
            for key in keys:
                t = f.get_tensor(key)
                if t.dtype != torch.float32:
                    t = t.float()
                t = t.detach().cpu().contiguous()
                new_key = remap_key(key)
                if new_key in manifest:
                    raise RuntimeError(f"key collision after remap: {new_key}")
                raw = t.numpy().tobytes()
                fh.write(raw)
                manifest[new_key] = {"offset": int(offset), "shape": [int(s) for s in t.shape],
                                     "dtype": "float32"}
                offset += len(raw)
                n += 1
    print(f"[import] wrote {n} tensors, {offset} bytes -> {bin_path}")

    cfg = {"encoder": R.encoder_config("vitg", img_size=256, num_frames=64),
           "predictor": R.ac_predictor_config("vitg", img_size=256, num_frames=64)}
    meta = {
        "source": f"ckpt:{src}",
        "seed": -1,
        "kind": "ac",
        "name": out.name,
        "variant": "ac",
        "arch": "vjepa2_ac_vit_giant",
        "encoder": cfg["encoder"],
        "predictor": cfg["predictor"],
        "ckpt_format": "hf-safetensors (official Meta weights mirrored on HF)",
        "hf_repo": HF_REPO,
        "hf_revision": HF_REVISION,
        "hf_metadata": {k: str(v) for k, v in hf_meta.items()},
        "ckpt_sha256": src_sha,
        "torch": torch.__version__,
        "remap": "encoder.patch_embed.{weight,bias} -> encoder.patch_embed.proj.{weight,bias}",
    }
    doc = {"format": "vjepa2-cpp-weights-v1", "total_bytes": offset, "meta": meta,
           "tensors": manifest}
    json_path.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    print(f"[import] wrote manifest {json_path} ({len(manifest)} keys)")

    # ---- verify: load into the official PyTorch AC modules ---------------------
    print("[import] verifying with official PyTorch AC modules (strict assign) ...")
    enc, pred = R.build_ac("vitg")
    stats = R.assign_manifest({"encoder": enc, "predictor": pred}, bin_path, json_path, strict=True)
    expected = 784
    print(f"[import] assign_manifest: loaded={stats['loaded']} skipped={stats['skipped']} "
          f"extra_in_manifest={stats['extra_in_manifest']}")
    if stats["loaded"] != expected or stats["skipped"] != 0:
        raise SystemExit(f"verification FAILED: expected {expected} keys, got {stats}")
    print("[import] OK — real official AC weights ready")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
