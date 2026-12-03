"""Deterministic sample construction for the V-JEPA 2 C++ port.

Builds the small input files under ``data/samples/`` from the official
``notebooks/franka_example_traj.npz`` trajectory:

  samples/clip_8x256.bin   float32 [1,3,8,256,256]   (AC video clip, 2 real frames tiled to T=8)
  samples/actions.bin      float32 [1,7,7]           (poses_to_diff(states), T-1=7 steps)
  samples/states.bin       float32 [1,7,7]           (states without the last frame)
  samples/clip_16x256.bin  float32 [1,3,16,256,256]  (written by export_golden.py, == enc_vitl_256 input)
  samples/mask_ctx.bin     int32   [2,1024]          (written by export_golden.py, pred_vitl context)
  samples/mask_tgt.bin     int32   [2,1024]          (written by export_golden.py, pred_vitl target)

Known fact (docs/SPEC.md section 9): the shipped trajectory only has **2** frames
(``observations`` [1,2,256,256,3] uint8, ``states`` [1,2,7] float32).  The
``T=8`` clip / states are therefore built by a deterministic tiling rule
``index t -> t % 2``; the manifest notes this deviation from the task document.

Preprocessing mirrors ``app/vjepa_droid/transforms.py`` with fixed parameters
(no random crop / flip / auto-augment):
    uint8 frame [H,W,C] -> float32 [C,T,H,W]
    out = (px - 255*mean) / (255*std)     (ImageNet mean/std)
``selfcheck`` re-runs the official torch code path and asserts bit equality.

Rotations: ``poses_to_diff`` mirrors ``app/vjepa_droid/droid.py`` (SciPy
``Rotation.from_euler("xyz", theta, degrees=False)`` = extrinsic xyz, i.e.
``R = Rz(c) @ Ry(b) @ Rx(a)``) but implemented with numpy only, because the
project venv has no SciPy.  ``_SCIPY_REF_ACTIONS`` below are reference values
computed with SciPy 1.8.0 and are asserted by ``selfcheck``.

Usage:
    python tools/prepare_samples.py                 # write data/samples/*
    python tools/prepare_samples.py --selfcheck     # only run the self checks
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import numpy as np

_THIS = Path(__file__).resolve()
ROOT = _THIS.parents[1]                       # <workspace>/vjepa2_cpp
WORKSPACE = ROOT.parent
REPO_ROOT = Path(os.environ.get("VJEPA2_REPO", str(WORKSPACE / "vjepa2"))).resolve()
if not (REPO_ROOT / "src" / "models" / "vision_transformer.py").is_file():
    for _cand in [Path(__file__).resolve().parents[1] / "third_party" / "vjepa2",
                  WORKSPACE / "vjepa2", Path("/home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2")]:
        if (_cand / "src" / "models" / "vision_transformer.py").is_file():
            REPO_ROOT = _cand.resolve()
            break
NPZ_PATH = REPO_ROOT / "notebooks" / "franka_example_traj.npz"
SAMPLES_DIR = ROOT / "data" / "samples"

IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)

T_REAL = 2          # frames actually present in the npz
T_CLIP = 8          # requested clip length (deterministic tiling t % T_REAL)
H = W = 256

# Reference actions computed with SciPy 1.8.0 from the npz (float64, then cast):
#   from scipy.spatial.transform import Rotation
#   ... exactly app/vjepa_droid/droid.py::DROIDVideoDataset.poses_to_diffs
_SCIPY_REF_ACTION_2F = [
    0.09236937761306763, 0.030987204983830452, 0.08427958190441132,
    -0.017164768600146887, -0.009999051991675723, -2.4072757989322326e-05, 0.0,
]


# ---------------------------------------------------------------------------
# rotation math (numpy only; exact SciPy "xyz" extrinsic euler convention)
# ---------------------------------------------------------------------------
def euler_xyz_to_matrix(theta):
    """R = Rz(c) @ Ry(b) @ Rx(a)  (SciPy Rotation.from_euler("xyz", degrees=False))."""
    a, b, c = float(theta[0]), float(theta[1]), float(theta[2])
    ca, sa = np.cos(a), np.sin(a)
    cb, sb = np.cos(b), np.sin(b)
    cc, sc = np.cos(c), np.sin(c)
    return np.array(
        [
            [cc * cb, cc * sb * sa - sc * ca, cc * sb * ca + sc * sa],
            [sc * cb, sc * sb * sa + cc * ca, sc * sb * ca - cc * sa],
            [-sb, cb * sa, cb * ca],
        ],
        dtype=np.float64,
    )


def matrix_to_euler_xyz(R):
    """Inverse of :func:`euler_xyz_to_matrix` (SciPy Rotation.as_euler("xyz"))."""
    R = np.asarray(R, dtype=np.float64)
    cb = float(np.hypot(R[0, 0], R[1, 0]))
    b = float(np.arctan2(-R[2, 0], cb))
    if cb > 1e-8:
        a = float(np.arctan2(R[2, 1], R[2, 2]))
        c = float(np.arctan2(R[1, 0], R[0, 0]))
    else:  # gimbal lock (never hit by the shipped trajectory)
        a = 0.0
        c = float(np.arctan2(-R[0, 1], R[1, 1]))
    return np.array([a, b, c], dtype=np.float64)


def poses_to_diff(start, end):
    """Mirror of SciPy-based ``poses_to_diffs`` for one (prev, next) 7-d pose pair."""
    start = np.asarray(start, dtype=np.float32)
    end = np.asarray(end, dtype=np.float32)
    xyz_diff = (end[:3] - start[:3]).astype(np.float64)
    s_R = euler_xyz_to_matrix(start[3:6].astype(np.float64))
    e_R = euler_xyz_to_matrix(end[3:6].astype(np.float64))
    theta_diff = matrix_to_euler_xyz(e_R @ s_R.T)
    gripper_diff = (end[-1:] - start[-1:]).astype(np.float64)
    return np.concatenate([xyz_diff, theta_diff, gripper_diff], axis=0)


def poses_to_diffs(poses):
    """[T,7] -> [T-1,7] actions (same as DROIDVideoDataset.poses_to_diffs)."""
    poses = np.asarray(poses, dtype=np.float32)
    actions = [poses_to_diff(poses[t], poses[t + 1]) for t in range(len(poses) - 1)]
    return np.stack(actions, axis=0).astype(np.float64)


# ---------------------------------------------------------------------------
# franka trajectory -> clip / actions / states
# ---------------------------------------------------------------------------
def load_franka_npz(path: Path | None = None):
    path = Path(path or NPZ_PATH)
    if not path.exists():
        raise FileNotFoundError(f"missing reference trajectory: {path}")
    data = np.load(path)
    obs = np.asarray(data["observations"])      # [1,2,256,256,3] uint8
    states = np.asarray(data["states"])         # [1,2,7] float32
    if obs.ndim != 5 or obs.shape[0] != 1:
        raise ValueError(f"unexpected observations shape {obs.shape}")
    return obs[0], states[0]                    # [T_real,H,W,C], [T_real,7]


def tile_indices(t_clip: int = T_CLIP, t_real: int = T_REAL) -> np.ndarray:
    """Deterministic tiling rule from the manifest: frame t uses source frame t % t_real."""
    return np.arange(t_clip, dtype=np.int64) % t_real


def franka_frames_8(t_clip: int = T_CLIP) -> np.ndarray:
    """uint8 [T,H,W,C] frames tiled from the 2 real frames."""
    obs, _ = load_franka_npz()
    return obs[tile_indices(t_clip, obs.shape[0])]


def franka_states_8(t_clip: int = T_CLIP) -> np.ndarray:
    """float32 [T,7] states tiled from the 2 real states."""
    _, states = load_franka_npz()
    return states[tile_indices(t_clip, states.shape[0])]


def normalize_frames_uint8(frames_uint8: np.ndarray) -> np.ndarray:
    """[T,H,W,C] uint8 -> [1,C,T,H,W] float32, exactly ``_tensor_normalize_inplace``."""
    frames = np.asarray(frames_uint8)
    if frames.ndim != 4:
        raise ValueError(f"expected [T,H,W,C], got {frames.shape}")
    x = frames.astype(np.float32)                       # [T,H,W,C]
    x = np.transpose(x, (3, 0, 1, 2))                   # [C,T,H,W]
    mean = np.asarray(IMAGENET_MEAN, dtype=np.float32) * np.float32(255.0)
    std = np.asarray(IMAGENET_STD, dtype=np.float32) * np.float32(255.0)
    x = (x - mean[:, None, None, None]) / std[:, None, None, None]
    return np.ascontiguousarray(x[None, ...], dtype=np.float32)


def franka_clip_8x256() -> np.ndarray:
    """[1,3,8,256,256] float32 normalized clip."""
    return normalize_frames_uint8(franka_frames_8())


def franka_actions_states(t_clip: int = T_CLIP):
    """Returns (actions [1,T-1,7] float32, states [1,T-1,7] float32)."""
    states8 = franka_states_8(t_clip)                   # [T,7]
    actions = poses_to_diffs(states8).astype(np.float32)
    inp_states = states8[:-1].astype(np.float32)        # predictor states = drop last frame
    return actions[None, ...], inp_states[None, ...]


# ---------------------------------------------------------------------------
# self checks against the official torch pipeline
# ---------------------------------------------------------------------------
def selfcheck_rotations(atol: float = 1e-6) -> dict:
    """numpy poses_to_diff vs SciPy reference values (hardcoded, see module doc)."""
    _, states = load_franka_npz()
    action = poses_to_diff(states[0], states[1])
    ref = np.asarray(_SCIPY_REF_ACTION_2F, dtype=np.float64)
    max_delta = float(np.max(np.abs(action - ref)))
    if max_delta > atol:
        raise AssertionError(f"poses_to_diff differs from SciPy reference: max|d|={max_delta}")

    # rotation round-trip sanity (also catches convention mistakes)
    theta = np.array([0.3, 0.4, 0.5], dtype=np.float64)
    rt = matrix_to_euler_xyz(euler_xyz_to_matrix(theta))
    if not np.allclose(rt, theta, atol=1e-12):
        raise AssertionError(f"euler roundtrip failed: {rt} vs {theta}")
    return {"poses_to_diff_max_abs_vs_scipy": max_delta, "euler_roundtrip_max_abs": float(np.max(np.abs(rt - theta)))}


def selfcheck_normalize(atol: float = 0.0) -> dict:
    """Compare ``normalize_frames_uint8`` with the official torch implementation.

    ``app/vjepa_droid/transforms.py`` is imported with a stubbed ``cv2`` module
    (the real one imports OpenCV at module import time but never uses it for the
    fixed-parameter normalization path).  We compare
      * ``_tensor_normalize_inplace`` directly (after the uint8->float32 step), and
      * the full ``VideoTransform`` pipeline with deterministic parameters
        (no flip, no auto-augment, scale=(1,1), ratio=(1,1), crop=256), which
        reduces to ``normalize`` for 256x256 inputs.
    """
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    import types

    sys.modules.setdefault("cv2", types.ModuleType("cv2"))
    import torch

    import app.vjepa_droid.transforms as official  # noqa: E402

    frames = franka_frames_8()                          # [8,256,256,3] uint8
    ours = normalize_frames_uint8(frames)               # [1,3,8,256,256] float32

    # 1) official _tensor_normalize_inplace on a [C,T,H,W] tensor
    buf = torch.from_numpy(frames.astype(np.float32)).permute(3, 0, 1, 2).contiguous()  # [C,T,H,W]
    mean = torch.tensor(IMAGENET_MEAN, dtype=torch.float32) * 255.0
    std = torch.tensor(IMAGENET_STD, dtype=torch.float32) * 255.0
    ref_norm = official._tensor_normalize_inplace(buf.clone(), mean, std).numpy()[None, ...]
    d1 = float(np.max(np.abs(ref_norm - ours)))

    # 2) full deterministic VideoTransform
    vt = official.VideoTransform(
        random_horizontal_flip=False,
        random_resize_aspect_ratio=(1.0, 1.0),
        random_resize_scale=(1.0, 1.0),
        reprob=0.0,
        auto_augment=False,
        motion_shift=False,
        crop_size=256,
    )
    ref_full = vt(frames).numpy()[None, ...]
    d2 = float(np.max(np.abs(ref_full - ours)))

    if d1 > atol or d2 > atol:
        raise AssertionError(
            f"normalization mismatch vs official torch: direct={d1}, full_transform={d2} (atol={atol})"
        )
    return {"normalize_direct_official_max_abs": d1, "normalize_full_transform_max_abs": d2}


# ---------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------
def _write_f32(path: Path, arr: np.ndarray) -> dict:
    arr = np.ascontiguousarray(arr, dtype=np.float32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(arr.tobytes())
    return {"file": path.name, "shape": [int(s) for s in arr.shape], "dtype": "float32"}


def _write_i32(path: Path, arr: np.ndarray) -> dict:
    arr = np.ascontiguousarray(arr, dtype=np.int32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(arr.tobytes())
    return {"file": path.name, "shape": [int(s) for s in arr.shape], "dtype": "int32"}


def write_samples(out_dir: Path | None = None) -> dict:
    """Write the trajectory-derived sample files; returns their manifest entries."""
    out_dir = Path(out_dir or SAMPLES_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    clip = franka_clip_8x256()
    actions, states = franka_actions_states()
    entries = {
        "clip_8x256.bin": _write_f32(out_dir / "clip_8x256.bin", clip),
        "actions.bin": _write_f32(out_dir / "actions.bin", actions),
        "states.bin": _write_f32(out_dir / "states.bin", states),
    }
    meta = {
        "source": str(NPZ_PATH),
        "source_frames": T_REAL,
        "tiling_rule": "frame t uses source frame t % 2",
        "clip_8x256.bin": entries["clip_8x256.bin"],
        "actions.bin": entries["actions.bin"],
        "states.bin": entries["states.bin"],
        "preprocess": "(px - 255*mean) / (255*std), ImageNet mean/std, [B,3,T,H,W]",
        "actions_rule": "poses_to_diff: dxyz, deuler(xyz rad, R=Rz@Ry@Rx), dgripper",
    }
    (out_dir / "samples.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return entries


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--selfcheck", action="store_true", help="only run the self checks")
    ap.add_argument("--out-dir", default=str(SAMPLES_DIR))
    args = ap.parse_args(argv)

    results = {}
    try:
        results.update(selfcheck_rotations())
        results.update(selfcheck_normalize())
        print("[prepare_samples] selfcheck OK:", json.dumps(results, indent=1))
    except Exception as exc:  # pragma: no cover - surfaced to the caller
        print(f"[prepare_samples] SELF-CHECK FAILED: {exc}", file=sys.stderr)
        return 1

    if args.selfcheck:
        return 0

    entries = write_samples(Path(args.out_dir))
    print("[prepare_samples] wrote:")
    for name, spec in entries.items():
        nbytes = int(np.prod(spec["shape"])) * 4
        print(f"  {Path(args.out_dir) / name}  shape={spec['shape']}  {nbytes/1e6:.2f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
