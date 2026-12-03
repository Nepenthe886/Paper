"""Reference model builders / weight-manifest helpers for the V-JEPA 2 C++ port.

This module is the single source of truth shared by:
  * tools/export_weights.py   (writes data/weights/<name>.bin|.json)
  * tools/export_golden.py    (runs the official PyTorch modules, dumps goldens)

It *imports the official research repository* (read-only checkout) so that the
reference forward is exactly the upstream implementation.

Environment
-----------
VJEPA2_REPO   path to the facebookresearch/vjepa2 checkout
              (default: <workspace>/vjepa2 next to vjepa2_cpp)
VJEPA2_SEED   default random-init seed (default 0)
"""
from __future__ import annotations

import json
import os
import struct
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Sequence, Tuple

import torch

# ---------------------------------------------------------------------------
# repo import
# ---------------------------------------------------------------------------
_THIS = Path(__file__).resolve()


def _find_repo_root() -> Path:
    """Locate the official facebookresearch/vjepa2 checkout.

    Works both from the development tree and from the deployed tree
    (``paper_ws/src/v-jepa2``), where ``../../vjepa2`` is not the repo.
    Override with ``VJEPA2_REPO``.
    """
    env = os.environ.get("VJEPA2_REPO")
    if env:
        candidates = [Path(env)]
    else:
        bases = []
        for k in (2, 3, 4):
            if len(_THIS.parents) > k:
                bases.append(_THIS.parents[k])
        bases.append(Path("/home/nepenthe/zmf/Paper/Paper-dsh工作区"))
        candidates = [b / "vjepa2" for b in bases]
        candidates.append(Path("/home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2"))
        # deployed layout: <project>/third_party/vjepa2
        candidates.insert(0, _THIS.parents[1] / "third_party" / "vjepa2")
    for cand in candidates:
        try:
            if (cand / "src" / "models" / "vision_transformer.py").is_file():
                return cand.resolve()
        except OSError:
            continue
    raise RuntimeError(
        "cannot locate the official vjepa2 repository; set VJEPA2_REPO=<path to the "
        "facebookresearch/vjepa2 checkout> (e.g. /home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2)"
    )


REPO_ROOT = _find_repo_root()
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.models import ac_predictor as _ac_predictor_mod  # noqa: E402
from src.models import predictor as _predictor_mod  # noqa: E402
from src.models import vision_transformer as _vit_mod  # noqa: E402

DEFAULT_SEED = int(os.environ.get("VJEPA2_SEED", "0"))

# variant -> (builder fn name in vision_transformer, embed_dim, depth, heads, mlp_ratio)
VARIANTS: Dict[str, dict] = {
    "vitl": dict(fn="vit_large", embed_dim=1024, depth=24, num_heads=16, mlp_ratio=4.0),
    "vith": dict(fn="vit_huge", embed_dim=1280, depth=32, num_heads=16, mlp_ratio=4.0),
    "vitg": dict(fn="vit_giant_xformers", embed_dim=1408, depth=40, num_heads=22, mlp_ratio=48.0 / 11.0),
}


# ---------------------------------------------------------------------------
# model builders (mirror src/hub/backbones.py)
# ---------------------------------------------------------------------------
def build_encoder(
    variant: str = "vitl",
    img_size: int = 256,
    num_frames: int = 64,
    seed: int = DEFAULT_SEED,
) -> torch.nn.Module:
    """Build the V-JEPA 2 (RoPE) encoder exactly like the hub does."""
    if variant not in VARIANTS:
        raise KeyError(f"unknown variant {variant!r}, expected one of {sorted(VARIANTS)}")
    torch.manual_seed(int(seed))
    fn = _vit_mod.__dict__[VARIANTS[variant]["fn"]]
    model = fn(
        patch_size=16,
        img_size=(int(img_size), int(img_size)),
        num_frames=int(num_frames),
        tubelet_size=2,
        use_sdpa=True,
        use_SiLU=False,
        wide_SiLU=True,
        uniform_power=False,
        use_rope=True,
    )
    model.eval()
    return model


def build_predictor(
    variant: str = "vitl",
    img_size: int = 256,
    num_frames: int = 64,
    seed: int = DEFAULT_SEED + 1,
) -> torch.nn.Module:
    """Build the 12-layer / 384-d mask-token predictor used during pretraining."""
    torch.manual_seed(int(seed))
    model = _predictor_mod.vit_predictor(
        img_size=(int(img_size), int(img_size)),
        patch_size=16,
        num_frames=int(num_frames),
        tubelet_size=2,
        use_mask_tokens=True,
        embed_dim=VARIANTS[variant]["embed_dim"],
        predictor_embed_dim=384,
        out_embed_dim=None,
        depth=12,
        num_heads=12,
        num_mask_tokens=10,
        use_rope=True,
        uniform_power=False,
        use_sdpa=True,
        use_silu=False,
        wide_silu=True,
    )
    model.eval()
    return model


