#!/usr/bin/env python3
"""Prepare final test images from sources and draw labeled coordinate grids."""
import os
from PIL import Image, ImageDraw, ImageFont

BASE = "/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch/image-assets"
SRC = {
    "test1.jpg": "/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch/mm-camera/soarm_sample_observation.png",
    "test2.jpg": f"{BASE}/cand/pex-3893072.jpg",
    "test3.jpg": f"{BASE}/cand/pex-36667065.jpg",
    "test4.jpg": f"{BASE}/cand/pex-175039.jpg",
}
OUT = BASE
WORK = f"{BASE}/work"
os.makedirs(WORK, exist_ok=True)

def load_font(size=16):
    for p in ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()

font = load_font(18)

for name, src in SRC.items():
    im = Image.open(src).convert("RGB")
    w, h = im.size
    # Enforce short side 640-1280; only downscale when needed, keep native otherwise
    short = min(w, h)
    if short > 1280:
        scale = 1280 / short
        im = im.resize((round(w * scale), round(h * scale)), Image.LANCZOS)
    out_path = os.path.join(OUT, name)
    im.save(out_path, "JPEG", quality=90, optimize=True, progressive=True)
    w, h = im.size
    print(f"{name}: {src} -> {w}x{h} {os.path.getsize(out_path)} bytes")

    # Grid overlay
    g = im.copy()
    d = ImageDraw.Draw(g)
    for x in range(0, w, 100):
        d.line([(x, 0), (x, h)], fill=(255, 0, 255), width=1)
        d.rectangle([x + 1, 0, x + 46, 20], fill=(0, 0, 0))
        d.text((x + 3, 1), str(x), fill=(255, 255, 0), font=font)
    for y in range(0, h, 100):
        d.line([(0, y), (w, y)], fill=(0, 255, 255), width=1)
        d.rectangle([0, y + 1, 46, y + 21], fill=(0, 0, 0))
        d.text((3, y + 2), str(y), fill=(255, 255, 0), font=font)
    g.save(os.path.join(WORK, f"grid_{name}"), "JPEG", quality=85)
