#!/usr/bin/env python3
"""预取 qwen3-vl:8b 的 Ollama blob 到 models/blobs，供 `ollama pull` 复用/校验。

背景：官方 registry 在校园网单连接只有 ~300 KB/s，且 `ollama pull` 要等运行时装好才能跑。
本脚本在运行时下载期间就并行预取模型 blob（sha256 内容寻址），随后 `ollama pull qwen3-vl:8b`
只需补 manifest / 小层；若 pull 发现 blob 已存在且校验通过会直接跳过。

布局与 Ollama 一致:
  models/blobs/sha256-<hex>   <- 内容寻址 blob
  models/manifests/...        <- 由 `ollama pull` 写入
"""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from parallel_download import download_file, log, _sha256_file  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="预取 qwen3-vl:8b 模型 blob")
    ap.add_argument("--manifest", default=os.path.join(
        BASE, ".downloads", "qwen3-vl-8b-manifest.json"))
    ap.add_argument("--models-dir", default=os.path.join(BASE, "models"))
    ap.add_argument("--downloads-dir", default=os.path.join(BASE, ".downloads"))
    ap.add_argument("--chunks", type=int, default=4, help="大 blob 分块/并发数")
    ap.add_argument("--only", default=None,
                    help="只下载 mediaType 含该字符串的层, 如 model / projector")
    ap.add_argument("--verify-existing", action="store_true",
                    help="对已存在的 blob 重新做 SHA256 校验")
    args = ap.parse_args()

    with open(args.manifest, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    blobs = []
    cfg = manifest.get("config")
    if cfg:
        blobs.append((cfg["digest"], cfg["size"], cfg["mediaType"]))
    for layer in manifest.get("layers", []):
        blobs.append((layer["digest"], layer["size"], layer["mediaType"]))

    blobs_dir = os.path.join(args.models_dir, "blobs")
    os.makedirs(blobs_dir, exist_ok=True)
    total = sum(s for _, s, _ in blobs)
    log(f"模型 blob 共 {len(blobs)} 个, 合计 {total} 字节 "
        f"({total / 1024 / 1024 / 1024:.2f} GiB)")
    for digest, size, mtype in blobs:
        if args.only and args.only not in mtype:
            continue
        if not digest.startswith("sha256:"):
            log(f"跳过非 sha256 层: {digest}")
            continue
        hexd = digest.split(":", 1)[1]
        target = os.path.join(blobs_dir, f"sha256-{hexd}")
        if os.path.exists(target) and os.path.getsize(target) == size:
            if args.verify_existing:
                log(f"校验已有 blob: {target}")
                if _sha256_file(target) != hexd:
                    log(f"SHA256 不匹配，删除并重下: {target}")
                    os.remove(target)
                else:
                    log(f"已存在且校验通过: {target}")
                    continue
            else:
                log(f"已存在: {target}")
                continue
        tmp = os.path.join(args.downloads_dir, "blobs", f"sha256-{hexd}.blob")
        part_dir = os.path.join(args.downloads_dir, "blobs",
                                f"sha256-{hexd}.parts")
        url = f"https://registry.ollama.ai/v2/library/qwen3-vl/blobs/{digest}"
        log(f"下载 {mtype} ({size} 字节): {url}")
        download_file([url], tmp, size, sha256=hexd,
                      chunks=args.chunks if size > 64 * 1024 * 1024 else 1,
                      part_dir=part_dir)
        os.replace(tmp, target)
        log(f"已安装 blob: {target}")
    log("全部需要的 blob 已就绪")
    return 0


if __name__ == "__main__":
    sys.exit(main())
