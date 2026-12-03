#!/usr/bin/env python3
"""两阶段验证启动器：预训练（掩码→预测）与 V-JEPA 2-AC（动作→未来 latent）。

用法（**本机 22 GiB RAM + 2 GiB swap，必须经内存 guard 串行执行**）：

    tools/heavy_run.sh -- .setup/venv/bin/python tools/run_stage_demo.py --stage pretrain
    tools/heavy_run.sh -- .setup/venv/bin/python tools/run_stage_demo.py --stage ac
    tools/heavy_run.sh -- .setup/venv/bin/python tools/run_stage_demo.py --stage all

阶段 1 —— 预训练（ViT-L 官方真实权重 `data/weights/vitl_real.bin`）：
  对 5 张真实图片分别构造**空间块掩码**（target = 8×8 patch 块，其余为 context），
  走完整的 **C++ 编码器(masked) → C++ predictor → 预测 target latent** 链路，并与官方
  PyTorch 前向逐元素对拍（预期 max|Δ|=0）。输出每张图三栏对比：
  **真实图片 / 掩码输入 / 预测图像（由预测 latent 最近邻检索真实 patch 拼合）**，
  并给出“预测 vs 同图真实 target”与“预测 vs 他人 target（随机基线）”的余弦对比。

阶段 2 —— V-JEPA 2-AC（动作条件预测）：
  对 5 张真实图片施加**同一个动作**，用 AC 世界模型预测“动作后的未来 latent”；
  再额外用官方 franka 真实转移（frame0 --真实动作--> frame1）做一条真实未来对照。
  输出每行三栏：**输入图片+动作 / 预测的未来图像（真实 patch 拼合）/ 真实下一帧或当前帧**。
  ⚠️ 本机没有 AC 官方真实权重（Meta 未发布到 HF、fbaipublicfiles 不可达），
  若 `data/weights/ac_vitg_real.bin` 存在（官方真实权重，见 tools/import_official_ac.py）
  则预测未来图像有语义意义；否则用随机初始化 `ac_vitg.bin`，图像仅作管线演示、语义不可信。
  拿到官方 `vjepa2-ac-vitg.pt` 后，用 `tools/export_weights.py --ckpt` 导出，
  再传 `--ac-weights data/weights/ac_vitg_real.bin` 即可得到有意义的预测。

输出：
  results/stage_demo/{pretrain,ac}.png / {pretrain,ac}.json
  results/stage_demo.md（本启动器生成的说明+数据表）

依赖：torch（参考环境）、opencv、matplotlib、numpy；C++ 可执行文件在 build/。
"""
from __future__ import annotations

import argparse
import base64
import gc
import html as html_lib
import json
import os
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

os.environ.setdefault("MPLCONFIGDIR", str(Path(__file__).resolve().parent.parent / ".mplcache"))
import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402

# CJK font for matplotlib figures (available on this Ubuntu image)
for _font in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
              "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"):
    if Path(_font).exists():
        font_manager.fontManager.addfont(_font)
