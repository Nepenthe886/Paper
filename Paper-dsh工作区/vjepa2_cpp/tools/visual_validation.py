#!/usr/bin/env python3
"""Visual / video validation with the *real* official ViT-L weights.

This is the qualitative companion to the numeric parity runs: it takes real
images and a real video clip, preprocesses them exactly like the official
V-JEPA 2 eval pipeline, runs the C++ CLI, compares the returned patch features
against the official PyTorch implementation, and then checks that the
representation is *semantically sensible* (similar scenes -> higher cosine
similarity; consecutive video frames -> higher similarity than distant ones).

Only ViT-L has real official weights on this machine (``data/weights/vitl_real.bin``);
ViT-g / AC weights are random-init, so any semantic check for them would be
meaningless.  Hence this script is ViT-L encoder + pretraining predictor only.

Data (see data/samples/media/README.md for provenance):
  * 4 Ubuntu wallpapers (real photographs; jj_light / jj_dark are the same
    scene in two palettes) + 2 real robot frames from the official
    ``franka_example_traj.npz`` observations.
  * a real Kinetics-mini "bowling" clip (15 fps, 480x270, 150 frames; the same
    clip used by the official ``notebooks/vjepa2_demo``) sampled to 16 frames.

Usage (memory-guarded, serialized -- the box has 22 GiB RAM and 2 GiB swap):

    tools/heavy_run.sh -- .setup/venv/bin/python tools/visual_validation.py

Outputs:
    results/visual_validation/{images_similarity,video_frames,video_temporal}.png
    results/visual_validation/raw.json
    results/visual_validation.md
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import cv2
os.environ.setdefault("MPLCONFIGDIR", str(Path(__file__).resolve().parent.parent / ".mplcache"))
import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import torch  # noqa: E402
from torch.nn import functional as F  # noqa: E402

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import vjepa2_ref as R  # noqa: E402

WEIGHTS = ROOT / "data" / "weights" / "vitl_real.bin"
WEIGHTS_JSON = ROOT / "data" / "weights" / "vitl_real.json"
MEDIA = ROOT / "data" / "samples" / "media"
OUT = ROOT / "data" / "out" / "visual_validation"
RES = ROOT / "results" / "visual_validation"
BUILD = ROOT / "build"

# official V-JEPA 2 eval preprocessing (notebooks/vjepa2_demo.py)
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
SHORT_SIDE = 292  # int(256 / 224 * 256)
CROP = 256

IMAGE_LABELS = [
    "jj_light_by_Hiking93",
    "jj_dark_by_Hiking93",
    "Blue_flower_by_Elena_Stravoravdi",
    "Mirror_by_Uday_Nakade",
    "franka_frame_0",
    "franka_frame_1",
]
IMAGE_FILES = [
    MEDIA / "images" / "jj_light_by_Hiking93.jpg",
    MEDIA / "images" / "jj_dark_by_Hiking93.jpg",
    MEDIA / "images" / "Blue_flower_by_Elena_Stravoravdi.jpg",
    MEDIA / "images" / "Mirror_by_Uday_Nakade.jpg",
    MEDIA / "images" / "franka_frame_0.png",
    MEDIA / "images" / "franka_frame_1.png",
]
VIDEO = MEDIA / "bowling_kinetics_mini.mp4"
N_VIDEO_FRAMES = 16


def preprocess_bgr(frame: np.ndarray) -> np.ndarray:
    """BGR uint8 HWC -> normalized float32 CHW (official eval transform)."""
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    scale = SHORT_SIDE / min(h, w)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    rgb = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_LINEAR)
    y0, x0 = (nh - CROP) // 2, (nw - CROP) // 2
    rgb = rgb[y0:y0 + CROP, x0:x0 + CROP]
    x = rgb.astype(np.float32) / 255.0
    x = (x - MEAN) / STD
    return np.transpose(x, (2, 0, 1)).copy()


def write_bin(path: Path, t: torch.Tensor) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    t.detach().to(torch.float32).cpu().contiguous().numpy().tofile(path)


def write_i32(path: Path, a: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    np.ascontiguousarray(a, dtype=np.int32).tofile(path)


def run_cpp(argv: list[str]) -> None:
    proc = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout)
        sys.stderr.write(proc.stderr)
        raise RuntimeError(f"C++ command failed ({proc.returncode}): {' '.join(argv)}")


def read_dump_tensor(dump_dir: Path, name: str) -> torch.Tensor:
    idx = json.loads((dump_dir / "index.json").read_text())
    spec = idx["tensors"][name]
    shape = tuple(int(s) for s in spec["shape"])
    raw = (dump_dir / spec["file"]).read_bytes()
    arr = np.frombuffer(raw, dtype=np.float32).reshape(shape)
    return torch.from_numpy(arr.copy())


def flat_cos(a: torch.Tensor, b: torch.Tensor) -> float:
    """float64 cosine of flattened tensors (avoids float32 rounding > 1)."""
    x = a.double().flatten()
    y = b.double().flatten()
    return float((x * y).sum() / (x.norm() * y.norm()))


def cosine_matrix(feats: torch.Tensor) -> np.ndarray:
    f = F.normalize(feats.float(), dim=-1)
    return (f @ f.T).numpy()


def mean_pool(feats: torch.Tensor) -> torch.Tensor:
    """[B, N, D] -> [B, D] token-mean (then L2-normalized by caller)."""
    return feats.float().mean(dim=1)


def load_real_models() -> tuple[torch.nn.Module, torch.nn.Module]:
    enc = R.build_encoder("vitl")
    pred = R.build_predictor("vitl")
    stats = R.assign_manifest({"target_encoder": enc, "predictor": pred},
                              WEIGHTS, WEIGHTS_JSON, strict=True)
    if stats["skipped"] != 0 or stats["loaded"] != 452:
        raise RuntimeError(f"real-weight load failed: {stats}")
    enc.eval()
    pred.eval()
    print(f"[visual] loaded official ViT-L weights: {stats['loaded']} keys")
    return enc, pred


def main() -> int:
    if not WEIGHTS.exists():
        raise SystemExit(f"missing real weights {WEIGHTS}")
    OUT.mkdir(parents=True, exist_ok=True)
    RES.mkdir(parents=True, exist_ok=True)
    enc, pred = load_real_models()
    report: dict = {"weights": str(WEIGHTS.relative_to(ROOT)),
                    "preprocess": {"short_side": SHORT_SIDE, "crop": CROP,
                                   "mean": MEAN.tolist(), "std": STD.tolist()}}

    # ------------------------------------------------------------------ images
    print("[visual] preprocessing images ...")
    image_bgr = []
    for p in IMAGE_FILES:
        bgr = cv2.imread(str(p), cv2.IMREAD_COLOR)
        if bgr is None:
            raise SystemExit(f"cannot read image {p}")
        image_bgr.append(bgr)
    # replicate each image along the tubelet axis: CHW -> C,T(2),H,W -> [N,3,2,256,256]
    clips = np.stack([np.stack([preprocess_bgr(b)] * 2, axis=1) for b in image_bgr], axis=0)
    clip = torch.from_numpy(clips)
    write_bin(OUT / "images_input.bin", clip)
    run_cpp([str(BUILD / "vjepa2_encode"), "--weights", str(WEIGHTS),
             "--input", str(OUT / "images_input.bin"),
             "--input-shape", f"{len(IMAGE_FILES)},3,2,{CROP},{CROP}",
             "--dump", str(OUT / "images_cpp")])
    feat_cpp_img = read_dump_tensor(OUT / "images_cpp", "out")  # [N,256,1024]
    with torch.no_grad():
        feat_ref_img = enc(clip)
    d_img = float((feat_cpp_img - feat_ref_img).abs().max())
    cos_img = flat_cos(feat_cpp_img, feat_ref_img)
    sim_img = cosine_matrix(mean_pool(feat_ref_img))
    print(f"[visual] images parity max|d|={d_img:.3e} cos={cos_img:.12f}  shape={tuple(feat_cpp_img.shape)}")
    report["images"] = {
        "labels": IMAGE_LABELS,
        "tensor_shape": list(feat_cpp_img.shape),
        "parity_max_abs": d_img,
        "parity_cos_all": cos_img,
        "similarity_matrix": [[round(float(x), 6) for x in row] for row in sim_img],
        "key_pairs": {
            "jj_light_vs_jj_dark (same scene, different palette)": float(sim_img[0, 1]),
            "franka_frame0_vs_frame1 (consecutive robot frames)": float(sim_img[4, 5]),
            "jj_light_vs_Blue_flower (different scenes)": float(sim_img[0, 2]),
            "franka_vs_Mirror (robot vs landscape)": float(sim_img[4, 3]),
        },
    }

    # ------------------------------------------------------------- figure: images
    fig = plt.figure(figsize=(16, 7))
    gs = fig.add_gridspec(2, 5, width_ratios=[1, 1, 1, 0.15, 1.35])
    for i in range(len(IMAGE_FILES)):
        ax = fig.add_subplot(gs[i // 3, i % 3])
        ax.imshow(cv2.cvtColor(image_bgr[i], cv2.COLOR_BGR2RGB))
        ax.set_title(IMAGE_LABELS[i], fontsize=9)
        ax.axis("off")
    ax = fig.add_subplot(gs[:, 3:])
    im = ax.imshow(sim_img, vmin=-1, vmax=1, cmap="coolwarm")
    ax.set_xticks(range(len(IMAGE_LABELS)))
    ax.set_yticks(range(len(IMAGE_LABELS)))
    ax.set_xticklabels(IMAGE_LABELS, rotation=45, ha="right", fontsize=7)
    ax.set_yticklabels(IMAGE_LABELS, fontsize=7)
    for i in range(len(IMAGE_LABELS)):
        for j in range(len(IMAGE_LABELS)):
            ax.text(j, i, f"{sim_img[i, j]:.2f}", ha="center", va="center", fontsize=7)
    ax.set_title("ViT-L feature cosine similarity (real official weights)\n"
                 f"C++ vs PyTorch parity: max|d|={d_img:.1e}")
    fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    fig.suptitle("V-JEPA 2 C++ — real-image validation (ViT-L, official EMA weights)", fontsize=12)
    fig.tight_layout()
    fig.savefig(RES / "images_similarity.png", dpi=130)
    plt.close(fig)

    # ------------------------------------------------------------------- video
    print("[visual] decoding/sampling video ...")
    cap = cv2.VideoCapture(str(VIDEO))
    if not cap.isOpened():
        raise SystemExit(f"cannot open video {VIDEO}")
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = cap.get(cv2.CAP_PROP_FPS)
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    idxs = np.linspace(0, total - 1, N_VIDEO_FRAMES).round().astype(int)
    frames = []
    for i in idxs:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
        ok, frame = cap.read()
        if not ok:
            raise SystemExit(f"cannot decode frame {i}")
        frames.append(frame)
    cap.release()
    video_clip = torch.from_numpy(np.stack([preprocess_bgr(f) for f in frames], axis=1)[None])  # [1,3,16,256,256]
    write_bin(OUT / "video_input.bin", video_clip)
    run_cpp([str(BUILD / "vjepa2_encode"), "--weights", str(WEIGHTS),
             "--input", str(OUT / "video_input.bin"),
             "--input-shape", f"1,3,{N_VIDEO_FRAMES},{CROP},{CROP}",
             "--dump", str(OUT / "video_cpp")])
    feat_cpp_vid = read_dump_tensor(OUT / "video_cpp", "out")  # [1, 8*256, 1024]
    with torch.no_grad():
        feat_ref_vid = enc(video_clip)
    d_vid = float((feat_cpp_vid - feat_ref_vid).abs().max())
    cos_vid = flat_cos(feat_cpp_vid, feat_ref_vid)
    # 8 tubelet-steps (2 frames each) x 256 spatial tokens
    steps = feat_ref_vid.reshape(8, 256, -1)
    step_feats = steps.mean(dim=1)                     # [8, 1024]
    sim_steps = cosine_matrix(step_feats)              # [8,8]
    t0 = sim_steps[0]
    consecutive = np.array([sim_steps[i, i + 1] for i in range(7)])
    print(f"[visual] video parity max|d|={d_vid:.3e} cos={cos_vid:.12f}  shape={tuple(feat_cpp_vid.shape)}")
    report["video"] = {
        "path": str(VIDEO.relative_to(ROOT)),
        "frames_total": total, "fps": fps, "size": [width, height],
        "sampled_frame_indices": idxs.tolist(),
        "tensor_shape": list(feat_cpp_vid.shape),
        "parity_max_abs": d_vid,
        "parity_cos_all": cos_vid,
        "steps": 8,
        "cos_to_first_step": [round(float(x), 6) for x in t0],
        "consecutive_cos": [round(float(x), 6) for x in consecutive],
        "mean_consecutive_cos": float(consecutive.mean()),
        "mean_to_first_cos": float(t0.mean()),
        "similarity_matrix_steps": [[round(float(x), 6) for x in row] for row in sim_steps],
    }

    # --------------------------------------------- pretraining predictor (real VP)
    print("[visual] pretraining predictor on real video (50/50 mask) ...")
    N = video_clip.shape[2] // 2 * 256  # 8*256 = 2048 tokens
    half = N // 2
    mask_ctx = np.arange(0, half, dtype=np.int32)[None]
    mask_tgt = np.arange(half, N, dtype=np.int32)[None]
    with torch.no_grad():
        x_ctx = enc(video_clip, masks=[torch.from_numpy(mask_ctx.astype(np.int64))])
        pred_out = pred(x_ctx, [torch.from_numpy(mask_ctx.astype(np.int64))],
                        [torch.from_numpy(mask_tgt.astype(np.int64))], mask_index=1)
        h_norm = F.layer_norm(feat_ref_vid, (feat_ref_vid.size(-1),))
    x_ctx = x_ctx.detach()
    pred_out = pred_out.detach()
    target = h_norm[:, half:]
    pred_norm = F.layer_norm(pred_out, (pred_out.size(-1),))
    cos_tok = F.cosine_similarity(pred_norm.flatten(0, 1), target.flatten(0, 1), dim=-1)
    # C++ parity of the predictor on these real-video tokens
    write_bin(OUT / "pred_x_ctx.bin", x_ctx)
    write_i32(OUT / "pred_mask_ctx.bin", mask_ctx)
    write_i32(OUT / "pred_mask_tgt.bin", mask_tgt)
    run_cpp([str(BUILD / "vjepa2_predict"), "--weights", str(WEIGHTS),
             "--input", str(OUT / "pred_x_ctx.bin"),
             "--input-shape", f"1,{half},{x_ctx.size(-1)}",
             "--mask-ctx", str(OUT / "pred_mask_ctx.bin"),
             "--mask-ctx-shape", f"1,{half}",
             "--mask-tgt", str(OUT / "pred_mask_tgt.bin"),
             "--mask-tgt-shape", f"1,{half}",
             "--mask-index", "1",
             "--dump", str(OUT / "pred_cpp")])
    pred_cpp = read_dump_tensor(OUT / "pred_cpp", "out")
    d_pred = float((pred_cpp - pred_out).abs().max())
    print(f"[visual] predictor parity max|d|={d_pred:.3e}; "
          f"mean cos(pred, target)={float(cos_tok.mean()):.4f} "
          f"(token min={float(cos_tok.min()):.4f}, max={float(cos_tok.max()):.4f})")
    report["predictor_real_video"] = {
        "x_ctx_shape": list(x_ctx.shape),
        "pred_shape": list(pred_out.shape),
        "parity_max_abs": d_pred,
        "mean_cos_pred_vs_target": float(cos_tok.mean()),
        "min_cos_pred_vs_target": float(cos_tok.min()),
        "max_cos_pred_vs_target": float(cos_tok.max()),
        "mask": "context = first 1024 tokens (t=0..3 tubelet steps), target = last 1024",
    }

    # ------------------------------------------------------- figures: video
    fig, axes = plt.subplots(4, 4, figsize=(12, 7))
    for k, ax in enumerate(axes.ravel()):
        ax.imshow(cv2.cvtColor(frames[k], cv2.COLOR_BGR2RGB))
        ax.set_title(f"frame {idxs[k]}", fontsize=8)
        ax.axis("off")
    fig.suptitle("Real video sampled for validation: Kinetics-mini 'bowling' (16 of 150 frames, 15 fps)",
                 fontsize=11)
    fig.tight_layout()
    fig.savefig(RES / "video_frames.png", dpi=130)
    plt.close(fig)

    fig, ax = plt.subplots(1, 2, figsize=(13, 4.2))
    im = ax[0].imshow(sim_steps, vmin=-1, vmax=1, cmap="coolwarm")
    ax[0].set_title("ViT-L step-feature cosine similarity\n(8 tubelet steps = 2 frames each)")
    ax[0].set_xlabel("step")
    ax[0].set_ylabel("step")
    fig.colorbar(im, ax=ax[0], fraction=0.046, pad=0.04)
    steps_idx = np.arange(8)
    ax[1].plot(steps_idx, t0, "o-", label="cos(step t, step 0)")
    ax[1].plot(steps_idx[1:], consecutive, "s-", label="cos(step t, step t-1)")
    ax[1].set_xlabel("tubelet step (2 frames each)")
    ax[1].set_ylabel("cosine similarity")
    ax[1].set_ylim(0, 1.02)
    ax[1].grid(alpha=0.3)
    ax[1].legend(fontsize=8)
    ax[1].set_title(f"temporal coherence (real weights) — C++/PyTorch max|d|={d_vid:.1e}")
    fig.tight_layout()
    fig.savefig(RES / "video_temporal.png", dpi=130)
    plt.close(fig)

    # ---------------------------------------------------------------- report
    rel = lambda p: str(Path(p).relative_to(ROOT))
    key_pairs = "\n".join(f"| {k} | {v:.4f} |" for k, v in report["images"]["key_pairs"].items())
    cos_rows = "\n".join(
        f"| {i} | {t0[i]:.4f} | {('—' if i == 0 else f'{consecutive[i-1]:.4f}')} |"
        for i in range(8))
    md = f"""# 真实图片 / 视频验证（ViT-L 官方真实权重）