def build_ac(
    variant: str = "vitg",
    img_size: int = 256,
    num_frames: int = 64,
    seed: int = DEFAULT_SEED,
) -> Tuple[torch.nn.Module, torch.nn.Module]:
    """Build (context encoder, action-conditioned predictor) like the AC hub entry."""
    encoder = build_encoder(variant, img_size=img_size, num_frames=num_frames, seed=seed)
    torch.manual_seed(int(seed) + 1)
    predictor = _ac_predictor_mod.vit_ac_predictor(
        img_size=(int(img_size), int(img_size)),
        patch_size=16,
        num_frames=int(num_frames),
        tubelet_size=2,
        embed_dim=encoder.embed_dim,
    )
    predictor.eval()
    return encoder, predictor


# ---------------------------------------------------------------------------
# config blocks (schema frozen in docs/SPEC.md §2.2)
# ---------------------------------------------------------------------------
def encoder_config(variant: str = "vitl", img_size: int = 256, num_frames: int = 64) -> dict:
    v = VARIANTS[variant]
    return dict(
        img_size=int(img_size),
        patch_size=16,
        num_frames=int(num_frames),
        tubelet_size=2,
        in_chans=3,
        embed_dim=int(v["embed_dim"]),
        depth=int(v["depth"]),
        num_heads=int(v["num_heads"]),
        mlp_ratio=float(v["mlp_ratio"]),
        qkv_bias=True,
        use_rope=True,
        norm_eps=1e-6,
    )


def predictor_config(variant: str = "vitl", img_size: int = 256, num_frames: int = 64) -> dict:
    v = VARIANTS[variant]
    return dict(
        img_size=int(img_size),
        patch_size=16,
        num_frames=int(num_frames),
        tubelet_size=2,
        embed_dim=int(v["embed_dim"]),
        predictor_embed_dim=384,
        out_embed_dim=int(v["embed_dim"]),
        depth=12,
        num_heads=12,
        mlp_ratio=4.0,
        qkv_bias=True,
        use_rope=True,
        num_mask_tokens=10,
        norm_eps=1e-6,
    )


def ac_predictor_config(variant: str = "vitg", img_size: int = 256, num_frames: int = 64) -> dict:
    v = VARIANTS[variant]
    return dict(
        img_size=int(img_size),
        patch_size=16,
        num_frames=int(num_frames),
        tubelet_size=2,
        embed_dim=int(v["embed_dim"]),
        predictor_embed_dim=1024,
        depth=24,
        num_heads=16,
        mlp_ratio=4.0,
        qkv_bias=True,
        use_rope=True,
        is_frame_causal=True,
        action_dim=7,
        use_extrinsics=False,
        norm_eps=1e-6,
    )


# ---------------------------------------------------------------------------
# state dict flattening / cleaning
# ---------------------------------------------------------------------------
def clean_key(key: str) -> str:
    key = key.replace("module.", "")
    key = key.replace("backbone.", "")
    return key


def _is_pos_embed(key: str) -> bool:
    return "pos_embed" in key


def flatten_state_dict(
    models: Mapping[str, torch.nn.Module],
    skip_pos_embed: bool = True,
) -> Dict[str, torch.Tensor]:
    """`{'encoder': m1, 'predictor': m2}` -> {'encoder.xxx': tensor, ...} (float32 CPU)."""
    out: Dict[str, torch.Tensor] = {}
    for prefix, module in models.items():
        for k, v in module.state_dict().items():
            key = f"{prefix}.{clean_key(k)}" if prefix else clean_key(k)
            if skip_pos_embed and _is_pos_embed(key):
                continue
            if not v.is_floating_point():
                v = v.float()
            out[key] = v.detach().to(torch.float32).cpu().contiguous()
    return out


def _write_bin_and_manifest(
    tensors: Mapping[str, torch.Tensor],
    out_bin: Path,
    out_json: Path,
    meta: dict,
) -> None:
    out_bin.parent.mkdir(parents=True, exist_ok=True)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    manifest: Dict[str, dict] = {}
    offset = 0
    with open(out_bin, "wb") as fh:
        for key, t in tensors.items():
            t = t.to(torch.float32).cpu().contiguous()
            nbytes = t.numel() * 4
            manifest[key] = {
                "offset": int(offset),
                "shape": [int(s) for s in t.shape],
                "dtype": "float32",
            }
            fh.write(t.numpy().tobytes())
            offset += nbytes
    doc = {
        "format": "vjepa2-cpp-weights-v1",
        "total_bytes": int(offset),
        "meta": meta,
        "tensors": manifest,
    }
    out_json.write_text(json.dumps(doc, indent=1, sort_keys=False), encoding="utf-8")


