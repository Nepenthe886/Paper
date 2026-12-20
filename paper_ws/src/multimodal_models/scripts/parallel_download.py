#!/usr/bin/env python3
"""分块并行、可断点续传、多镜像回退的文件下载器（仅用 Python 标准库 + curl）。

适用场景：校园网等单连接不稳定/限速环境，下载 GB 级 Ollama 运行时与模型 blob。

特性:
  * 把文件切成 N 块，每块独立断点续传（part_XX 文件）；
  * 每块失败自动轮换镜像并重试；
  * 校验总大小与可选 SHA256；
  * 每 15 秒打印总体进度、速度与 ETA。

单独使用示例:
  python3 parallel_download.py --out /tmp/a.bin --size 12345 --sha256 abc... \
      --url https://a --url https://b --chunks 4
"""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import threading
import time

_PRINT_LOCK = threading.Lock()


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    with _PRINT_LOCK:
        print(line, flush=True)


def _sha256_file(path, bufsize=8 * 1024 * 1024):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(bufsize)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _append_file(src, dst):
    with open(src, "rb") as fin, open(dst, "ab") as fout:
        shutil.copyfileobj(fin, fout, length=4 * 1024 * 1024)


def _chunk_worker(i, start, end, total_size, part_path, urls, state, retries):
    """下载 [start, end] 区间到 part_path，支持续传。"""
    expected = end - start + 1
    attempt = 0
    while True:
        have = os.path.getsize(part_path) if os.path.exists(part_path) else 0
        if have > expected:
            os.truncate(part_path, expected)
            have = expected
        if have == expected:
            state["done"][i] = expected
            return
        if attempt >= retries:
            raise RuntimeError(
                f"chunk {i} 重试 {retries} 次仍失败（已完成 {have}/{expected} 字节）")
        url = urls[attempt % len(urls)]
        rstart = start + have
        rend = end
        remaining = expected - have
        tmp = part_path + ".tmp"
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass
        cmd = [
            "curl", "-sS", "-L", "--fail",
            "--connect-timeout", "20",
            "--speed-time", "45", "--speed-limit", "5000",
            "--max-time", "360",
            "-r", f"{rstart}-{rend}",
            "-o", tmp, "-w", "%{http_code}", url,
        ]
        t0 = time.time()
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=1900)
            rc = p.returncode
            out = (p.stdout or "").strip().split()
            code = out[-1] if out else ""
            err = (p.stderr or "").strip().splitlines()
            err_tail = err[-1][:160] if err else ""
        except subprocess.TimeoutExpired:
            rc, code, err_tail = -9, "", "subprocess timeout"
        tmp_size = os.path.getsize(tmp) if os.path.exists(tmp) else 0
        ok_range = (code == "206") or (
            code == "200" and have == 0 and remaining == total_size)
        appended = 0
        if ok_range and tmp_size > 0 and tmp_size <= remaining:
            _append_file(tmp, part_path)
            appended = tmp_size
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass
        have += appended
        state["done"][i] = have
        attempt += 1
        dt = max(time.time() - t0, 0.001)
        if appended > 0 and have == expected:
            log(f"chunk {i:02d} 完成: {have}/{expected} 字节 "
                f"(本次 {appended} 字节, {appended / dt / 1024:.1f} KB/s, "
                f"来源 {url.split('/')[2]})")
            return
        log(f"chunk {i:02d} 尝试#{attempt}: 追加 {appended} 字节, "
            f"进度 {have}/{expected} (HTTP {code or '?'}, rc={rc}, "
            f"{err_tail or 'ok'}, 来源 {url.split('/')[2]})")
        backoff = min(5 + 3 * attempt, 30)
        time.sleep(backoff)


def _current_bytes(parts):
    total = 0
    for p in parts:
        for f in (p, p + ".tmp"):
            try:
                total += os.path.getsize(f)
            except FileNotFoundError:
                pass
    return total


