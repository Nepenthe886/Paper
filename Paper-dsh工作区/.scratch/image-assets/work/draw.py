#!/usr/bin/env python3
"""Draw initial candidate bboxes and save zoom crops for refinement."""
import os, json, sys
from PIL import Image, ImageDraw, ImageFont

BASE = "/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch/image-assets"
WORK = f"{BASE}/work"

BOXES = {
 "test1.jpg": [
   ("green box", [0, 250, 460, 956], (0, 255, 0)),
   ("orange block", [530, 452, 750, 732], (255, 165, 0)),
   ("gripper L", [222, 598, 438, 956], (0, 200, 255)),
   ("gripper R", [765, 592, 1145, 956], (255, 0, 255)),
 ],
 "test2.jpg": [
   ("laptop", [0, 0, 438, 882], (255, 0, 0)),
   ("notebook", [398, 148, 940, 748], (0, 160, 255)),
   ("mug", [948, 62, 1205, 355], (0, 200, 0)),
   ("smartphone", [1020, 358, 1255, 705], (255, 0, 255)),
   ("pen", [700, 700, 1015, 855], (255, 140, 0)),
   ("pen cap", [562, 778, 692, 850], (0, 160, 160)),
 ],
 "test3.jpg": [
   ("cat", [228, 208, 1245, 668], (255, 0, 0)),
   ("bottle", [648, 84, 794, 670], (0, 160, 255)),
   ("watermelon", [752, 404, 1058, 682], (0, 200, 0)),
   ("green grapes", [488, 590, 718, 712], (255, 0, 255)),
   ("red grapes", [995, 598, 1140, 698], (255, 140, 0)),
 ],
 "test4.jpg": [
   ("hammer", [355, 130, 872, 822], (255, 0, 0)),
   ("pliers", [160, 383, 518, 912], (0, 160, 255)),
   ("screwdriver", [630, 48, 1185, 468], (0, 200, 0)),
   ("wrench", [735, 418, 1085, 705], (255, 0, 255)),
   ("tape measure", [508, 648, 690, 825], (255, 140, 0)),
   ("wall plugs", [85, 225, 320, 528], (0, 160, 160)),
   ("bits", [678, 195, 940, 420], (140, 0, 255)),
   ("screw caps", [925, 408, 1045, 558], (255, 255, 0)),
 ],
}

def font(sz=18):
    for p in ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]:
        if os.path.exists(p):
            return ImageFont.truetype(p, sz)
    return ImageFont.load_default()

f = font(18)
for name, boxes in BOXES.items():
    im = Image.open(os.path.join(BASE, name)).convert("RGB")
    d = ImageDraw.Draw(im)
    for label, (x1, y1, x2, y2), col in boxes:
        d.rectangle([x1, y1, x2, y2], outline=col, width=4)
        tw = d.textlength(label, font=f)
        d.rectangle([x1 + 3, y1 + 3, x1 + 12 + tw, y1 + 25], fill=(0, 0, 0))
        d.text((x1 + 6, y1 + 5), label, fill=col, font=f)
    im.save(os.path.join(WORK, f"cand_{name}"), "JPEG", quality=88)
print("done")
