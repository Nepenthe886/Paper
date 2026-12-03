#!/usr/bin/env python3
"""Wall-clock / peak-RSS benchmark harness for the V-JEPA2 C++ CLIs.

The machine under test is CPU-only (no NVIDIA driver), so "GPU memory" is not
available; this tool measures the peak **resident set size** of the process
instead (``/usr/bin/time -v`` -> "Maximum resident set size (kbytes)").

Two modes
---------
run     measure one command::

    python3 tools/bench.py run --label vitl_t16_256 --json results/bench_raw.json \
        -- ./build/vjepa2_encode --weights data/weights/vitl.bin \
           --inputs-from data/golden/enc_vitl_256

matrix  measure a JSON list of jobs (see ``results/bench_matrix.json``)::

    python3 tools/bench.py matrix --file results/bench_matrix.json \
        --json results/bench_raw.json --md results/bench_summary.md

        # filter / dry-run
        python3 tools/bench.py matrix --file results/bench_matrix.json --only vitg -v

Each job may carry ``skip`` (string reason) to be reported as SKIP without
running, plus optional ``meta.tokens`` for a tokens/s column.  Exit code:
0 all executed jobs PASS (SKIPs are allowed), 1 any FAIL/TIMEOUT, 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

TIME_BIN = "/usr/bin/time"


def find_time_bin() -> str | None:
    if os.path.isfile(TIME_BIN) and os.access(TIME_BIN, os.X_OK):
        return TIME_BIN
    return shutil.which("time")


def parse_time_v(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if "Elapsed (wall clock) time" in line:
            val = line.split("):", 1)[-1].strip()
            out["elapsed_str"] = val
            try:
                h, m, s = (val.split(":") + ["0"])[:3] if val.count(":") == 2 else ("0",) + tuple(val.split(":"))
                out["wall_s"] = int(h) * 3600 + int(m) * 60 + float(s)
            except ValueError:
                pass
        elif "User time (seconds):" in line:
            out["user_s"] = float(line.rsplit(":", 1)[-1])
        elif "System time (seconds):" in line:
            out["sys_s"] = float(line.rsplit(":", 1)[-1])
        elif "Maximum resident set size (kbytes):" in line:
            out["maxrss_kb"] = int(line.rsplit(":", 1)[-1])
        elif "Percent of CPU this job got:" in line:
            out["cpu_pct"] = int(line.rsplit(":", 1)[-1].rstrip("%"))
        elif "Exit status:" in line:
            out["exit_status"] = int(line.rsplit(":", 1)[-1])
        elif "Command terminated by signal" in line:
            out["signal"] = line.rsplit(":", 1)[-1].strip()
    return out


def run_one(label: str, cmd: list[str], *, cwd: str, env: dict, timeout_s: float | None,
            log_path: str | None = None) -> dict:
    """Run one command, returning a measurement record."""
    rec = {
        "label": label,
        "cmd": cmd,
        "cwd": cwd,
        "status": "PASS",
    }
    tbin = find_time_bin()
    time_file = None
    if tbin:
        fd, time_file = tempfile.mkstemp(prefix="bench_time_", suffix=".txt")
        os.close(fd)
        full_cmd = [tbin, "-v", "-q", "-o", time_file, "--"] + cmd
    else:
        full_cmd = cmd

    out_file = None
    if log_path:
        os.makedirs(os.path.dirname(os.path.abspath(log_path)) or ".", exist_ok=True)
        out_file = open(log_path, "w", encoding="utf-8")

    t0 = time.perf_counter()
    timed_out = False
    try:
        proc = subprocess.run(
            full_cmd,
            cwd=cwd,
            env=env,
            stdout=out_file if out_file else subprocess.PIPE,
            stderr=subprocess.STDOUT if out_file else subprocess.PIPE,
            timeout=timeout_s,
            text=True,
        )
        rc = proc.returncode
        if not out_file:
            rec["stdout_tail"] = (proc.stdout or "")[-2000:]
    except subprocess.TimeoutExpired:
        timed_out = True
        rc = -9
        rec["status"] = "TIMEOUT"
    finally:
        wall = time.perf_counter() - t0
        if out_file:
            out_file.close()

    rec["wall_py_s"] = round(wall, 3)
    rec["exit_code"] = rc
    if timed_out:
        rec["note"] = f"timeout after {timeout_s:.0f}s"
    elif rc != 0:
        rec["status"] = "FAIL"

    if time_file:
        try:
            with open(time_file, "r", encoding="utf-8", errors="replace") as fh:
                parsed = parse_time_v(fh.read())
        finally:
            try:
                os.remove(time_file)
            except OSError:
                pass
        rec.update(parsed)
        if "wall_s" in parsed:
            rec["wall_s"] = round(parsed["wall_s"], 3)
        else:
            rec["wall_s"] = rec["wall_py_s"]
        if "maxrss_kb" in parsed:
            rec["maxrss_mb"] = round(parsed["maxrss_kb"] / 1024.0, 1)
        # /usr/bin/time reports the wrapped command's exit status
        if parsed.get("exit_status") is not None:
            rec["exit_code"] = parsed["exit_status"]
    else:
        rec["wall_s"] = rec["wall_py_s"]

    if rec.get("meta", {}).get("tokens") and rec.get("wall_s"):
        rec["tokens_per_s"] = round(rec["meta"]["tokens"] / rec["wall_s"], 1)
    return rec


def expand_cmd(cmd, env) -> list[str]:
    if isinstance(cmd, str):
        return shlex.split(os.path.expandvars(cmd))
    return [os.path.expandvars(str(c)) for c in cmd]


def fmt_row(rec: dict) -> str:
    label = rec["label"]
    status = rec["status"]
    wall = f"{rec['wall_s']:.2f}" if isinstance(rec.get("wall_s"), (int, float)) else "-"
    rss = f"{rec['maxrss_mb']:.0f}" if isinstance(rec.get("maxrss_mb"), (int, float)) else "-"
    cpu = str(rec.get("cpu_pct", "-"))
    code = str(rec.get("exit_code", "-"))
    tps = f"{rec['tokens_per_s']:.0f}" if isinstance(rec.get("tokens_per_s"), (int, float)) else "-"
    note = rec.get("note", "")
    if status == "SKIP":
        note = rec.get("skip", "")
    return f"{label:<26} {status:<8} {wall:>9} {rss:>9} {cpu:>6} {tps:>10} {code:>5}  {note}"


def print_table(records: list[dict]) -> None:
    header = (f"{'label':<26} {'status':<8} {'wall_s':>9} {'rss_MB':>9} "
              f"{'cpu_%':>6} {'tok/s':>10} {'exit':>5}  note")
    print("")
    print(header)
    print("-" * len(header))
    for rec in records:
        print(fmt_row(rec))
    print("-" * len(header))


def write_json(records: list[dict], path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                   "host": {"cpu": platform_cpu(), "cpu_count": os.cpu_count()},
                   "records": records}, fh, indent=1)
    print(f"wrote {path}")


def write_md(records: list[dict], path: str, title: str = "bench results") -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    lines = [f"# {title}", "",
             f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}  |  "
             f"host: AMD Ryzen 7 7800X3D (8C/16T), CPU-only, {os.cpu_count()} threads, "
             "peak RSS via `/usr/bin/time -v`", "",
             "| label | status | wall (s) | peak RSS (MB) | CPU % | tokens/s | exit | note |",
             "|---|---|---|---|---|---|---|---|"]
    for rec in records:
        wall = f"{rec['wall_s']:.2f}" if isinstance(rec.get("wall_s"), (int, float)) else "-"
        rss = f"{rec['maxrss_mb']:.0f}" if isinstance(rec.get("maxrss_mb"), (int, float)) else "-"
        cpu = rec.get("cpu_pct", "-")
        tps = f"{rec['tokens_per_s']:.0f}" if isinstance(rec.get("tokens_per_s"), (int, float)) else "-"
        code = rec.get("exit_code", "-")
        note = rec.get("skip", "") if rec["status"] == "SKIP" else rec.get("note", "")
        lines.append(f"| {rec['label']} | {rec['status']} | {wall} | {rss} | {cpu} | {tps} | {code} | {note} |")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"wrote {path}")


def platform_cpu() -> str:
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return "unknown"


def base_env(torchroot: str | None) -> dict:
    env = dict(os.environ)
    if torchroot:
        lib = os.path.join(torchroot, "lib")
        old = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = lib + (":" + old if old else "")
    return env


def cmd_run(args: argparse.Namespace) -> int:
    rec = run_one(args.label, args.command, cwd=args.cwd, env=base_env(args.torchroot),
                  timeout_s=args.timeout, log_path=args.log)
    print_table([rec])
    records = [rec]
    if args.json:
        write_json(records, args.json)
    return 0 if rec["status"] == "PASS" else 1


def cmd_matrix(args: argparse.Namespace) -> int:
    try:
        with open(args.file, "r", encoding="utf-8") as fh:
            spec = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"bench: cannot read matrix {args.file!r}: {exc}", file=sys.stderr)
        return 2
    jobs = spec.get("jobs", [])
    defaults = spec.get("defaults", {}) or {}
    torchroot = args.torchroot or defaults.get("torchroot") or spec.get("torchroot")
    env = base_env(torchroot)
    for k, v in (defaults.get("env") or {}).items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = os.path.expandvars(str(v))
    cwd = args.cwd or defaults.get("cwd") or os.getcwd()
    default_timeout = args.timeout if args.timeout is not None else defaults.get("timeout_s")

    if args.only:
        try:
            pat = re.compile(args.only)
        except re.error as exc:
            print(f"bench: bad --only regex: {exc}", file=sys.stderr)
            return 2
        jobs = [j for j in jobs if pat.search(j.get("label", ""))]

    records = []
    for job in jobs:
        label = job.get("label", "?")
        meta = job.get("meta") or {}
        if "skip" in job:
            rec = {"label": label, "status": "SKIP", "skip": str(job["skip"]),
                   "meta": meta}
            records.append(rec)
            print(f"{label:<26} SKIP ({rec['skip']})")
            continue
        cmd = expand_cmd(job.get("cmd", []), env)
        if not cmd:
            print(f"{label:<26} SKIP (no cmd)")
            records.append({"label": label, "status": "SKIP", "skip": "no cmd", "meta": meta})
            continue
        timeout = job.get("timeout_s", default_timeout)
        job_cwd = os.path.expandvars(job.get("cwd", cwd))
        log = job.get("log")
        print(f"[bench] {label}: {shlex.join(cmd)}", flush=True)
        rec = run_one(label, cmd, cwd=job_cwd, env=env, timeout_s=timeout, log_path=log)
        rec["meta"] = meta
        if meta.get("tokens") and rec.get("wall_s"):
            rec["tokens_per_s"] = round(meta["tokens"] / rec["wall_s"], 1)
        records.append(rec)
        print(f"[bench] {label}: {rec['status']} wall={rec.get('wall_s')}s "
              f"rss={rec.get('maxrss_mb')}MB exit={rec.get('exit_code')}", flush=True)

    print_table(records)
    if args.json:
        write_json(records, args.json)
    if args.md:
        write_md(records, args.md, title=spec.get("title", "V-JEPA2 C++ bench"))
    n_fail = sum(1 for r in records if r["status"] in ("FAIL", "TIMEOUT"))
    n_skip = sum(1 for r in records if r["status"] == "SKIP")
    print(f"\n{len(records)} job(s): {len(records) - n_fail - n_skip} PASS, "
          f"{n_fail} FAIL/TIMEOUT, {n_skip} SKIP")
    return 0 if n_fail == 0 else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--torchroot", default=os.environ.get("TORCHROOT"),
                    help="LibTorch dir; its lib/ is prepended to LD_LIBRARY_PATH")
    sub = ap.add_subparsers(dest="mode", required=True)

    r = sub.add_parser("run", help="measure one command")
    r.add_argument("--label", required=True)
    r.add_argument("--json", default=None)
    r.add_argument("--log", default=None, help="tee combined stdout/stderr to this file")
    r.add_argument("--cwd", default=os.getcwd())
    r.add_argument("--timeout", type=float, default=None)
    r.add_argument("command", nargs=argparse.REMAINDER,
                   help="command to run (everything after --)")

    m = sub.add_parser("matrix", help="measure a JSON matrix of jobs")
    m.add_argument("--file", required=True)
    m.add_argument("--json", default=None)
    m.add_argument("--md", default=None)
    m.add_argument("--only", default="", help="regex filter on label")
    m.add_argument("--cwd", default=None)
    m.add_argument("--timeout", type=float, default=None)

    args = ap.parse_args(argv)
    if args.mode == "run":
        # argparse.REMAINDER keeps a leading '--'; strip it (also strip a bare
        # leading executable separator if the user wrote "-- cmd ...").
        if args.command and args.command[0] == "--":
            args.command = args.command[1:]
        if not args.command:
            print("bench: no command given (use: -- <cmd...>)", file=sys.stderr)
            return 2
        return cmd_run(args)
    return cmd_matrix(args)


if __name__ == "__main__":
    sys.exit(main())
