#!/usr/bin/env python3
"""Independent verification of C++ V-JEPA2 outputs against PyTorch goldens.

This tool deliberately does NOT reuse the C++ ``--compare`` logic.  It reads the
raw tensors that the C++ binary wrote with ``--dump DIR`` (format
``vjepa2-golden-v1``) and the reference tensors of a golden set
(``data/golden/<run>``, same container format), and recomputes the comparison in
NumPy float64:

    max|delta| = max(|cpp - ref|)          (element-wise, float64)
    cos       = <cpp, ref> / (||cpp|| * ||ref||)   (flattened, float64)

It additionally checks that the tensor *shape is exactly identical* (no
broadcasting, no reshaping) and that no NaN/Inf values are present.

Exit codes (same convention as the C++ CLIs):
    0  every compared tensor passes the threshold
    2  at least one tensor fails (shape mismatch / above threshold / missing)
    1  usage or I/O error

Examples
--------
# 1) run the C++ binary first, dumping its outputs
LD_LIBRARY_PATH=$TORCHROOT/lib ./build/vjepa2_encode \
    --weights data/weights/vitl.bin --inputs-from data/golden/enc_vitl_256 \
    --dump data/out/enc_vitl_256 --dump-layers

# 2) independently re-check the dump
python3 tools/check_dump.py --golden data/golden/enc_vitl_256 \
    --dump data/out/enc_vitl_256 --json results/audit/enc_vitl_256.json

# bf16 goldens: thresholds are chosen from index.json meta.dtype automatically
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys

import numpy as np


# --------------------------------------------------------------------------- #
# I/O helpers
# --------------------------------------------------------------------------- #

class CheckError(Exception):
    """Fatal usage / IO error (exit code 1)."""


def load_index(directory: str, what: str) -> dict:
    path = os.path.join(directory, "index.json")
    if not os.path.isfile(path):
        raise CheckError(f"{what}: index.json not found in {directory!r}")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            idx = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise CheckError(f"{what}: cannot parse {path!r}: {exc}") from exc
    if not isinstance(idx, dict) or "tensors" not in idx:
        raise CheckError(f"{what}: {path!r} has no 'tensors' mapping")
    return idx


_DTYPE_MAP = {
    "float64": np.float64,
    "float32": np.float32,
    "float16": np.float16,
    "int64": np.int64,
    "int32": np.int32,
    "bool": np.bool_,
}


def load_tensor(directory: str, entry: dict, what: str) -> np.ndarray:
    fname = entry.get("file")
    shape = entry.get("shape")
    dtype = entry.get("dtype", "float32")
    if fname is None or shape is None:
        raise CheckError(f"{what}: tensor entry lacks 'file' or 'shape': {entry!r}")
    np_dtype = _DTYPE_MAP.get(dtype)
    if np_dtype is None:
        raise CheckError(f"{what}: unsupported dtype {dtype!r} for {fname!r}")
    path = os.path.join(directory, fname)
    if not os.path.isfile(path):
        raise CheckError(f"{what}: tensor file {path!r} is missing")
    count = int(np.prod(shape, dtype=np.int64)) if len(shape) else 1
    expected_bytes = count * np.dtype(np_dtype).itemsize
    actual_bytes = os.path.getsize(path)
    if actual_bytes < expected_bytes:
        raise CheckError(
            f"{what}: {path!r} has {actual_bytes} bytes, expected >= {expected_bytes} "
            f"for shape {shape} dtype {dtype}"
        )
    arr = np.fromfile(path, dtype=np_dtype, count=count)
    if arr.size != count:
        raise CheckError(f"{what}: short read from {path!r}")
    return arr.reshape(shape)


# --------------------------------------------------------------------------- #
# Numeric comparison (float64)
# --------------------------------------------------------------------------- #

def compare_arrays(ref: np.ndarray, got: np.ndarray) -> dict:
    """Return float64 metrics.  Shapes must match exactly (caller checks)."""
    a = np.asarray(ref, dtype=np.float64).ravel()
    b = np.asarray(got, dtype=np.float64).ravel()
    diff = b - a
    max_abs = float(np.max(np.abs(diff))) if diff.size else 0.0
    mean_abs = float(np.mean(np.abs(diff))) if diff.size else 0.0
    l2 = float(np.sqrt(np.sum(diff * diff))) if diff.size else 0.0
    na = float(np.sqrt(np.sum(a * a)))
    nb = float(np.sqrt(np.sum(b * b)))
    if na == 0.0 and nb == 0.0:
        cos = 1.0
    elif na == 0.0 or nb == 0.0:
        cos = 0.0
    else:
        cos = float(np.dot(a, b) / (na * nb))
        # clamp tiny numerical overshoot, keep full precision elsewhere
        if cos > 1.0 and cos - 1.0 < 1e-12:
            cos = 1.0
        if cos < -1.0 and -1.0 - cos < 1e-12:
            cos = -1.0
    return {
        "max_abs": max_abs,
        "mean_abs": mean_abs,
        "rel_l2": l2 / na if na > 0.0 else (0.0 if l2 == 0.0 else math.inf),
        "cos": cos,
        "ref_norm": na,
        "got_norm": nb,
    }


def default_thresholds(golden_index: dict) -> tuple[float, float]:
    meta = golden_index.get("meta", {}) or {}
    dtype = str(meta.get("dtype", "fp32")).lower()
    if dtype in ("bf16", "bfloat16"):
        return 1e-2, 0.999
    return 1e-5, 0.99999


# --------------------------------------------------------------------------- #
# Main check
# --------------------------------------------------------------------------- #

def run_check(args: argparse.Namespace) -> int:
    golden_dir = args.golden
    dump_dir = args.dump
    if not os.path.isdir(golden_dir):
        raise CheckError(f"golden directory {golden_dir!r} does not exist")
    if not os.path.isdir(dump_dir):
        raise CheckError(f"dump directory {dump_dir!r} does not exist")

    golden = load_index(golden_dir, "golden")
    dump = load_index(dump_dir, "dump")

    g_meta = golden.get("meta", {}) or {}
    d_meta = dump.get("meta", {}) or {}
    atol, min_cos = default_thresholds(golden)
    if args.atol is not None:
        atol = args.atol
    if args.min_cos is not None:
        min_cos = args.min_cos

    g_tensors = golden["tensors"]
    d_tensors = dump["tensors"]

    names = list(g_tensors.keys())
    if args.tensor:
        wanted = [n.strip() for n in args.tensor.split(",") if n.strip()]
        missing = [n for n in wanted if n not in g_tensors]
        if missing:
            raise CheckError(
                f"requested tensor(s) not present in golden index: {missing}; "
                f"available: {names}"
            )
        names = wanted
    if not names:
        raise CheckError("golden index contains no tensors to compare")

    rows = []
    for name in names:
        row = {"name": name, "golden_shape": list(g_tensors[name]["shape"])}
        try:
            ref = load_tensor(golden_dir, g_tensors[name], "golden")
        except CheckError as exc:
            row.update(status="ERROR", detail=str(exc))
            rows.append(row)
            continue
        if name not in d_tensors:
            row.update(status="FAIL", detail="missing in C++ dump")
            rows.append(row)
            continue
        try:
            got = load_tensor(dump_dir, d_tensors[name], "dump")
        except CheckError as exc:
            row.update(status="ERROR", detail=str(exc))
            rows.append(row)
            continue

        row["cpp_shape"] = list(got.shape)
        # Exact shape equality: no broadcasting, no implicit squeeze.
        if tuple(ref.shape) != tuple(got.shape):
            row.update(
                status="FAIL",
                detail=f"shape mismatch golden={list(ref.shape)} cpp={list(got.shape)}",
            )
            rows.append(row)
            continue
        finite_ref = bool(np.all(np.isfinite(ref)))
        finite_got = bool(np.all(np.isfinite(got)))
        if not finite_ref or not finite_got:
            row.update(
                status="FAIL",
                detail=f"non-finite values (golden_finite={finite_ref}, cpp_finite={finite_got})",
            )
            rows.append(row)
            continue
        if ref.size == 0:
            row.update(status="FAIL", detail="empty tensor")
            rows.append(row)
            continue

        m = compare_arrays(ref, got)
        ok = m["max_abs"] <= atol and m["cos"] >= min_cos
        row.update(m)
        row["ok"] = ok
        row["status"] = "OK" if ok else "FAIL"
        rows.append(row)

    # Extra tensors in the dump are informational only: C++ may dump more than
    # the golden contains (e.g. with --dump-layers when the golden has out only).
    extra = [n for n in d_tensors if n not in g_tensors]

    # ---------------- report ---------------- #
    kind = g_meta.get("kind", "?")
    weights = g_meta.get("weights", "?")
    dtype = str(g_meta.get("dtype", "fp32"))
    print(f"golden : {golden_dir}")
    print(f"dump   : {dump_dir}")
    print(f"kind={kind} weights={weights} dtype={dtype} "
          f"atol={atol:.3e} min_cos={min_cos:.8f}")
    if g_meta.get("argv"):
        argv = str(g_meta["argv"])
        print(f"golden_argv: {argv[:160]}")
    print()
    header = (f"{'tensor':<26} {'shape':<24} {'max|d|':>11} {'mean|d|':>11} "
              f"{'rel_l2':>11} {'cos':>13}  status")
    print(header)
    print("-" * len(header))
    n_ok = n_fail = n_err = 0
    for r in rows:
        if r["status"] == "OK":
            n_ok += 1
        elif r["status"] == "FAIL":
            n_fail += 1
        else:
            n_err += 1
        shape = r.get("cpp_shape", r["golden_shape"])
        shape_s = "x".join(str(x) for x in shape)
        if r["status"] in ("OK", "FAIL") and "max_abs" in r:
            print(f"{r['name']:<26} {shape_s:<24} {r['max_abs']:>11.3e} "
                  f"{r['mean_abs']:>11.3e} {r['rel_l2']:>11.3e} {r['cos']:>13.9f}  "
                  f"{r['status']}")
        else:
            print(f"{r['name']:<26} {shape_s:<24} {'-':>11} {'-':>11} {'-':>11} "
                  f"{'-':>13}  {r['status']} ({r.get('detail', '')})")
    print("-" * len(header))
    worst = max((r.get("max_abs", -1.0) for r in rows), default=-1.0)
    worst_cos = min((r.get("cos", 1.0) for r in rows), default=1.0)
    print(f"checked {len(rows)} tensor(s): {n_ok} OK, {n_fail} FAIL, {n_err} ERROR; "
          f"worst max|d|={worst:.3e} worst cos={worst_cos:.12f}")
    if extra:
        print(f"note: {len(extra)} extra tensor(s) in dump not in golden: "
              f"{extra[:10]}{' ...' if len(extra) > 10 else ''}")

    if args.json:
        os.makedirs(os.path.dirname(os.path.abspath(args.json)) or ".", exist_ok=True)
        payload = {
            "golden": golden_dir,
            "dump": dump_dir,
            "kind": kind,
            "weights": weights,
            "dtype": dtype,
            "atol": atol,
            "min_cos": min_cos,
            "ok": n_fail == 0 and n_err == 0,
            "tensors_checked": len(rows),
            "extra_in_dump": extra,
            "rows": rows,
        }
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=1, sort_keys=True)
        print(f"wrote {args.json}")

    if n_err:
        return 1
    return 0 if n_fail == 0 else 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Independent NumPy float64 re-check of C++ --dump vs PyTorch golden.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("Examples")[-1],
    )
    ap.add_argument("--golden", required=True, help="golden run directory (index.json)")
    ap.add_argument("--dump", required=True, help="C++ --dump output directory")
    ap.add_argument("--tensor", default="", help="comma separated tensor names to check (default: all in golden)")
    ap.add_argument("--atol", type=float, default=None, help="max|delta| threshold (default: by meta.dtype)")
    ap.add_argument("--min-cos", type=float, default=None, help="minimum cosine similarity")
    ap.add_argument("--json", default=None, help="write full results as JSON to this path")
    ap.add_argument("--quiet", action="store_true", help="only print failures and the summary")
    args = ap.parse_args(argv)

    try:
        return run_check(args)
    except CheckError as exc:
        print(f"check_dump: ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