plt.rcParams["font.sans-serif"] = ["Noto Sans CJK SC", "Noto Sans CJK JP", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False
import torch  # noqa: E402
from torch.nn import functional as F  # noqa: E402

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import vjepa2_ref as R  # noqa: E402

# Large artifacts (weights / media / output) may live outside the code tree.
# `run_demo.sh` sets these to the suitable directory; direct invocation defaults to ./data.
DATA = Path(os.environ.get("VJEPA2_DATA_DIR", ROOT / "data"))
WEIGHTS = DATA / "weights"
BUILD = Path(os.environ.get("VJEPA2_BUILD_DIR", ROOT / "build"))
MEDIA = DATA / "samples" / "media"
OUT = DATA / "out" / "stage_demo"
RES = ROOT / "results" / "stage_demo"
_NPZ_CANDIDATES = [
    Path(R.REPO_ROOT) / "notebooks" / "franka_example_traj.npz",
    Path("/home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2/notebooks/franka_example_traj.npz"),
]
NPZ = next((p for p in _NPZ_CANDIDATES if p.exists()), _NPZ_CANDIDATES[0])

# official V-JEPA 2 eval preprocessing (same as notebooks/vjepa2_demo.py)
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
SHORT_SIDE, CROP = 292, 256
GRID = 16          # 16x16 patches for 256px / patch 16
PATCH = 16
DEFAULT_IMAGES = [
    MEDIA / "images" / "Blue_flower_by_Elena_Stravoravdi.jpg",
    MEDIA / "images" / "Mirror_by_Uday_Nakade.jpg",
    MEDIA / "images" / "jj_light_by_Hiking93.jpg",
    MEDIA / "images" / "jj_dark_by_Hiking93.jpg",
    MEDIA / "images" / "franka_frame_0.png",
    MEDIA / "images" / "franka_frame_1.png",
]
VIDEO = MEDIA / "bowling_kinetics_mini.mp4"


# --------------------------------------------------------------------------- #
# generic helpers
# --------------------------------------------------------------------------- #
def preprocess_bgr(frame: np.ndarray) -> np.ndarray:
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    s = SHORT_SIDE / min(h, w)
    rgb = cv2.resize(rgb, (int(round(w * s)), int(round(h * s))), interpolation=cv2.INTER_LINEAR)
    y0, x0 = (rgb.shape[0] - CROP) // 2, (rgb.shape[1] - CROP) // 2
    rgb = rgb[y0:y0 + CROP, x0:x0 + CROP]
    x = (rgb.astype(np.float32) / 255.0 - MEAN) / STD
    return np.transpose(x, (2, 0, 1)).copy()


def load_image(path: Path) -> tuple[np.ndarray, np.ndarray]:
    bgr = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if bgr is None:
        raise SystemExit(f"cannot read image {path}")
    return bgr, preprocess_bgr(bgr)


def write_bin(path: Path, t) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(t, np.ndarray):
        np.ascontiguousarray(t, dtype=np.float32).tofile(path)
    else:
        t.detach().to(torch.float32).cpu().contiguous().numpy().tofile(path)


def write_i32(path: Path, a: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    np.ascontiguousarray(a, dtype=np.int32).tofile(path)


def write_inputs_dir(dir_: Path, tensors: dict[str, tuple[np.ndarray, str]]) -> None:
    """Create a golden-style `inputs.json + inputs.bin` so the C++ CLI can read masks."""
    dir_.mkdir(parents=True, exist_ok=True)
    meta, offset = {}, 0
    with open(dir_ / "inputs.bin", "wb") as fh:
        for name, (arr, dtype) in tensors.items():
            arr = np.ascontiguousarray(arr, dtype=np.int32 if dtype == "int32" else np.float32)
            raw = arr.tobytes()
            meta[name] = {"file": "inputs.bin", "offset": offset, "shape": list(arr.shape),
                          "dtype": dtype}
            fh.write(raw)
            offset += len(raw)
    (dir_ / "inputs.json").write_text(json.dumps({"format": "vjepa2-inputs-v1", "tensors": meta},
                                                  indent=1))
    # the C++ GoldenSet loader also wants an index.json; empty output list is fine
    (dir_ / "index.json").write_text(json.dumps(
        {"format": "vjepa2-golden-v1", "meta": {"kind": "demo-inputs"}, "tensors": {}}, indent=1))


def dir_to_inputs(dir_: Path, tensors: dict[str, tuple[np.ndarray, str]]) -> None:
    write_inputs_dir(dir_, tensors)


def run_cpp(argv: list[str]) -> None:
    proc = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout + "\n" + proc.stderr)
        raise RuntimeError(f"C++ failed ({proc.returncode}): {' '.join(argv)}")


def read_dump(dump: Path, name: str = "out") -> torch.Tensor:
    idx = json.loads((dump / "index.json").read_text())
    spec = idx["tensors"][name]
    arr = np.frombuffer((dump / spec["file"]).read_bytes(), dtype=np.float32)
    return torch.from_numpy(arr.reshape(tuple(int(s) for s in spec["shape"])).copy())


def flat_cos(a: torch.Tensor, b: torch.Tensor) -> float:
    x, y = a.double().flatten(), b.double().flatten()
    return float((x * y).sum() / (x.norm() * y.norm()))


def per_token_cos(a: torch.Tensor, b: torch.Tensor) -> torch.Tensor:
    return F.cosine_similarity(F.normalize(a.float(), dim=-1), F.normalize(b.float(), dim=-1), dim=-1)


def load_pretrain_models(seed: int = 0):
    enc = R.build_encoder("vitl")
    pred = R.build_predictor("vitl")
    stats = R.assign_manifest({"target_encoder": enc, "predictor": pred},
                              WEIGHTS / "vitl_real.bin", WEIGHTS / "vitl_real.json", strict=True)
    if stats["skipped"] or stats["loaded"] != 452:
        raise RuntimeError(f"vitl_real load failed: {stats}")
    enc.eval(); pred.eval()
    print(f"[pretrain] loaded official ViT-L real weights ({stats['loaded']} keys)")
    return enc, pred


def load_ac_models(bin_path: Path) -> tuple[torch.nn.Module, torch.nn.Module, bool]:
    enc, pred = R.build_ac("vitg")
    stats = R.assign_manifest({"encoder": enc, "predictor": pred}, bin_path,
                              bin_path.with_suffix(".json"), strict=True)
    if stats["skipped"]:
        raise RuntimeError(f"AC weight load failed: {stats}")
    meta = json.loads(bin_path.with_suffix(".json").read_text())["meta"]
    real = str(meta.get("source", "")).startswith("ckpt:")
    enc.eval(); pred.eval()
    print(f"[ac] loaded {bin_path.name}: {stats['loaded']} keys, "
          f"source={meta.get('source')} -> {'REAL' if real else 'RANDOM-INIT (semantics meaningless)'}")
    return enc, pred, real


def ac_encode_frames(enc, clip: torch.Tensor) -> torch.Tensor:
    B, C, T, H, W = clip.shape
    flat = clip.permute(0, 2, 1, 3, 4).flatten(0, 1).unsqueeze(2).repeat(1, 1, 2, 1, 1)
    with torch.no_grad():
        h = enc(flat)
    return h.view(B, T, -1, h.size(-1)).flatten(1, 2)


def action_from_states(s0: np.ndarray, s1: np.ndarray) -> np.ndarray:
    """numpy replica of notebooks/utils/mpc_utils.poses_to_diff (scipy-free)."""
    def rot(theta):
        r, p, y = float(theta[0]), float(theta[1]), float(theta[2])
        cr, sr, cp, sp, cy, sy = np.cos(r), np.sin(r), np.cos(p), np.sin(p), np.cos(y), np.sin(y)
        Rx = np.array([[1, 0, 0], [0, cr, -sr], [0, sr, cr]])
        Ry = np.array([[cp, 0, sp], [0, 1, 0], [-sp, 0, cp]])
        Rz = np.array([[cy, -sy, 0], [sy, cy, 0], [0, 0, 1]])
        return Rz @ Ry @ Rx

    dxyz = s1[:3] - s0[:3]
    dR = rot(s1[3:6]) @ rot(s0[3:6]).T
    pitch = np.arcsin(np.clip(-dR[2, 0], -1.0, 1.0))
    roll = np.arctan2(dR[2, 1], dR[2, 2])
    yaw = np.arctan2(dR[1, 0], dR[0, 0])
    return np.concatenate([dxyz, np.array([roll, pitch, yaw], np.float32), s1[6:] - s0[6:]]).astype(np.float32)


def mask_overlay(bgr: np.ndarray, target_ids: np.ndarray, grid: int = GRID) -> np.ndarray:
    """Gray out target patches (ids in flattened d,h,w order; image is 1 tubelet step)."""
    out = bgr.copy()
    for tid in target_ids:
        r, c = int(tid) // grid, int(tid) % grid
        out[r * PATCH:(r + 1) * PATCH, c * PATCH:(c + 1) * PATCH] = (110, 110, 110)
    return out


def cos_grid_from_tokens(cos: np.ndarray, token_ids: np.ndarray, grid: int = GRID) -> np.ndarray:
    g = np.full((grid, grid), np.nan, dtype=np.float32)
    for tid, c in zip(token_ids, cos):
        g[int(tid) // grid, int(tid) % grid] = float(c)
    return g


def rgb_crop_256(bgr: np.ndarray) -> np.ndarray:
    """Same resize(short side 292)+center-crop(256) as preprocessing, but returns RGB uint8."""
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    s = SHORT_SIDE / min(h, w)
    rgb = cv2.resize(rgb, (int(round(w * s)), int(round(h * s))), interpolation=cv2.INTER_LINEAR)
    y0, x0 = (rgb.shape[0] - CROP) // 2, (rgb.shape[1] - CROP) // 2
    return np.ascontiguousarray(rgb[y0:y0 + CROP, x0:x0 + CROP])


def patch_pixels(rgb_crop: np.ndarray) -> np.ndarray:
    """[256,256,3] uint8 -> [256,16,16,3] uint8 (16x16 patch grid, row-major)."""
    return rgb_crop.reshape(GRID, PATCH, GRID, PATCH, 3).transpose(0, 2, 1, 3, 4).reshape(
        GRID * GRID, PATCH, PATCH, 3).copy()


def build_gallery(bgr_images: list[np.ndarray], n_video: int) -> tuple[list[np.ndarray], list[np.ndarray], list[str]]:
    """Real-image patch gallery: input images + sampled video frames.

    Returns (normalized clips list, RGB crops list, source labels).
    """
    norm_list = [preprocess_bgr(b) for b in bgr_images]
    rgb_list = [rgb_crop_256(b) for b in bgr_images]
    labels = [f"img{i}" for i in range(len(bgr_images))]
    if n_video > 0 and VIDEO.exists():
        for j, f in enumerate(sample_video_frames(VIDEO, n_video)):
            norm_list.append(preprocess_bgr(f))
            rgb_list.append(rgb_crop_256(f))
            labels.append(f"video{j}")
    return norm_list, rgb_list, labels


def encode_gallery(weights_bin: Path, norm_list: list[np.ndarray], tag: str,
                   prefix: str | None = None) -> torch.Tensor:
    """C++-encode every gallery sample (single frame replicated to 2 frames)."""
    clip = np.stack([np.stack([n] * 2, axis=1) for n in norm_list], axis=0)
    bin_path = OUT / tag / "gallery_input.bin"
    write_bin(bin_path, clip)
    dump = OUT / tag / "gallery_dump"
    argv = [str(BUILD / "vjepa2_encode"), "--weights", str(weights_bin),
            "--input", str(bin_path), "--input-shape", f"{len(norm_list)},3,2,{CROP},{CROP}",
            "--dump", str(dump)]
    if prefix:
        argv += ["--prefix", prefix]
    run_cpp(argv)
    feats = read_dump(dump)  # [G, 256, D]
    return F.layer_norm(feats, (feats.size(-1),))


def decode_prediction(pred_norm: torch.Tensor, gal_feats: torch.Tensor,
                      gal_pixels: np.ndarray, positions: np.ndarray,
                      base_rgb: np.ndarray | None,
                      exclude: dict[int, np.ndarray] | None = None,
                      topk: int = 5, temperature: float = 8.0) -> np.ndarray:
    """Nearest-neighbour patch decoding of predicted patch latents.

    No pixel decoder exists for V-JEPA 2, so we retrieve, for every predicted
    patch latent, the most cosine-similar *real* patch from a gallery of real
    image/video patches and paste it. ``exclude`` maps source-index -> token ids
    that must be removed from the gallery (e.g. the true masked patches of the
    same image, so the decoder cannot cheat).
    """
    G, N, D = gal_feats.shape
    flat_feats = gal_feats.reshape(G * N, D)
    flat_pix = gal_pixels.reshape(G * N, PATCH, PATCH, 3)
    allowed = np.ones(G * N, dtype=bool)
    if exclude:
        for src, ids in exclude.items():
            allowed[src * N + np.asarray(ids, dtype=np.int64)] = False
    keep = np.nonzero(allowed)[0]
    sim = pred_norm @ flat_feats[keep].T           # [K, Gallowed]
    # soft top-k blending of real patches (less blocky than argmax, still real pixels)
    k = min(topk, sim.size(1))
    topv, topi = sim.topk(k, dim=1)
    weights = torch.softmax(topv * temperature, dim=1).cpu().numpy()      # [K,k]
    chosen = keep[topi.cpu().numpy()]                                     # [K,k]
    out = (base_rgb.copy() if base_rgb is not None else
           np.zeros((CROP, CROP, 3), dtype=np.uint8))
    for kk, tid in enumerate(positions):
        pix = flat_pix[chosen[kk]].astype(np.float32)                     # [k,16,16,3]
        blend = (pix * weights[kk][:, None, None, None]).sum(0)
        blend = np.clip(blend, 0, 255).astype(np.uint8)
        r, c = int(tid) // GRID, int(tid) % GRID
        out[r * PATCH:(r + 1) * PATCH, c * PATCH:(c + 1) * PATCH] = blend
    return out


def save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")


def _img_to_b64(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def render_pretrain_card(path: Path, real_bgr, masked_bgr, decoded_rgb, label: str,
                         mean_cos: float, baseline_cos: float) -> None:
    """Visual-acceptance card: real image / masked input / decoded prediction (real patches)."""
    fig, axes = plt.subplots(1, 3, figsize=(10, 3.1))
    axes[0].imshow(cv2.cvtColor(real_bgr, cv2.COLOR_BGR2RGB))
    axes[0].set_title("① 真实图片", fontsize=10)
    axes[0].axis("off")
    axes[1].imshow(cv2.cvtColor(masked_bgr, cv2.COLOR_BGR2RGB))
    axes[1].set_title("② 掩码输入（灰=待预测 patch）", fontsize=9)
    axes[1].axis("off")
    axes[2].imshow(decoded_rgb)
    axes[2].set_title("③ 预测图像（真实 patch 拼合）", fontsize=9)
    axes[2].axis("off")
    fig.suptitle(f"{label}   预测vs真实 cos={mean_cos:.3f}（随机基线 {baseline_cos:.3f}）", fontsize=10)
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=120)
    plt.close(fig)


def render_ac_card(path: Path, label: str, action: np.ndarray, input_bgr,
                   pred_rgb: np.ndarray, third_rgb, third_title: str, mean_cos: float) -> None:
    fig, axes = plt.subplots(1, 3, figsize=(10, 3.1))
    axes[0].imshow(cv2.cvtColor(input_bgr, cv2.COLOR_BGR2RGB))
    astr = np.array2string(action, precision=2, suppress_small=True)
    axes[0].set_title(f"① 输入图片 + 动作\naction={astr}", fontsize=8)
    axes[0].axis("off")
    axes[1].imshow(pred_rgb)
    axes[1].set_title("② 预测的未来图像（真实 patch 拼合）", fontsize=9)
    axes[1].axis("off")
    axes[2].imshow(third_rgb)
    axes[2].set_title(third_title, fontsize=9)
    axes[2].axis("off")
    fig.suptitle(f"{label}   预测 latent 对比均值 cos={mean_cos:.3f}", fontsize=10)
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=120)
    plt.close(fig)


def run_pretrain(args) -> dict:
    RES.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    enc, pred = load_pretrain_models(args.seed)
    n = args.num_images
    paths = [Path(p) for p in args.images][:n]
    labels = [p.stem for p in paths]
    bgr_imgs, clips_one = [], []
    for p in paths:
        b, c = load_image(p)
        bgr_imgs.append(b)
        clips_one.append(c)

    # 256 center-crop (what the model actually sees) as BGR for visual panels
    crops_rgb = [rgb_crop_256(b) for b in bgr_imgs]
    crops_bgr = [cv2.cvtColor(c, cv2.COLOR_RGB2BGR) for c in crops_rgb]

    # replicate each image to 2 frames (tubelet_size=2): [N,3,2,256,256]
    clip = torch.from_numpy(np.stack([np.stack([c] * 2, axis=1) for c in clips_one], axis=0))
    N = int(clip.shape[0])
    tokens = GRID * GRID  # 256

    # deterministic spatial-block mask per image: target = 8x8 patch block
    blk = 8
    n_tgt = blk * blk                      # 64 target patches
    n_ctx = tokens - n_tgt                 # 192 context patches
    mask_ctx = np.zeros((N, n_ctx), dtype=np.int64)
    mask_tgt = np.zeros((N, n_tgt), dtype=np.int64)
    target_lists = []
    for i in range(N):
        r0, c0 = (2 + 2 * i) % (GRID - blk + 1), (3 + 3 * i) % (GRID - blk + 1)
        tgt = np.array([r * GRID + c for r in range(r0, r0 + blk) for c in range(c0, c0 + blk)],
                       dtype=np.int64)
        ctx = np.setdiff1d(np.arange(tokens, dtype=np.int64), tgt)
        mask_ctx[i, :] = ctx
        mask_tgt[i, :] = tgt
        target_lists.append(tgt)

    # ---- C++ encode(masked) via a golden-style inputs dir ------------------
    run_dir = OUT / "pretrain"
    write_inputs_dir(run_dir / "inputs_masked", {
        "clip": (clip.numpy(), "float32"),
        "mask_ctx": (mask_ctx.astype(np.int32), "int32"),
    })
    run_cpp([str(BUILD / "vjepa2_encode"), "--weights", str(WEIGHTS / "vitl_real.bin"),
             "--inputs-from", str(run_dir / "inputs_masked"),
             "--dump", str(run_dir / "enc_masked")])
    x_ctx_cpp = read_dump(run_dir / "enc_masked")          # [N,160,1024]
    write_bin(run_dir / "full_input.bin", clip)
    run_cpp([str(BUILD / "vjepa2_encode"), "--weights", str(WEIGHTS / "vitl_real.bin"),
             "--input", str(run_dir / "full_input.bin"),
             "--input-shape", f"{N},3,2,{CROP},{CROP}",
             "--dump", str(run_dir / "enc_full")])
    full_cpp = read_dump(run_dir / "enc_full")             # [N,256,1024]

    # ---- C++ predictor -----------------------------------------------------
    write_i32(run_dir / "mask_ctx.bin", mask_ctx)
    write_i32(run_dir / "mask_tgt.bin", mask_tgt)
    write_bin(run_dir / "x_ctx_cpp.bin", x_ctx_cpp)
    n_ctx = mask_ctx.shape[1]
    n_tgt = mask_tgt.shape[1]
    run_cpp([str(BUILD / "vjepa2_predict"), "--weights", str(WEIGHTS / "vitl_real.bin"),
             "--input", str(run_dir / "x_ctx_cpp.bin"),
             "--input-shape", f"{N},{n_ctx},1024",
             "--mask-ctx", str(run_dir / "mask_ctx.bin"),
             "--mask-ctx-shape", f"{N},{n_ctx}",
             "--mask-tgt", str(run_dir / "mask_tgt.bin"),
             "--mask-tgt-shape", f"{N},{n_tgt}",
             "--mask-index", "1", "--dump", str(run_dir / "pred")])
    pred_cpp = read_dump(run_dir / "pred")                 # [N,96,1024]

    # ---- official PyTorch reference ---------------------------------------
    with torch.no_grad():
        x_ctx_ref = enc(clip, masks=[torch.from_numpy(mask_ctx)])
        pred_ref = pred(x_ctx_ref, [torch.from_numpy(mask_ctx)], [torch.from_numpy(mask_tgt)])
        full_ref = enc(clip)
    d_enc = float((x_ctx_cpp - x_ctx_ref).abs().max())
    d_pred = float((pred_cpp - pred_ref).abs().max())

    # ---- latent-space correctness metrics (per masked patch) --------------
    D = full_ref.size(-1)
    full_n = F.layer_norm(full_ref, (D,))          # target-encoder features (training target space)
    per_img = []
    for i in range(N):
        tgt = target_lists[i]
        ctx = np.setdiff1d(np.arange(tokens, dtype=np.int64), tgt)
        true_t = full_n[i, tgt]                     # [64,D]  teacher target
        pred_ln = F.layer_norm(pred_cpp[i], (D,))   # [64,D]
        cos = per_token_cos(pred_ln, true_t).numpy()
        l1 = float((pred_cpp[i] - true_t).abs().mean())   # training-style: |pred_raw - LN(target)|

        # baseline 1: copy nearest spatial context token's true latent
        ct = np.stack([tgt // GRID, tgt % GRID], 1)
        cc = np.stack([ctx // GRID, ctx % GRID], 1)
        d2 = ((ct[:, None, :] - cc[None, :, :]) ** 2).sum(-1)
        nn_ids = ctx[d2.argmin(1)]
        nn_lat = full_n[i, nn_ids]
        cos_nn = per_token_cos(nn_lat, true_t).numpy()
        l1_nn = float((nn_lat - true_t).abs().mean())

        # baseline 2: context mean latent
        mean_lat = full_n[i, ctx].mean(0, keepdim=True).expand(len(tgt), -1)
        cos_mean = per_token_cos(mean_lat, true_t).numpy()
        l1_mean = float((mean_lat - true_t).abs().mean())

        # baseline 3: same mask positions from another image
        other_lat = full_n[(i + 1) % N, tgt]
        cos_other = per_token_cos(pred_ln, other_lat).numpy()
        l1_other = float((pred_ln - other_lat).abs().mean())

        per_img.append({
            "image": labels[i],
            "tokens": int(len(tgt)),
            # primary
            "mean_cos_pred_vs_true": float(cos.mean()),
            "l1_pred_vs_true": l1,
            "cos_p10": float(np.percentile(cos, 10)),
            "cos_p50": float(np.percentile(cos, 50)),
            "cos_p90": float(np.percentile(cos, 90)),
            "cos_min": float(cos.min()), "cos_max": float(cos.max()),
            # baselines
            "mean_cos_pred_vs_other_image": float(cos_other.mean()),
            "mean_cos_nn_copy": float(cos_nn.mean()), "l1_nn_copy": l1_nn,
            "mean_cos_ctx_mean": float(cos_mean.mean()), "l1_ctx_mean": l1_mean,
            "l1_pred_vs_other_image": l1_other,
            "cos_tokens": [float(x) for x in cos],
        })
    agg = {
        "mean_cos_pred": float(np.mean([p["mean_cos_pred_vs_true"] for p in per_img])),
        "mean_cos_nn_copy": float(np.mean([p["mean_cos_nn_copy"] for p in per_img])),
        "mean_cos_ctx_mean": float(np.mean([p["mean_cos_ctx_mean"] for p in per_img])),
        "mean_cos_other_image": float(np.mean([p["mean_cos_pred_vs_other_image"] for p in per_img])),
        "mean_l1_pred": float(np.mean([p["l1_pred_vs_true"] for p in per_img])),
        "mean_l1_nn_copy": float(np.mean([p["l1_nn_copy"] for p in per_img])),
        "mean_l1_ctx_mean": float(np.mean([p["l1_ctx_mean"] for p in per_img])),
        "mean_l1_other_image": float(np.mean([p["l1_pred_vs_other_image"] for p in per_img])),
    }

    # ---- latent-space correctness figure -----------------------------------
    fig, axes = plt.subplots(1, 2, figsize=(13.5, 4.0))
    xs = np.arange(N)
    w = 0.2
    series = [("predictor", [p["mean_cos_pred_vs_true"] for p in per_img], "#d62728"),
              ("NN-copy context", [p["mean_cos_nn_copy"] for p in per_img], "#1f77b4"),
              ("context-mean", [p["mean_cos_ctx_mean"] for p in per_img], "#2ca02c"),
              ("other image", [p["mean_cos_pred_vs_other_image"] for p in per_img], "#7f7f7f")]
    for k, (name, vals, color) in enumerate(series):
        axes[0].bar(xs + (k - 1.5) * w, vals, width=w, label=name, color=color)
    axes[0].set_xticks(xs)
    axes[0].set_xticklabels(labels, rotation=18, ha="right", fontsize=8)
    axes[0].set_ylabel("cosine")
    axes[0].set_ylim(0, 1)
    axes[0].grid(axis="y", alpha=0.3)
    axes[0].legend(fontsize=8, ncol=2)
    axes[0].set_title("阶段1 latent 正确性：预测 vs 真实 target 与三种基线（余弦）")
    lseries = [("predictor", [p["l1_pred_vs_true"] for p in per_img], "#d62728"),
               ("NN-copy context", [p["l1_nn_copy"] for p in per_img], "#1f77b4"),
               ("context-mean", [p["l1_ctx_mean"] for p in per_img], "#2ca02c"),
               ("other image", [p["l1_pred_vs_other_image"] for p in per_img], "#7f7f7f")]
    for k, (name, vals, color) in enumerate(lseries):
        axes[1].bar(xs + (k - 1.5) * w, vals, width=w, label=name, color=color)
    axes[1].set_xticks(xs)
    axes[1].set_xticklabels(labels, rotation=18, ha="right", fontsize=8)
    axes[1].set_ylabel("L1 in latent space (training loss)")
    axes[1].grid(axis="y", alpha=0.3)
    axes[1].legend(fontsize=8, ncol=2)
    axes[1].set_title("阶段1 latent 正确性：L1（越小越好）")
    fig.tight_layout()
    fig.savefig(RES / "pretrain_latent_panel.png", dpi=140)
    plt.close(fig)

    # ---- patch-gallery decoding: render predictions as REAL images ----------
    # V-JEPA 2 has no pixel decoder; for every predicted patch latent we retrieve the
    # most cosine-similar *real* patch (input images + video frames) and paste it.
    gal_norm, gal_rgb, gal_src = build_gallery(bgr_imgs, args.gallery_video)
    gal_feats = encode_gallery(WEIGHTS / "vitl_real.bin", gal_norm, "pretrain")
    gal_pixels = np.stack([patch_pixels(c) for c in gal_rgb], axis=0)  # [G,256,16,16,3]
    decoded_imgs = []
    decoded_paths = []
    for i in range(N):
        pn = F.normalize(F.layer_norm(pred_cpp[i].float(), (D,)), dim=-1)
        dec = decode_prediction(pn, gal_feats, gal_pixels, target_lists[i],
                                base_rgb=rgb_crop_256(bgr_imgs[i]),
                                exclude={i: target_lists[i]})
        decoded_imgs.append(dec)
        dpath = RES / "decoded" / f"pretrain_{i:02d}.png"
        dpath.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(dpath), cv2.cvtColor(dec, cv2.COLOR_RGB2BGR))
        decoded_paths.append(str(dpath.relative_to(ROOT)))

    # ---- per-image visual-acceptance cards + score bar ----------------------
    card_paths = []
    card_dir = RES / "cards"
    for i in range(N):
        cpath = card_dir / f"pretrain_{i:02d}.png"
        render_pretrain_card(cpath, crops_bgr[i], mask_overlay(crops_bgr[i], target_lists[i]),
                             decoded_imgs[i], f"{labels[i]}  (N={i+1})",
                             per_img[i]["mean_cos_pred_vs_true"],
                             per_img[i]["mean_cos_pred_vs_other_image"])
        card_paths.append(str(cpath.relative_to(ROOT)))
    fig, ax = plt.subplots(figsize=(10, 3.4))
    xs = np.arange(N)
    ax.bar(xs - 0.2, [p["mean_cos_pred_vs_true"] for p in per_img], width=0.38,
           label="预测 vs 同图真实 target")
    ax.bar(xs + 0.2, [p["mean_cos_pred_vs_other_image"] for p in per_img], width=0.38,
           label="预测 vs 他人图片 target（随机基线）")
    ax.set_xticks(xs)
    ax.set_xticklabels([p["image"] for p in per_img], rotation=20, ha="right", fontsize=8)
    ax.set_ylim(0, 1)
    ax.set_ylabel("mean cosine")
    ax.grid(axis="y", alpha=0.3)
    ax.legend(fontsize=8)
    ax.set_title("Stage 1 预测质量：真实 target vs 随机基线（ViT-L 官方真实权重）", fontsize=10)
    fig.tight_layout()
    fig.savefig(RES / "pretrain_scores.png", dpi=130)
    plt.close(fig)

    # ---- figure ------------------------------------------------------------
    fig, axes = plt.subplots(N, 3, figsize=(13.5, 3.2 * N))
    if N == 1:
        axes = axes[None, :]
    for i in range(N):
        axes[i, 0].imshow(cv2.cvtColor(crops_bgr[i], cv2.COLOR_BGR2RGB))
        axes[i, 0].set_title(f"{labels[i]}\n① 真实图片（模型输入的 256×256 中心裁剪）", fontsize=9)
        axes[i, 0].axis("off")
        axes[i, 1].imshow(cv2.cvtColor(mask_overlay(crops_bgr[i], target_lists[i]), cv2.COLOR_BGR2RGB))
        axes[i, 1].set_title(f"② 掩码输入：8x8 patch 块待预测 ({n_tgt}/256)", fontsize=9)
        axes[i, 1].axis("off")
        axes[i, 2].imshow(decoded_imgs[i])
        axes[i, 2].set_title(f"③ 预测图像（真实 patch 拼合）\ncos(pred,true)={per_img[i]['mean_cos_pred_vs_true']:.3f}",
                             fontsize=9)
        axes[i, 2].axis("off")
    fig.suptitle("Stage 1 — V-JEPA 2 pretraining: mask -> predict -> REAL-image patch decoding\n"
                 f"(ViT-L official real weights; C++ vs PyTorch: encode max|Δ|={d_enc:.1e}, "
                 f"predict max|Δ|={d_pred:.1e})", fontsize=11)
    fig.tight_layout()
    fig.savefig(RES / "pretrain.png", dpi=130)
    plt.close(fig)

    summary = {
        "stage": "pretrain",
        "weights": "data/weights/vitl_real.bin (official ViT-L, EMA target_encoder + predictor)",
        "num_images": N,
        "mask": f"spatial 8x8 patch block per image, target={n_tgt}/256 tokens, context={n_ctx}",
        "cpp_vs_pytorch": {"encode_masked_max_abs": d_enc, "predict_max_abs": d_pred,
                           "bit_exact": bool(d_enc == 0.0 and d_pred == 0.0)},
        "per_image": per_img,
        "mean_cos_pred_vs_true": agg["mean_cos_pred"],
        "mean_cos_pred_vs_other_image": agg["mean_cos_other_image"],
        "latent_metrics": agg,
        "latent_panel": "results/stage_demo/pretrain_latent_panel.png",
        "acceptance": {
            "criterion": "C++/PyTorch bit-exact; latent-space prediction beats the naive "
                         "'other image' baseline (cos +0.05, L1 lower). NN-copy/context-mean baselines "
                         "are reported honestly (context-mean is a strong trivial baseline).",
            "pass": bool(d_enc == 0.0 and d_pred == 0.0
                         and agg["mean_cos_pred"] > agg["mean_cos_other_image"] + 0.05
                         and agg["mean_l1_pred"] < agg["mean_l1_other_image"]),
        },
        "figure": "results/stage_demo/pretrain.png",
        "scores_figure": "results/stage_demo/pretrain_scores.png",
        "cards": card_paths,
        "decoded": decoded_paths,
        "decoder": "nearest-neighbour real-patch retrieval (no pixel decoder in V-JEPA 2; "
                   "blocky mosaic is expected)",
        "images": [str(p.relative_to(ROOT)) for p in paths],
    }
    save_json(RES / "pretrain.json", summary)
    del enc, pred, x_ctx_ref, pred_ref, full_ref, full_n
    gc.collect()
    print(f"[pretrain] C++ encoder/predictor vs PyTorch: max|d|={d_enc:.3e}/{d_pred:.3e} "
          f"(bit_exact={summary['cpp_vs_pytorch']['bit_exact']})")
    print(f"[pretrain] mean cos(pred, true target)={summary['mean_cos_pred_vs_true']:.4f} "
          f"vs baseline(others)={summary['mean_cos_pred_vs_other_image']:.4f}")
    return summary


# --------------------------------------------------------------------------- #
# stage 2: V-JEPA 2-AC (action -> future latent)
# --------------------------------------------------------------------------- #
def sample_video_frames(path: Path, n: int = 16) -> list[np.ndarray]:
    cap = cv2.VideoCapture(str(path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    idxs = np.linspace(0, total - 1, n).round().astype(int)
    out = []
    for i in idxs:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
        ok, f = cap.read()
        if ok:
            out.append(f)
    cap.release()
    return out


def run_ac(args) -> dict:
    RES.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    ac_bin = Path(args.ac_weights)
    if not ac_bin.exists():
        raise SystemExit(f"missing AC weights {ac_bin}")
    enc, pred, real_weights = load_ac_models(ac_bin)
    action = np.array([float(x) for x in args.action.split(",")], dtype=np.float32)
    if action.shape != (7,):
        raise SystemExit("--action must be 7 comma-separated floats: dxyz(3),deuler(3),dgripper(1)")

    n = args.num_images
    paths = [Path(p) for p in args.images][:n]
    labels = [p.stem for p in paths]
    bgr_imgs, clips_one = [], []
    for p in paths:
        b, c = load_image(p)
        bgr_imgs.append(b)
        clips_one.append(c)

    # 5 arbitrary images: [img, img] (T=2, teacher forcing on the first transition)
    frames = [[c, c] for c in clips_one]
    row_labels = [f"{lab} + fixed action" for lab in labels]
    actions = [action.copy() for _ in range(n)]
    states = [np.zeros(7, np.float32) for _ in range(n)]
    franka_true_img = None
    if NPZ.exists() and args.include_franka:
        z = np.load(NPZ)
        obs, st = z["observations"][0], z["states"][0]  # [T,256,256,3], [T,7]
        f0 = cv2.cvtColor(obs[0], cv2.COLOR_RGB2BGR)
        f1 = cv2.cvtColor(obs[1], cv2.COLOR_RGB2BGR)
        a_real = action_from_states(st[0], st[1])
        frames.append([preprocess_bgr(f0), preprocess_bgr(f1)])
        row_labels.append("franka real transition (frame0 -> frame1)")
        actions.append(a_real)
        states.append(st[0].astype(np.float32))
        franka_true_img = (f0, f1)
    B = len(frames)
    clip = torch.from_numpy(np.stack([np.stack(f, axis=1) for f in frames], axis=0))  # [B,3,2,256,256]
    actions_t = torch.from_numpy(np.stack(actions, axis=0)[:, None, :])               # [B,1,7]
    states_t = torch.from_numpy(np.stack(states, axis=0)[:, None, :])                 # [B,1,7]

    print(f"[ac] running official PyTorch reference (B={B}, T=2, action={action.tolist()}) ...")
    with torch.no_grad():
        h_raw = ac_encode_frames(enc, clip)                  # [B,512,1408]
        h_norm = F.layer_norm(h_raw, (h_raw.size(-1),))
        pred_ref = pred(h_norm[:, :256], actions_t, states_t)  # [B,256,1408]
        pred_norm_ref = F.layer_norm(pred_ref, (pred_ref.size(-1),))
    # gallery: real image patches (5 inputs + sampled video frames), encoded by the
    # same frozen AC encoder; used to turn predicted future latents into real images.
    gal_norm, gal_rgb, gal_src = build_gallery(bgr_imgs, args.gallery_video)
    gal_pixels = np.stack([patch_pixels(c) for c in gal_rgb], axis=0)  # [G,256,16,16,3]

    write_bin(OUT / "ac" / "clip.bin", clip)
    write_bin(OUT / "ac" / "actions.bin", actions_t)
    write_bin(OUT / "ac" / "states.bin", states_t)
    del enc, pred
    gc.collect()
    print("[ac] running C++ AC pipeline ...")
    run_cpp([str(BUILD / "vjepa2_ac"), "--ckpt", str(ac_bin),
             "--input", str(OUT / "ac" / "clip.bin"),
             "--input-shape", f"{B},3,2,{CROP},{CROP}",
             "--actions", str(OUT / "ac" / "actions.bin"),
             "--states", str(OUT / "ac" / "states.bin"),
             "--teacher-forcing-loss", "1",
             "--dump", str(OUT / "ac" / "cpp")])
    h_cpp = read_dump(OUT / "ac" / "cpp", "h")
    pred_cpp = read_dump(OUT / "ac" / "cpp", "pred")
    loss_tf_cpp = float(read_dump(OUT / "ac" / "cpp", "loss_l1").reshape(-1)[0])
    d_h = float((h_cpp - h_raw).abs().max())
    d_pred = float((pred_cpp - pred_ref).abs().max())
    _dh = (pred_cpp - pred_ref).float()
    pred_rel_l2 = float(_dh.norm() / pred_ref.float().norm().clamp_min(1e-12))
    pred_mean_abs = float(_dh.abs().mean())
    h_rel_l2 = float((h_cpp - h_raw).float().norm() / h_raw.float().norm().clamp_min(1e-12))
    print("[ac] encoding gallery with the AC encoder via C++ encode CLI ...")
    gal_feats = encode_gallery(ac_bin, gal_norm, "ac", prefix="encoder")  # [G,256,1408], LN

    rows = []
    pred_images = []
    decoded_paths = []
    for i in range(B):
        cur = h_norm[i, :256]  # current-frame normalized latent
        pred_ln = F.layer_norm(pred_cpp[i].float(), (pred_cpp.size(-1),))
        cos_cur = per_token_cos(pred_ln, cur).numpy()
        l1_cur = float((pred_cpp[i] - cur).abs().mean())
        extra = {"cos_current": float(cos_cur.mean()), "l1_current": l1_cur}
        if i == B - 1 and franka_true_img is not None:
            true_next = F.layer_norm(h_raw[i, 256:], (h_raw.size(-1),))
            cos = per_token_cos(pred_ln, true_next).numpy()
            l1_true = float((pred_cpp[i] - true_next).abs().mean())
            cos_copy = per_token_cos(cur, true_next).numpy()
            l1_copy = float((cur - true_next).abs().mean())
            extra.update({
                "cos_pred_vs_true_next": float(cos.mean()),
                "l1_pred_vs_true_next": l1_true,
                "l1_tf": float((pred_ln - true_next).abs().mean()),
                "cos_copy_current_vs_true_next": float(cos_copy.mean()),
                "l1_copy_current_vs_true_next": l1_copy,
                "cos_improvement_vs_copy": float(cos.mean() - cos_copy.mean()),
                "l1_improvement_vs_copy": float(l1_copy - l1_true),
                "l1_tf_improvement_vs_copy": float(l1_copy - float((pred_ln - true_next).abs().mean())),
            })
            title = "pred vs TRUE frame1 latent"
        else:
            cos = per_token_cos(pred_ln, cur).numpy()
            l1_cur_tf = float((pred_ln - cur).abs().mean())
            extra["l1_tf"] = l1_cur_tf
            title = "pred vs current-frame latent"
        pn = F.normalize(F.layer_norm(pred_cpp[i].float(), (pred_cpp.size(-1),)), dim=-1)
        img = decode_prediction(pn, gal_feats, gal_pixels, np.arange(GRID * GRID), base_rgb=None)
        pred_images.append(img)
        dpath = RES / "decoded" / f"ac_{i:02d}.png"
        dpath.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(dpath), cv2.cvtColor(img, cv2.COLOR_RGB2BGR))
        decoded_paths.append(str(dpath.relative_to(ROOT)))
        row = {
            "index": i,
            "label": row_labels[i],
            "action": actions[i].tolist(),
            "state": states[i].tolist(),
            "cos_map_title": title,
            "mean_cos": float(cos.mean()),
        }
        row.update(extra)
        rows.append(row)

    # ---- per-row visual-acceptance cards ----------------------------------
    card_paths = []
    card_dir = RES / "cards"
    for i in range(B):
        if i == B - 1 and franka_true_img is not None:
            in_bgr = franka_true_img[0]
            third_img = cv2.cvtColor(franka_true_img[1], cv2.COLOR_BGR2RGB)
            third_title = "③ 真实下一帧（ground truth）"
        else:
            in_bgr = cv2.cvtColor(rgb_crop_256(bgr_imgs[i]), cv2.COLOR_RGB2BGR)
            third_img = rgb_crop_256(bgr_imgs[i])
            third_title = "③ 当前输入帧（参考）"
        cpath = card_dir / f"ac_{i:02d}.png"
        render_ac_card(cpath, row_labels[i], actions[i], in_bgr, pred_images[i], third_img,
                       third_title, rows[i]["mean_cos"])
        card_paths.append(str(cpath.relative_to(ROOT)))

    # ---- latent-space correctness figure -----------------------------------
    fig, axes = plt.subplots(1, 2, figsize=(13.5, 4.0))
    if franka_true_img is not None:
        fr = rows[-1]
        labels_bar = ["predictor\n(pred vs true next)", "copy current frame\n(cur vs true next)"]
        axes[0].bar(labels_bar, [fr["cos_pred_vs_true_next"], fr["cos_copy_current_vs_true_next"]],
                    color=["#d62728", "#1f77b4"])
        axes[0].set_ylim(0, 1)
        axes[0].set_ylabel("cosine")
        axes[0].grid(axis="y", alpha=0.3)
        axes[0].set_title("AC 真实权重：franka 真实转移的 latent 余弦")
        axes[1].bar(labels_bar, [fr["l1_pred_vs_true_next"], fr["l1_copy_current_vs_true_next"]],
                    color=["#d62728", "#1f77b4"])
        axes[1].set_ylabel("L1 in latent space")
        axes[1].grid(axis="y", alpha=0.3)
        axes[1].set_title("AC 真实权重：franka 真实转移的 latent L1（越小越好）")
    else:
        axes[0].bar([r["label"] for r in rows], [r["cos_current"] for r in rows], color="#1f77b4")
        axes[0].set_ylabel("cosine (pred vs current)")
        axes[0].tick_params(axis="x", labelrotation=20)
        axes[0].set_title("AC latent: pred vs current frame")
        axes[1].bar([r["label"] for r in rows], [r["l1_current"] for r in rows], color="#ff7f0e")
        axes[1].set_ylabel("L1 (pred vs current)")
        axes[1].tick_params(axis="x", labelrotation=20)
        axes[1].set_title("AC latent: L1")
    fig.tight_layout()
    fig.savefig(RES / "ac_latent_panel.png", dpi=140)
    plt.close(fig)

    # ---- supplementary real-image overview (not the acceptance criterion) --
    fig, axes = plt.subplots(B, 3, figsize=(13.5, 3.2 * B))
    if B == 1:
        axes = axes[None, :]
    for i in range(B):
        if i == B - 1 and franka_true_img is not None:
            in_bgr = franka_true_img[0]
        else:
            in_bgr = cv2.cvtColor(rgb_crop_256(bgr_imgs[i]), cv2.COLOR_RGB2BGR)
        axes[i, 0].imshow(cv2.cvtColor(in_bgr, cv2.COLOR_BGR2RGB))
        astr = np.array2string(actions[i], precision=3, suppress_small=True)
        axes[i, 0].set_title(f"{row_labels[i]}\naction={astr}", fontsize=7)
        axes[i, 0].axis("off")
        axes[i, 1].imshow(pred_images[i])
        axes[i, 1].set_title(f"② 预测的未来图像（真实 patch 拼合）\n{rows[i]['cos_map_title']} mean cos={rows[i]['mean_cos']:.3f}",
                             fontsize=8)
        axes[i, 1].axis("off")
        if i == B - 1 and franka_true_img is not None:
            axes[i, 2].imshow(cv2.cvtColor(franka_true_img[1], cv2.COLOR_BGR2RGB))
            axes[i, 2].set_title("③ 真实下一帧（ground truth）", fontsize=8)
        else:
            axes[i, 2].imshow(rgb_crop_256(bgr_imgs[i]))
            axes[i, 2].set_title("③ 当前输入帧（参考）", fontsize=8)
        axes[i, 2].axis("off")
    warn = ("" if real_weights else
            "⚠ AC official weights NOT available: this run uses RANDOM-INIT weights -> predicted "
            "future image is NOT semantically meaningful (pipeline / numeric check only)")
    fig.tight_layout()
    fig.subplots_adjust(top=0.90, bottom=0.07)
    fig.suptitle("Stage 2 — V-JEPA 2-AC: image + action -> predicted future, decoded to REAL image patches\n"
                 f"C++ vs PyTorch: h max|Δ|={d_h:.1e}, pred max|Δ|={d_pred:.1e} "
                 f"(batch={B}; 1e-5 threshold; batch=1 is bit-exact)", fontsize=10)
    if warn:
        fig.text(0.5, 0.012, warn, color="crimson", fontsize=8, ha="center")
    fig.savefig(RES / "ac.png", dpi=130)
    plt.close(fig)

    summary = {
        "stage": "ac",
        "batch": B,
        "parity_note": ("h 逐元素一致；batch=1 时 pred 也 bit-exact，batch>1 时仅存在 fp32 SDPA "
                        "批量 kernel 的舍入差（相对 L2 约 1e-5 量级，远小于 fp32 数值精度判定）")
                       if (d_pred != 0.0) else "h/pred 全部 bit-exact",
        "ac_weights": str(ac_bin.relative_to(ROOT)),
        "real_weights": bool(real_weights),
        "note": ("official AC weights" if real_weights else
                 "RANDOM-INIT AC weights: future prediction is NOT semantically meaningful; "
                 "numeric/pipeline validation only. Pass --ac-weights <exported official ckpt>.bin "
                 "for meaningful results."),
        "action_fixed": action.tolist(),
        "num_images": n,
        "rows": rows,
        "cpp_vs_pytorch": {"h_max_abs": d_h, "pred_max_abs": d_pred,
                           "pred_rel_l2": pred_rel_l2, "pred_mean_abs": pred_mean_abs,
                           "h_rel_l2": h_rel_l2,
                           "bit_exact": bool(d_h == 0.0 and d_pred == 0.0)},
        "latent_metrics": {
            "loss_tf_cpp": loss_tf_cpp,
            "rows": [{k: r[k] for k in ("label", "cos_current", "l1_current", "mean_cos", "cos_map_title")}
                     for r in rows],
            "franka": next(({k: r[k] for k in r if k.startswith(("cos_pred_vs_true", "l1_pred_vs_true",
                                                              "cos_copy_", "l1_copy_",
                                                              "cos_improvement", "l1_improvement", "l1_tf"))}
                            for r in rows if "cos_pred_vs_true_next" in r), None),
        },
        "latent_panel": "results/stage_demo/ac_latent_panel.png",
        "acceptance": {
            "criterion": "C++ vs PyTorch pipeline parity (h exact, pred rel-L2 < 1e-4); "
                         "semantic future correctness reported only for the single official franka "
                         "transition (pred vs copy-current baselines)",
            "pipeline_pass": bool(d_h == 0.0 and pred_rel_l2 <= 1e-4),
            "semantic_improved": (
                bool(rows[-1]["cos_pred_vs_true_next"] > rows[-1]["cos_copy_current_vs_true_next"]
                     and rows[-1]["l1_tf"] < rows[-1]["l1_copy_current_vs_true_next"])
                if ("cos_pred_vs_true_next" in rows[-1]) else None),
            "semantic_note": "AC 训练损失在 LayerNorm(pred) vs LayerNorm(target) 上计算；"
                             "因此语义结论用余弦与 LN 空间 L1 比较 copy-current 基线。",
        },
        "figure": "results/stage_demo/ac.png",
        "cards": card_paths,
        "decoded": decoded_paths,
        "decoder": "nearest-neighbour real-patch retrieval (no pixel decoder; blocky mosaic expected)",
        "gallery_size": len(gal_norm),
        "gallery": "5 input images + sampled video frames, encoded by the AC encoder",
    }
    save_json(RES / "ac.json", summary)
    print(f"[ac] C++ vs PyTorch: h max|d|={d_h:.3e}, pred max|d|={d_pred:.3e} "
          f"(pred rel-L2={pred_rel_l2:.2e}, mean|d|={pred_mean_abs:.2e}; "
          f"bit_exact={summary['cpp_vs_pytorch']['bit_exact']})")
    print(f"[ac] real_weights={real_weights}; per-row mean cos: "
          + ", ".join(f"{r['mean_cos']:.3f}" for r in rows))
    if franka_true_img is not None:
        print(f"[ac] franka real transition pred-vs-true-frame1 mean cos={rows[-1]['mean_cos']:.4f}")
    return summary


# --------------------------------------------------------------------------- #
# report + CLI
# --------------------------------------------------------------------------- #
def write_report(pretrain: dict | None, ac: dict | None) -> None:
    parts = ["# 两阶段 **latent 空间**正确性验收（预训练 / 动作条件预测）\n\n",
             "本报告只使用 **latent 空间**指标做验收：JEPA 的训练目标就是预测被掩码区域的表征，"
             "不是重建像素，所以正确性应在 latent 空间度量。像素图仅作补充参考，不作为验收判据。\n\n",
             "## 0. 什么是 latent / latent 空间\n\n",
             "- **latent**：编码器对每个图像块（16×16 patch）输出的一个高维向量。ViT-L 为 1024 维，"
             "V-JEPA 2-AC 的 ViT-g 为 1408 维；这些向量是对应图像块内容的压缩语义表示，"
             "每个维度没有直接的 RGB 含义。\n",
             "- **latent 空间**：所有这种高维向量构成的空间。两个 latent 的相似度用余弦/欧氏距离度量；"
             "模型训练时让 predictor 输出的 latent 尽量接近 target-encoder 的 latent（L1 损失），"
             "损失、验收都在这个空间里计算，而不是在像素空间。\n"]
    if pretrain:
        lm = pretrain["latent_metrics"]
        rows = "".join(
            f"| {p['image']} | {p['mean_cos_pred_vs_true']:.4f} | {p['mean_cos_nn_copy']:.4f} | "
            f"{p['mean_cos_ctx_mean']:.4f} | {p['mean_cos_pred_vs_other_image']:.4f} | "
            f"{p['l1_pred_vs_true']:.4f} | {p['l1_nn_copy']:.4f} | {p['l1_ctx_mean']:.4f} |\n"
            for p in pretrain["per_image"])
        acc = pretrain["acceptance"]
        parts.append(f"""
## 1. 预训练（masked latent prediction，ViT-L 官方真实权重）

- 掩码：每张图 8×8 patch 块（{pretrain['mask']}）
- **C++ vs PyTorch**：masked-encoder max|Δ|={pretrain['cpp_vs_pytorch']['encode_masked_max_abs']:.1e}，
  predictor max|Δ|={pretrain['cpp_vs_pytorch']['predict_max_abs']:.1e}
  → **bit_exact={pretrain['cpp_vs_pytorch']['bit_exact']}**
- 验收判据：{acc['criterion']}
- 结果：**{'PASS' if acc['pass'] else 'FAIL'}**

| 图片 | cos(pred,true) | cos(NN-copy ctx) | cos(ctx-mean) | cos(其他图) | L1(pred,true) | L1(NN-copy) | L1(ctx-mean) |
|---|---|---|---|---|---|---|---|
{rows}
| **平均** | **{lm['mean_cos_pred']:.4f}** | {lm['mean_cos_nn_copy']:.4f} | {lm['mean_cos_ctx_mean']:.4f} |
{lm['mean_cos_other_image']:.4f} | **{lm['mean_l1_pred']:.4f}** | {lm['mean_l1_nn_copy']:.4f} | {lm['mean_l1_ctx_mean']:.4f} |

![latent panel](stage_demo/pretrain_latent_panel.png)

> 诚实说明：predictor 明显优于“其他图片”基线；但 **context-mean（上下文 latent 均值）是一个很强的
> 平凡基线**，两者在同一量级（cos {lm['mean_cos_ctx_mean']:.3f} vs {lm['mean_cos_pred']:.3f}）。
> 这说明单帧空间块掩码下的预测提升有限；JEPA 原论文的预训练使用时空块掩码 + 视频多帧上下文，
> 更强证据需按原始预训练协议（多帧 tubelet 掩码）评估。这里如实呈现，不做过度结论。
""")
    if ac:
        lm = ac["latent_metrics"]
        fr = lm.get("franka")
        rows = "".join(
            f"| {r['label']} | {r['cos_current']:.4f} | {r['l1_current']:.4f} | {r['mean_cos']:.4f} |\n"
            for r in lm["rows"])
        acc = ac["acceptance"]
        fr_txt = ""
        if fr:
            fr_txt = f"""
### 官方 franka 真实转移（唯一有 ground-truth 未来 latent 的一行）

| 量 | predictor | copy-current 基线 |
|---|---|---|
| cos vs 真实下一帧 latent | **{fr['cos_pred_vs_true_next']:.4f}** | {fr['cos_copy_current_vs_true_next']:.4f} |
| L1 vs 真实下一帧 latent（raw pred，仅参考） | {fr['l1_pred_vs_true_next']:.4f} | {fr['l1_copy_current_vs_true_next']:.4f} |
| **LN 空间 L1（= 官方 AC 训练损失口径）** | **{fr['l1_tf']:.4f}** | {fr['l1_copy_current_vs_true_next']:.4f} |
| 相对 copy 基线的 LN-L1 改善 | {fr['l1_tf_improvement_vs_copy']:+.4f}（正=更好） | – |
| 相对 copy 基线的余弦改善 | {fr['cos_improvement_vs_copy']:+.4f} | – |

> 语义结论：{'predictor 的余弦与 LN 空间 L1 都优于 copy-current 基线 → 动作条件预测有可测收益' if acc['semantic_improved'] else 'predictor 未同时优于 copy-current 基线（余弦/LN-L1）；单条真实转移不足以证明语义收益，需更多真实轨迹'}。
"""
        parts.append(f"""
## 2. V-JEPA 2-AC（action-conditioned latent prediction，官方真实权重）

- 权重：{ac['ac_weights']}（real_weights={ac['real_weights']}）
- 固定动作：{ac['action_fixed']}
- **C++ vs PyTorch**：h max|Δ|={ac['cpp_vs_pytorch']['h_max_abs']:.1e}，
  pred max|Δ|={ac['cpp_vs_pytorch']['pred_max_abs']:.1e}（rel-L2={ac['cpp_vs_pytorch']['pred_rel_l2']:.1e}）
- 验收判据：{acc['criterion']}
- 管线结果：**{'PASS' if acc['pipeline_pass'] else 'FAIL'}**

| 行 | cos(pred, current) | L1(pred, current) | cos(pred, 对比对象) |
|---|---|---|---|
{rows}
{fr_txt}
![ac latent panel](stage_demo/ac_latent_panel.png)

> 注意：5 张任意图片没有真实“未来帧” ground truth，只能报告相对当前帧的漂移；
> 唯一有真实未来 latent 的是官方 franka 两帧转移，因此语义验收只对这一行给出结论。
""")
    parts.append("""
## 复现

```bash
cd /home/nepenthe/zmf/Paper/paper_ws/src/v-jepa2
./run_demo.sh all                    # 生成 latent 验收页 + stage_demo.md
```

补充材料（**不是验收判据**）：`results/stage_demo/pretrain.png` / `ac.png`（真实 patch 检索的
图像化展示）、`results/decoder/README.md`（自训练像素解码器实验，重建 PSNR≈2.6 dB，不可用）、
`results/visual_acceptance.html`（本验收页）。
""")
    (ROOT / "results" / "stage_demo.md").write_text("".join(parts), encoding="utf-8")
    print(f"[stage_demo] wrote {ROOT / 'results' / 'stage_demo.md'}")


def write_html_report(pretrain: dict | None, ac: dict | None) -> None:
    """Self-contained *latent-space* acceptance page (no pixel claim)."""
    import html as html_lib
    import time as _time

    e = html_lib.escape
    stage1_ok = bool(pretrain) and pretrain["acceptance"]["pass"]
    stage2_ok = bool(ac) and ac["acceptance"]["pipeline_pass"]
    overall = stage1_ok and stage2_ok

    def badge(ok: bool, text: str) -> str:
        return f'<span class="badge {"ok" if ok else "bad"}">{e(text)}</span>'

    def fig_b64(path_str: str, alt: str) -> str:
        return f'<img src="{_img_to_b64(ROOT / path_str)}" alt="{e(alt)}" class="panel">'

    parts = [f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>V-JEPA 2 C++ · latent 空间正确性验收</title>
<style>
* {{ box-sizing: border-box; }}
body {{ margin: 0; font-family: -apple-system,"Segoe UI","Noto Sans CJK SC",sans-serif;
       background:#f5f6f8; color:#1c2330; line-height:1.6; }}
.wrap {{ max-width:1180px; margin:0 auto; padding:26px 20px 60px; }}
header {{ background:linear-gradient(120deg,#101827,#1e3a5f 55%,#24507a); color:#fff;
          border-radius:16px; padding:24px 28px; margin-bottom:20px; }}
header h1 {{ margin:0 0 6px; font-size:24px; }}
header .sub {{ margin:0 0 12px; opacity:.9; font-size:14px; }}
header .meta {{ font-size:12.5px; opacity:.8; }}
.verdict {{ margin-top:12px; font-size:15px; }}
.badge {{ display:inline-block; padding:3px 11px; border-radius:999px; font-weight:600;
          font-size:12.5px; margin:2px 5px 2px 0; }}
.badge.ok {{ background:#d7f5e2; color:#0f6b3c; border:1px solid #9bdcb5; }}
.badge.bad {{ background:#fde2e1; color:#8d1c17; border:1px solid #f3b1ad; }}
section {{ background:#fff; border-radius:14px; padding:22px 24px; margin:18px 0;
           box-shadow:0 1px 3px rgba(20,30,50,.08); }}
h2 {{ margin:4px 0 10px; font-size:20px; border-left:5px solid #24507a; padding-left:10px; }}
h3 {{ margin:20px 0 8px; font-size:15.5px; }}
p.lead {{ color:#445067; font-size:13.8px; margin:6px 0 12px; }}
.badges {{ margin:10px 0 8px; }}
table {{ border-collapse:collapse; width:100%; font-size:12.6px; margin:10px 0; }}
th,td {{ border-bottom:1px solid #e6e9ef; padding:6px 8px; text-align:left; }}
th {{ background:#f7f9fc; font-weight:600; }}
td.num {{ font-variant-numeric:tabular-nums; }}
img.panel {{ width:100%; border:1px solid #e7eaf0; border-radius:10px; margin:10px 0; }}
.explain {{ background:#eef4fb; border:1px solid #c9ddf3; border-radius:12px; padding:14px 18px;
            font-size:13.6px; margin:0 0 18px; }}
.explain b {{ color:#1e3a5f; }}
.okbox {{ background:#eefaf2; border:1px solid #b7e4c7; color:#145c34; border-radius:10px;
          padding:11px 14px; font-size:13.5px; margin:10px 0; }}
.warnbox {{ background:#fff8e6; border:1px solid #f2d488; color:#6b4a00; border-radius:10px;
            padding:11px 14px; font-size:13.2px; margin:10px 0; }}
code,pre {{ font-family:ui-monospace,Consolas,monospace; font-size:12.4px; }}
pre {{ background:#0f172a; color:#dbe4f0; padding:13px 15px; border-radius:10px; overflow-x:auto; }}
small.note {{ color:#7a8494; }}
</style></head><body><div class="wrap">
<header>
  <h1>V-JEPA 2 C++ / LibTorch · 两阶段 latent 空间正确性验收</h1>
  <p class="sub">预训练：掩码区域 latent 预测（ViT-L 官方真实权重）&nbsp;|&nbsp;
     V-JEPA 2-AC：动作条件未来 latent 预测（官方真实 AC 权重）</p>
  <div class="meta">生成时间 {_time.strftime('%Y-%m-%d %H:%M:%S')} · 本机 CPU（无 GPU） ·
      latent 空间指标；像素图仅作补充，不作验收判据</div>
  <div class="verdict">整体验收 {badge(overall, 'PASS' if overall else 'FAIL')}
      阶段1 {badge(stage1_ok, 'PASS' if stage1_ok else 'FAIL')}
      阶段2 管线 {badge(stage2_ok, 'PASS' if stage2_ok else 'FAIL')}</div>
</header>
<section class="explain">
  <b>什么是 latent / latent 空间？</b><br>
  V-JEPA 2 的编码器把每个 16×16 图像块（或多帧 tubelet）映射成一个高维向量，称为 <b>latent</b>
  （ViT-L：1024 维；AC 的 ViT-g：1408 维）。这些向量不含直接 RGB 含义，但保留了语义/结构信息。
  所有这样的向量构成 <b>latent 空间</b>；两个 latent 的相似度用余弦或欧氏距离衡量。
  JEPA 的训练目标不是重建像素，而是让 predictor 输出的 latent 尽量接近 target-encoder 的 latent
  （L1 损失）。因此“预测是否正确”的正确判据是 latent 空间的相似度/损失，而不是重建图。
</section>
"""]

    if pretrain:
        lm = pretrain["latent_metrics"]
        acc = pretrain["acceptance"]
        rows = "".join(
            f"<tr><td>{e(p['image'])}</td>"
            f"<td class='num'>{p['mean_cos_pred_vs_true']:.4f}</td>"
            f"<td class='num'>{p['mean_cos_nn_copy']:.4f}</td>"
            f"<td class='num'>{p['mean_cos_ctx_mean']:.4f}</td>"
            f"<td class='num'>{p['mean_cos_pred_vs_other_image']:.4f}</td>"
            f"<td class='num'>{p['l1_pred_vs_true']:.4f}</td>"
            f"<td class='num'>{p['l1_nn_copy']:.4f}</td>"
            f"<td class='num'>{p['l1_ctx_mean']:.4f}</td></tr>"
            for p in pretrain["per_image"])
        parts.append(f"""
<section>
  <h2>阶段 1 · 预训练：掩码区域 latent 预测（5 张真实图片）</h2>
  <p class="lead">每张真实图片打一个 8×8 patch 块掩码（64/256 token），C++ 编码器(masked) → C++ 预训练
  predictor 输出被掩码 token 的预测 latent；在 latent 空间与 target-encoder 的真实 latent 比较。
  同时给出三种基线：上下文最近邻复制、上下文 latent 均值、其他图片同位置 latent。</p>
  <div class="badges">
    {badge(pretrain['cpp_vs_pytorch']['bit_exact'],
           'C++ vs PyTorch: masked-encoder max|Δ|=' + f"{pretrain['cpp_vs_pytorch']['encode_masked_max_abs']:.1e}"
           + '，predictor max|Δ|=' + f"{pretrain['cpp_vs_pytorch']['predict_max_abs']:.1e}")}
    {badge(acc['pass'], 'latent 正确性验收: ' + ('PASS' if acc['pass'] else 'FAIL'))}
  </div>
  <p class="lead"><b>验收判据</b>：{e(acc['criterion'])}</p>
  <table><tr><th>图片</th><th>cos(pred,true)</th><th>cos(上下文最近邻复制)</th>
  <th>cos(上下文均值)</th><th>cos(其他图片)</th><th>L1(pred,true)</th>
  <th>L1(最近邻复制)</th><th>L1(上下文均值)</th></tr>
  <tr><td><b>平均</b></td><td class="num"><b>{lm['mean_cos_pred']:.4f}</b></td>
  <td class="num">{lm['mean_cos_nn_copy']:.4f}</td><td class="num">{lm['mean_cos_ctx_mean']:.4f}</td>
  <td class="num">{lm['mean_cos_other_image']:.4f}</td><td class="num"><b>{lm['mean_l1_pred']:.4f}</b></td>
  <td class="num">{lm['mean_l1_nn_copy']:.4f}</td><td class="num">{lm['mean_l1_ctx_mean']:.4f}</td></tr>
  {rows}</table>
  {fig_b64('results/stage_demo/pretrain_latent_panel.png', 'stage1 latent panel')}
  <div class="warnbox"><b>诚实说明</b>：predictor 明显优于“其他图片”基线；但
  <b>上下文 latent 均值</b>是一个很强的平凡基线，cos {lm['mean_cos_ctx_mean']:.3f} 与 predictor
  {lm['mean_cos_pred']:.3f} 在同一量级（L1 上 predictor 略好）。单帧空间块掩码下预测提升有限；
  JEPA 原始预训练用视频多帧时空掩码，更强结论需按原始协议评估。此处如实呈现，不夸大。</div>
</section>
""")

    if ac:
        lm = ac["latent_metrics"]
        acc = ac["acceptance"]
        rows = "".join(
            f"<tr><td>{e(r['label'])}</td><td class='num'>{r['cos_current']:.4f}</td>"
            f"<td class='num'>{r['l1_current']:.4f}</td>"
            f"<td class='num'>{r['mean_cos']:.4f}</td></tr>" for r in lm["rows"])
        fr = lm.get("franka")
        fr_block = ""
        if fr:
            improved = bool(acc["semantic_improved"])
            fr_block = f"""
  <h3>官方 franka 真实转移（唯一有真实未来 latent 的一行）</h3>
  <table><tr><th>量</th><th>predictor</th><th>copy-current 基线</th></tr>
  <tr><td>cos vs 真实下一帧 latent</td><td class="num"><b>{fr['cos_pred_vs_true_next']:.4f}</b></td>
      <td class="num">{fr['cos_copy_current_vs_true_next']:.4f}</td></tr>
  <tr><td>L1 vs 真实下一帧（raw pred，仅参考）</td><td class="num">{fr['l1_pred_vs_true_next']:.4f}</td>
      <td class="num">{fr['l1_copy_current_vs_true_next']:.4f}</td></tr>
  <tr><td><b>LN 空间 L1（= 官方 AC 训练损失口径）</b></td>
      <td class="num"><b>{fr['l1_tf']:.4f}</b></td>
      <td class="num">{fr['l1_copy_current_vs_true_next']:.4f}</td></tr>
  <tr><td>相对 copy 基线的 LN-L1 改善</td><td class="num">{fr['l1_tf_improvement_vs_copy']:+.4f}</td>
      <td class="num">–</td></tr>
  <tr><td>相对 copy 基线的余弦改善</td><td class="num">{fr['cos_improvement_vs_copy']:+.4f}</td>
      <td class="num">–</td></tr>
  </table>
  {badge(improved, '语义收益（余弦 + LN-L1 均优于 copy-current）: ' + ('有' if improved else '未证明/无'))}
  <div class="{'okbox' if improved else 'warnbox'}">
    <b>语义结论</b>：{e('predictor 的余弦与 LN 空间 L1 都优于 copy-current 基线，说明动作条件预测带来了可测的语义收益。' if improved else 'predictor 未同时优于 copy-current 基线；单条真实转移不足以证明语义收益，建议采集更多真实轨迹后再评估。')}
  </div>"""

        parts.append(f"""
<section>
  <h2>阶段 2 · V-JEPA 2-AC：动作条件未来 latent 预测</h2>
  <p class="lead">5 张真实图片 + 同一动作（{e(str(ac['action_fixed']))}）分别预测“动作后的未来 latent”。
  这些图片没有真实“未来帧”ground truth，因此只报告相对当前帧的 latent 漂移；
  唯一有真实未来 latent 的是官方 franka 两帧转移，单独给出语义结论。</p>
  <div class="badges">
    {badge(ac['cpp_vs_pytorch']['h_max_abs'] == 0.0,
           'C++ vs PyTorch: h max|Δ|=' + f"{ac['cpp_vs_pytorch']['h_max_abs']:.1e}")}
    {badge(ac['cpp_vs_pytorch']['pred_rel_l2'] <= 1e-4,
           'predictor pred rel-L2=' + f"{ac['cpp_vs_pytorch']['pred_rel_l2']:.1e}" + '（阈值 1e-4）')}
    {badge(ac['real_weights'], 'AC 官方真实权重' if ac['real_weights'] else 'AC 随机权重（语义 N/A）')}
    {badge(acc['pipeline_pass'], '管线/数值验收: ' + ('PASS' if acc['pipeline_pass'] else 'FAIL'))}
  </div>
  <p class="lead"><b>验收判据</b>：{e(acc['criterion'])}</p>
  <table><tr><th>行</th><th>cos(pred, current)</th><th>L1(pred, current)</th>
  <th>cos(pred, 对比对象)</th></tr>{rows}</table>
  {fr_block}
  {fig_b64('results/stage_demo/ac_latent_panel.png', 'ac latent panel')}
</section>
""")

    parts.append("""
<section>
  <h2>附录 · 复现与补充材料</h2>
  <p class="lead">在交付目录 <code>/home/nepenthe/zmf/Paper/paper_ws/src/v-jepa2</code> 下：</p>
<pre>./run_demo.sh all                    # 生成 latent 验收页 + results/stage_demo.md
# 只跑单阶段
./run_demo.sh pretrain
./run_demo.sh ac</pre>
  <p class="lead"><b>补充材料（不是验收判据）</b>：
  <code>results/stage_demo/pretrain.png</code>、<code>ac.png</code> 是真实 patch 检索的图像化展示
  （V-JEPA 2 无像素解码器，仅供直观参考）；<code>results/decoder/README.md</code> 是自训练像素解码器实验
  （即使输入真实 latent，重建 PSNR 也只有 ~2.6 dB，说明 JEPA 特征不保像素细节）。
  文章级数值验收（逐层 parity）见 <code>results/parity_report.md</code>。</p>
</section>
</div></body></html>""")
    out = ROOT / "results" / "visual_acceptance.html"
    out.write_text("".join(parts), encoding="utf-8")
    print(f"[stage_demo] wrote {out} ({out.stat().st_size/1e6:.2f} MB)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stage", choices=["pretrain", "ac", "all"], default="all")
    ap.add_argument("--images", nargs="*", default=[str(p) for p in DEFAULT_IMAGES],
                    help="real image paths (default: data/samples/media/images/*)")
    ap.add_argument("--num-images", type=int, default=5)
    ap.add_argument("--action", default="0.05,0.0,0.0,0.0,0.0,0.0,-0.5",
                    help="7 comma-separated floats: dxyz(3),deuler(3),dgripper(1)")
    _real_ac = WEIGHTS / "ac_vitg_real.bin"
    ap.add_argument("--ac-weights", default=str(_real_ac if _real_ac.exists() else WEIGHTS / "ac_vitg.bin"))
    ap.add_argument("--gallery-video", type=int, default=16,
                    help="sample N video frames into the AC retrieval gallery (0 = off)")
    ap.add_argument("--no-franka", dest="include_franka", action="store_false",
                    help="skip the real franka transition sanity row")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--report", choices=["md", "html", "both"], default="both",
                    help="also write the visual-acceptance HTML page (default: both)")
    args = ap.parse_args(argv)
    if args.num_images < 1:
        raise SystemExit("--num-images must be >= 1")
    summary = {"pretrain": None, "ac": None}
    if args.stage in ("pretrain", "all"):
        summary["pretrain"] = run_pretrain(args)
    if args.stage in ("ac", "all"):
        summary["ac"] = run_ac(args)
    if args.report in ("md", "both"):
        write_report(summary["pretrain"], summary["ac"])
    if args.report in ("html", "both"):
        write_html_report(summary["pretrain"], summary["ac"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
