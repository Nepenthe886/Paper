#!/usr/bin/env python3
"""Train a lightweight latent->pixel decoder for V-JEPA 2 (prototype).

V-JEPA 2 ships no pixel decoder: the encoder/predictor output patch latents, not
images.  However, a *small decoder can be learned from data*:

    decoder(LN(encoder_features[patch])) -> RGB patch (16x16)

Training data here = real video frames + real images (the same eval preprocessing:
short-side 292 -> 256 crop).  Features are cached once with the C++ encoder
(``vjepa2_encode``), then a small MLP with 2D patch-position embedding is trained
per-patch (fast on CPU).  The resulting decoder lets us visualise predicted
latents as actual images instead of nearest-neighbour patch mosaics.

Usage (memory-guarded, serialized):

    tools/heavy_run.sh -- .venv/bin/python tools/train_patch_decoder.py \
        --tag vitl --weights data/weights/vitl_real.bin --epochs 60

    # for the real AC encoder (ViT-g):
    tools/heavy_run.sh -- .venv/bin/python tools/train_patch_decoder.py \
        --tag vitg --weights data/weights/ac_vitg_real.bin --prefix encoder

Outputs:
    data/decoders/<tag>_patch_decoder.pt   (state_dict + config + metrics)
    results/decoder/<tag>_recon.png        (reconstruction sanity check)
    results/decoder/<tag>_metrics.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import vjepa2_ref as R  # noqa: E402

MEDIA = ROOT / "data" / "samples" / "media"
VIDEO = MEDIA / "bowling_kinetics_mini.mp4"
IMAGES = sorted((MEDIA / "images").glob("*.*"))
BUILD = ROOT / "build"
OUT = ROOT / "data" / "out" / "decoder"
RES = ROOT / "results" / "decoder"
MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)
SHORT, CROP, GRID, PATCH = 292, 256, 16, 16


def preprocess_crop(bgr: np.ndarray, seed: int, mode: str = "rand") -> np.ndarray:
    """Resize short side to 292 then center/random crop 256, normalize -> CHW."""
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    s = SHORT / min(h, w)
    rgb = cv2.resize(rgb, (int(round(w * s)), int(round(h * s))), interpolation=cv2.INTER_LINEAR)
    if mode == "center":
        y0, x0 = (rgb.shape[0] - CROP) // 2, (rgb.shape[1] - CROP) // 2
    else:
        rng = np.random.default_rng(seed)
        y0 = int(rng.integers(0, rgb.shape[0] - CROP + 1))
        x0 = int(rng.integers(0, rgb.shape[1] - CROP + 1))
    rgb = rgb[y0:y0 + CROP, x0:x0 + CROP].copy()
    if seed % 2 == 1:
        rgb = rgb[:, ::-1].copy()
    x = ((rgb.astype(np.float32) / 255.0 - MEAN) / STD).transpose(2, 0, 1).copy()
    return x


def collect_samples(num_video: int, augment: int, seed: int = 0) -> list[np.ndarray]:
    samples: list[np.ndarray] = []
    cap = cv2.VideoCapture(str(VIDEO))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    idxs = np.linspace(0, total - 1, num_video).round().astype(int)
    for j, i in enumerate(idxs):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
        ok, f = cap.read()
        if not ok:
            continue
        for a in range(max(1, augment)):
            samples.append(preprocess_crop(f, seed + j * 17 + a * 3,
                                           mode="center" if a == 0 else "rand"))
    cap.release()
    for k, p in enumerate(IMAGES):
        bgr = cv2.imread(str(p))
        if bgr is None:
            continue
        for a in range(max(1, augment)):
            samples.append(preprocess_crop(bgr, seed + 1000 + k * 13 + a * 5,
                                           mode="center" if a == 0 else "rand"))
    return samples


def extract_features(weights: Path, samples: list[np.ndarray], tag: str,
                     prefix: str | None) -> torch.Tensor:
    """C++-encode all samples; return LN(encoder features) [S,256,D]."""
    clip = np.stack([np.stack([x] * 2, axis=1) for x in samples], axis=0)  # [S,3,2,256,256]
    OUT.mkdir(parents=True, exist_ok=True)
    bin_path = OUT / f"{tag}_input.bin"
    np.ascontiguousarray(clip, dtype=np.float32).tofile(bin_path)
    dump = OUT / f"{tag}_dump"
    argv = [str(BUILD / "vjepa2_encode"), "--weights", str(weights),
            "--input", str(bin_path), "--input-shape", f"{len(samples)},3,2,{CROP},{CROP}",
            "--dump", str(dump)]
    if prefix:
        argv += ["--prefix", prefix]
    subprocess.run(argv, cwd=ROOT, check=True)
    idx = json.loads((dump / "index.json").read_text())
    spec = idx["tensors"]["out"]
    arr = np.frombuffer((dump / spec["file"]).read_bytes(), dtype=np.float32)
    feats = torch.from_numpy(arr.reshape(tuple(int(s) for s in spec["shape"])).copy())
    return F.layer_norm(feats, (feats.size(-1),))


def to_patch_pixels(x: np.ndarray) -> np.ndarray:
    """[S,3,256,256] normalized -> [S,256,16,16,3] (token order h,w)."""
    s = x.shape[0]
    t = torch.from_numpy(x).reshape(s, 3, GRID, PATCH, GRID, PATCH)
    t = t.permute(0, 2, 4, 1, 3, 5).reshape(s, GRID * GRID, 3, PATCH, PATCH)
    return t.permute(0, 1, 3, 4, 2).numpy()  # [S,256,16,16,3]


class PatchDecoder(nn.Module):
    def __init__(self, dim: int, width: int = 512):
        super().__init__()
        self.pos = nn.Parameter(torch.zeros(GRID * GRID, 2))
        nn.init.uniform_(self.pos, -1, 1)
        self.net = nn.Sequential(
            nn.Linear(dim + 2, width), nn.GELU(),
            nn.Linear(width, width), nn.GELU(),
            nn.Linear(width, 3 * PATCH * PATCH),
        )

    def forward(self, feats: torch.Tensor) -> torch.Tensor:
        """feats [S,256,D] -> patches [S,256,3,16,16]."""
        s = feats.shape[0]
        pos = self.pos.unsqueeze(0).expand(s, -1, -1)
        out = self.net(torch.cat([feats, pos], dim=-1))
        return out.view(s, GRID * GRID, 3, PATCH, PATCH)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag", required=True, help="decoder name, e.g. vitl / vitg")
    ap.add_argument("--weights", required=True, help="encoder weight manifest (.bin)")
    ap.add_argument("--prefix", default=None, help="weight prefix for AC ckpt (encoder)")
    ap.add_argument("--num-video", type=int, default=120)
    ap.add_argument("--augment", type=int, default=2)
    ap.add_argument("--epochs", type=int, default=60)
    ap.add_argument("--width", type=int, default=512)
    ap.add_argument("--out-dir", default=str(ROOT / "data" / "decoders"))
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)
    torch.manual_seed(args.seed)
    OUT.mkdir(parents=True, exist_ok=True)
    RES.mkdir(parents=True, exist_ok=True)

    print(f"[decoder] collecting training samples ...")
    samples = collect_samples(args.num_video, args.augment, args.seed)
    X_np = np.stack(samples, axis=0)
    print(f"[decoder] {len(samples)} samples ({args.num_video} video frames + images, augment={args.augment})")
    cache = OUT / f"{args.tag}_feats.pt"
    if cache.exists():
        blob = torch.load(cache, map_location="cpu", weights_only=False)
        if blob.get("n_samples") == len(samples):
            feats = blob["feats"]
            print(f"[decoder] loaded cached features {tuple(feats.shape)} from {cache}")
        else:
            feats = None
    else:
        feats = None
    if feats is None:
        print(f"[decoder] extracting encoder features with C++ ({Path(args.weights).name}) ...")
        feats = extract_features(Path(args.weights), samples, args.tag, args.prefix)  # [S,256,D]
        torch.save({"feats": feats, "n_samples": len(samples)}, cache)
    D = feats.size(-1)
    # token order: [S,256,16,16,3] -> [S,256,3,16,16]
    pix = torch.from_numpy(to_patch_pixels(X_np)).float().permute(0, 1, 4, 2, 3).contiguous()
    S = feats.size(0)
    n_val = max(4, S // 8)
    perm = torch.randperm(S, generator=torch.Generator().manual_seed(args.seed))
    val_idx, tr_idx = perm[:n_val], perm[n_val:]

    model = PatchDecoder(D, args.width)
    opt = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=1e-2)
    x_tr = feats[tr_idx].reshape(-1, D)                 # [N, D]
    pos_tr = model.pos.unsqueeze(0).expand(len(tr_idx), -1, -1).reshape(-1, 2)
    y_tr = pix[tr_idx].reshape(-1, 3, PATCH, PATCH)     # [N,3,16,16]
    bs = 8192
    n = x_tr.size(0)
    for ep in range(1, args.epochs + 1):
        model.train()
        order = torch.randperm(n)
        total = 0.0
        for b in range(0, n, bs):
            idx = order[b:b + bs]
            inp = torch.cat([x_tr[idx], pos_tr[idx]], dim=-1)
            pred = model.net(inp).view(-1, 3, PATCH, PATCH)
            loss = F.mse_loss(pred, y_tr[idx])
            opt.zero_grad()
            loss.backward()
            opt.step()
            total += float(loss.detach()) * len(idx)
        if ep % 10 == 0 or ep == args.epochs:
            model.eval()
            with torch.no_grad():
                idx = val_idx
                inp = torch.cat([feats[idx].reshape(-1, D),
                                 model.pos.unsqueeze(0).expand(n_val, -1, -1).reshape(-1, 2)], dim=-1)
                pred = model.net(inp).view(n_val, GRID * GRID, 3, PATCH, PATCH)
                val_loss = float(F.mse_loss(pred, pix[idx]))
                # reconstruction PSNR in [0,1] pixel space
                psnr = float(-10 * torch.log10(((pred - pix[idx]) ** 2).mean().clamp_min(1e-12)))
            print(f"[decoder] epoch {ep:03d} train_mse={total/n:.5f} val_mse={val_loss:.5f} "
                  f"val_psnr={psnr:.2f} dB")

    # ---- save + reconstruction sanity sheet ---------------------------------
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = out_dir / f"{args.tag}_patch_decoder.pt"
    torch.save({"state_dict": model.state_dict(), "dim": D, "width": args.width,
                "tag": args.tag, "weights": str(args.weights), "prefix": args.prefix,
                "feature_space": "LN(encoder features)", "patch": PATCH, "grid": GRID,
                "val_mse": val_loss, "val_psnr_db": psnr}, ckpt_path)
    metrics = {"tag": args.tag, "dim": D, "width": args.width, "samples": S,
               "val_mse": val_loss, "val_psnr_db": psnr, "ckpt": str(ckpt_path),
               "weights": str(args.weights)}
    (RES / f"{args.tag}_metrics.json").write_text(json.dumps(metrics, indent=2))

    # decode held-out patches from TRUE latents -> images, compare with targets
    model.eval()
    with torch.no_grad():
        idx = val_idx[:8]
        inp = torch.cat([feats[idx].reshape(-1, D),
                         model.pos.unsqueeze(0).expand(len(idx), -1, -1).reshape(-1, 2)], dim=-1)
        recon = model.net(inp).view(len(idx), GRID, GRID, 3, PATCH, PATCH)
        recon = recon.permute(0, 3, 1, 4, 2, 5).reshape(len(idx), 3, CROP, CROP).clamp(-3, 3)
        recon = recon * torch.from_numpy(STD).view(1, 3, 1, 1) + torch.from_numpy(MEAN).view(1, 3, 1, 1)
        gt = torch.from_numpy(X_np[idx]) * torch.from_numpy(STD).view(1, 3, 1, 1) + \
             torch.from_numpy(MEAN).view(1, 3, 1, 1)
    rows = []
    for k in range(len(idx)):
        rows.append(np.concatenate([gt[k].permute(1, 2, 0).numpy(),
                                    recon[k].permute(1, 2, 0).numpy()], axis=1))
    sheet = np.clip(np.stack(rows, 0) * 255, 0, 255).astype(np.uint8)
    sheet = np.concatenate([np.repeat(r, 1, axis=0) for r in sheet], axis=0)
    cv2.imwrite(str(RES / f"{args.tag}_recon.png"), cv2.cvtColor(sheet, cv2.COLOR_RGB2BGR))
    print(f"[decoder] saved {ckpt_path}; reconstruction sheet -> {RES / (args.tag + '_recon.png')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