def download_file(urls, out_path, total_size, sha256=None, chunks=4,
                  part_dir=None, retries=200, verify_existing=True):
    """下载单个文件。成功返回 True；失败抛出 RuntimeError。"""
    urls = [u for u in urls if u]
    if not urls:
        raise ValueError("至少需要一个 --url")
    chunks = max(1, min(chunks, total_size))
    out_path = os.path.abspath(out_path)
    if part_dir is None:
        part_dir = out_path + ".parts"
    os.makedirs(part_dir, exist_ok=True)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)

    # 已存在完整文件：默认直接校验/跳过
    if os.path.exists(out_path) and os.path.getsize(out_path) == total_size:
        if not sha256 or not verify_existing:
            log(f"目标文件已存在且大小正确，跳过: {out_path}")
            return True
        log(f"目标文件已存在，校验 SHA256: {out_path}")
        actual = _sha256_file(out_path)
        if actual == sha256:
            log("SHA256 校验通过，跳过下载")
            return True
        log("目标文件 SHA256 不匹配，重新下载")
        os.remove(out_path)

    bounds = []
    base = total_size // chunks
    for i in range(chunks):
        start = i * base
        end = (i + 1) * base - 1 if i < chunks - 1 else total_size - 1
        bounds.append((start, end))
    parts = [os.path.join(part_dir, f"part_{i:02d}") for i in range(chunks)]
    state = {"done": {}}
    for i, (start, end) in enumerate(bounds):
        p = parts[i]
        exp = end - start + 1
        have = os.path.getsize(p) if os.path.exists(p) else 0
        state["done"][i] = min(have, exp)

    threads = []
    errors = []

    def run(i, start, end, part_path):
        try:
            _chunk_worker(i, start, end, total_size, part_path, urls, state, retries)
        except Exception as e:  # noqa: BLE001
            errors.append(e)
            log(f"chunk {i:02d} 失败: {e}")

    log(f"开始下载: {out_path}")
    log(f"大小: {total_size} 字节 ({total_size / 1024 / 1024 / 1024:.2f} GiB), "
        f"分块: {chunks}, 镜像: {len(urls)}")
    for i, ((start, end), part) in enumerate(zip(bounds, parts)):
        t = threading.Thread(target=run, args=(i, start, end, part), daemon=True)
        t.start()
        threads.append(t)

    last_t = time.time()
    last_done = _current_bytes(parts)
    while any(t.is_alive() for t in threads):
        time.sleep(2)
        cur = _current_bytes(parts)
        now = time.time()
        if now - last_t >= 15:
            spd = (cur - last_done) / (now - last_t)
            eta = (total_size - cur) / spd if spd > 0 else float("inf")
            log(f"总进度 {cur}/{total_size} ({cur / total_size * 100:.2f}%), "
                f"速度 {spd / 1024:.1f} KB/s, 剩余约 {eta / 60:.1f} 分钟")
            last_t, last_done = now, cur
    for t in threads:
        t.join()
    if errors:
        raise RuntimeError(f"下载失败: {errors[0]}")

    cur = sum(state["done"].values())
    if cur != total_size:
        raise RuntimeError(f"分块大小合计 {cur} != 期望 {total_size}")
    for p, (start, end) in zip(parts, bounds):
        exp = end - start + 1
        if not os.path.exists(p) or os.path.getsize(p) != exp:
            raise RuntimeError(f"分块不完整: {p}")
    tmp_out = out_path + ".tmp"
    with open(tmp_out, "wb") as fout:
        for p in parts:
            with open(p, "rb") as fin:
                shutil.copyfileobj(fin, fout, length=8 * 1024 * 1024)
    if os.path.getsize(tmp_out) != total_size:
        raise RuntimeError("合并后大小不匹配")
    if sha256:
        log("校验 SHA256 ...")
        actual = _sha256_file(tmp_out)
        if actual != sha256:
            raise RuntimeError(f"SHA256 不匹配: 期望 {sha256}, 实际 {actual}")
        log("SHA256 校验通过")
    os.replace(tmp_out, out_path)
    log(f"下载完成: {out_path}")
    return True


def main():
    ap = argparse.ArgumentParser(description="分块并行下载器")
    ap.add_argument("--url", action="append", required=True, help="下载 URL，可重复")
    ap.add_argument("--out", required=True, help="输出文件")
    ap.add_argument("--size", type=int, required=True, help="文件总字节数")
    ap.add_argument("--sha256", default=None, help="期望 SHA256（可选）")
    ap.add_argument("--chunks", type=int, default=4, help="分块/并发数")
    ap.add_argument("--part-dir", default=None)
    ap.add_argument("--retries", type=int, default=200)
    args = ap.parse_args()
    try:
        download_file(args.url, args.out, args.size, args.sha256, args.chunks,
                      args.part_dir, args.retries)
    except Exception as e:  # noqa: BLE001
        print(f"[错误] {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