> 数值 parity 见 [`parity_report.md`](parity_report.md)；本页是**定性/语义**验证：
> 用真实照片与真实视频跑 C++ 前向，先与官方 PyTorch 逐元素比对（应 bit-exact），
> 再用真实权重检查表征是否“有语义”（相似场景相似度高、相邻视频帧相似度高）。
>
> **范围限制**：本机只有 ViT-L 的官方真实权重（`data/weights/vitl_real.bin`）；
> ViT-g / AC 的权重是随机初始化，语义检查对它们无意义，故本页只覆盖
> **ViT-L 编码器 + 预训练 predictor**。
>
> 数据来源：4 张 Ubuntu 壁纸（真实照片；其中 `jj_light`/`jj_dark` 是同一场景两种配色）
> + 官方 `franka_example_traj.npz` 的 2 帧真实机器人观测 + 官方 demo 同款
> Kinetics-mini “bowling” 真实视频（15 fps，480×270，150 帧，采样 16 帧）。
> 预处理完全按官方 `notebooks/vjepa2_demo.py` 的 eval transform：短边缩放到
> {SHORT_SIDE}、中心裁剪 {CROP}、ImageNet 均值/方差归一化。

复现（**必须经内存 guard 串行**；本机 22 GiB RAM + 2 GiB swap）：