def export_model_weights(
    models: Mapping[str, torch.nn.Module],
    out_prefix: Path,
    kind: str,
    encoder_cfg: dict | None = None,
    predictor_cfg: dict | None = None,
    meta_extra: dict | None = None,
) -> Tuple[Path, Path]:
    """Write data/weights/<name>.bin + .json for one checkpoint bundle."""
    tensors = flatten_state_dict(models)
    meta = {
        "source": (meta_extra or {}).get("source", "random-init"),
        "seed": int((meta_extra or {}).get("seed", DEFAULT_SEED)),
        "kind": kind,
        "name": (meta_extra or {}).get("name", out_prefix.name),
        "encoder": encoder_cfg,
        "predictor": predictor_cfg,
    }
    if meta_extra:
        meta.update({k: v for k, v in meta_extra.items() if k not in meta or k == "source"})
    bin_path = out_prefix.with_suffix(".bin")
    json_path = out_prefix.with_suffix(".json")
    _write_bin_and_manifest(tensors, bin_path, json_path, meta)
    return bin_path, json_path


# ---------------------------------------------------------------------------
# loading our manifest back into reference modules (used by golden export)
# ---------------------------------------------------------------------------
def read_manifest(json_path: Path) -> dict:
    return json.loads(Path(json_path).read_text(encoding="utf-8"))


def iter_manifest_tensors(bin_path: Path, manifest: dict) -> Iterable[Tuple[str, torch.Tensor]]:
    order = sorted(manifest["tensors"].items(), key=lambda kv: kv[1]["offset"])
    with open(bin_path, "rb") as fh:
        for key, spec in order:
            shape = tuple(int(s) for s in spec["shape"])
            count = 1
            for s in shape:
                count *= s
            fh.seek(int(spec["offset"]))
            raw = fh.read(count * 4)
            if len(raw) != count * 4:
                raise IOError(f"short read for {key} in {bin_path}")
            yield key, torch.frombuffer(bytearray(raw), dtype=torch.float32).reshape(shape)


def assign_manifest(
    models: Mapping[str, torch.nn.Module],
    bin_path: Path,
    json_path: Path,
    strict: bool = True,
) -> Dict[str, int]:
    """Load our exported weights back into the *reference* modules.

    Returns counters. Ensures the exported manifest and the PyTorch reference model
    stay bit-identical (used by export_golden.py).
    """
    manifest = read_manifest(json_path)
    expected: Dict[str, Tuple[str, torch.Tensor]] = {}
    for prefix, module in models.items():
        for k, v in module.state_dict().items():
            if "pos_embed" in k:
                continue
            key = f"{prefix}.{clean_key(k)}" if prefix else clean_key(k)
            expected[key] = (prefix, v)
    loaded = skipped = 0
    extra: List[str] = []
    seen = set()
    # Streaming copy: never materialise the whole checkpoint in RAM (AC ckpt ~5.3 GB).
    with torch.no_grad():
        for key, t in iter_manifest_tensors(bin_path, manifest):
            seen.add(key)
            if key not in expected:
                extra.append(key)
                continue
            prefix, param = expected[key]
            if tuple(t.shape) != tuple(param.shape):
                raise ValueError(
                    f"shape mismatch for {key}: manifest {tuple(t.shape)} vs model {tuple(param.shape)}"
                )
            param.copy_(t.to(dtype=param.dtype, device=param.device))
            del t
            loaded += 1
    missing = [k for k in expected if k not in seen]
    if missing and strict:
        raise KeyError(f"manifest missing {len(missing)} keys, e.g. {missing[:8]}")
    skipped = len(missing)
    return {
        "loaded": loaded,
        "skipped": skipped,
        "missing_keys": missing[:16],
        "extra_in_manifest": len(extra),
        "extra_keys": sorted(extra)[:16],
    }


# ---------------------------------------------------------------------------
# misc helpers
# ---------------------------------------------------------------------------
def set_seed(seed: int) -> None:
    torch.manual_seed(int(seed))


def randn(shape: Sequence[int], seed: int, dtype=torch.float32) -> torch.Tensor:
    """Deterministic generator independent of global RNG state."""
    gen = torch.Generator(device="cpu")
    gen.manual_seed(int(seed))
    return torch.randn(*[int(s) for s in shape], generator=gen, dtype=dtype)


def contiguous_randn(shape: Sequence[int], seed: int) -> torch.Tensor:
    return randn(shape, seed).contiguous()