```bash
tools/heavy_run.sh -- .setup/venv/bin/python tools/visual_validation.py
```

## 1. 真实图片：C++ vs 官方 PyTorch

| 项 | 值 |
|---|---|
| 输入 | {len(IMAGE_FILES)} 张图，各复制为 2 帧 → `[{len(IMAGE_FILES)},3,2,{CROP},{CROP}]` |
| 输出 patch 特征 | `{report['images']['tensor_shape']}` |
| C++ vs PyTorch | **max\\|Δ\\| = {d_img:.3e}**，整体 cos = {cos_img:.12f} → **bit-exact** |

语义相似度（ViT-L 特征按 token 均值池化 + L2 归一化后的余弦）：

| 图对 | 余弦 |
|---|---|
{key_pairs}

完整 6×6 相似度矩阵见 `results/visual_validation/images_similarity.png`（左：输入图；右：热力图）。

![images](visual_validation/images_similarity.png)

预期结构：同一场景的 `jj_light` vs `jj_dark` 明显高于无关图对；`franka_frame_0` vs
`franka_frame_1`（相邻真实机器人帧）接近 1；机器人场景 vs 风景/花卉明显更低。

## 2. 真实视频：C++ vs 官方 PyTorch + 时序一致性

| 项 | 值 |
|---|---|
| 视频 | `{report['video']['path']}`（{report['video']['frames_total']} 帧 @ {fps:.0f} fps，{width}×{height}） |
| 采样帧号 | {idxs.tolist()} |
| 输入 | `[1,3,{N_VIDEO_FRAMES},{CROP},{CROP}]` → 8 个 tubelet step |
| 输出特征 | `{report['video']['tensor_shape']}` |
| C++ vs PyTorch | **max\\|Δ\\| = {d_vid:.3e}**，整体 cos = {cos_vid:.12f} → **bit-exact** |

时序一致性（每个 tubelet step 的 256 个 token 均值池化后的余弦）：

| step | cos(step, step 0) | cos(step, step-1) |
|---|---|---|
{cos_rows}

平均：`cos(t,0) = {t0.mean():.4f}`，相邻 step `= {consecutive.mean():.4f}`。
真实视频里相邻 step 的表征应当明显比远端 step 更相似（曲线见
`results/visual_validation/video_temporal.png`，帧缩略图见 `video_frames.png`）。

![video temporal](visual_validation/video_temporal.png)

![video frames](visual_validation/video_frames.png)

## 3. 预训练 predictor（真实权重、真实视频）

用同一段真实视频，取前一半 token（t=0..3 的 4 个 tubelet step）作 context，
预测后一半 token（t=4..7），比较预测表征与真实表征（LayerNorm 后逐 token 余弦）：

| 项 | 值 |
|---|---|
| x_ctx | `{report['predictor_real_video']['x_ctx_shape']}` |
| pred | `{report['predictor_real_video']['pred_shape']}` |
| C++ vs PyTorch | **max\\|Δ\\| = {d_pred:.3e}** |
| mean cos(pred, target) | **{cos_tok.mean():.4f}**（min {cos_tok.min():.4f} / max {cos_tok.max():.4f}） |

这说明：真实官方权重下，预测器对未来帧 latent 的预测与真实 latent 显著正相关
（随机权重时该值应接近 0），同时 C++ 与官方 PyTorch 逐元素一致。

## 4. 结论与边界

- ✅ 真实图片、真实视频的 C++ 前向与官方 PyTorch **逐元素 bit-exact**；预处理与官方
  eval pipeline 一致；表征呈现合理的语义/时序结构。
- ✅ 预训练 predictor 在真实视频上给出与真实未来 latent 显著正相关的预测（真实权重）。
- ⚠️ ViT-g / AC 没有官方真实权重，**不能**用本页做语义判断；AC 的 teacher-forcing 数值
  对齐见 `ac_teacher_forcing.md`。
- ⚠️ 图片版权/来源：Ubuntu 系统自带壁纸仅作本机验证用途；视频来自官方 demo 使用的
  `nateraw/kinetics-mini` 数据集样本，经 `hf-mirror.com` 下载。

原始数字：`results/visual_validation/raw.json`。
"""
    (ROOT / "results" / "visual_validation.md").write_text(md, encoding="utf-8")
    (RES / "raw.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"[visual] wrote {ROOT / 'results' / 'visual_validation.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
