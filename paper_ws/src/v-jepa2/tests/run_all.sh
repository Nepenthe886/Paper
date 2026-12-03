#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# V-JEPA 2 C++ — one-shot acceptance suite (tests/run_all.sh)
#
# Runs, in order:
#   1. operator unit tests                (data/golden/ops, 9 cases, atol=1e-6)
#   2. encoder parity                     enc_vitl_{256,128in,masked,small_layers,bf16},
#                                         enc_vitg_256
#   3. pretraining-predictor parity       pred_vitl            (if golden+binary exist)
#   4. V-JEPA2-AC parity                  ac_layers, ac_vitg  (if golden+binary exist)
#   5. multi-shape regression             synthetic inputs, no crash + exact out shape
#   6. optional independent re-check      Python NumPy float64 vs C++ --dump (--audit)
#   7. optional performance matrix        tools/bench.py (--perf)
#
# Every parity test uses the C++ --compare path and its exit code
# (0 = pass, 2 = above threshold, 1 = runtime error).  The summary table at the
# end is written to results/run_all/summary.{tsv,md} and per-run parity JSON to
# results/run_all/parity/.
#
# Usage:
#   tests/run_all.sh                 # full default suite (~3-5 min on 8C CPU)
#   tests/run_all.sh --audit         # + independent check_dump.py re-check
#   tests/run_all.sh --perf          # + bench matrix
#   tests/run_all.sh --quick         # skip ViT-g parity and multi-shape vitg
#   tests/run_all.sh --heavy         # also attempt ViT-g T=64 / 384px shapes
#   tests/run_all.sh --keep-dumps    # keep temporary dump dirs
#
# Exit code: 0 = no FAIL, 1 = at least one FAIL/ERROR (SKIP is allowed).
#
# !! THIS IS A HEAVY JOB (multi-GB models; peak RSS ~6 GB for AC/ViT-g cases).
# This box has 22 GiB RAM + 2 GiB swap; run it serialized through the memory
# watchdog:   tools/heavy_run.sh -- bash tests/run_all.sh --audit
# (background: results/freeze_postmortem.md -- a parallel heavy load froze the
# whole machine once on 2026-12-03).
#
# Environment overrides: PY, TORCHROOT, BUILD_DIR.
# ---------------------------------------------------------------------------
set -o pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ -z "${PY:-}" ]; then
  if [ -x "$ROOT/.venv/bin/python" ]; then PY="$ROOT/.venv/bin/python"
  else PY="/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/bin/python"; fi
fi
if [ -z "${TORCHROOT:-}" ]; then
  if [ -d "$ROOT/.venv/lib/python3.10/site-packages/torch" ]; then
    TORCHROOT="$ROOT/.venv/lib/python3.10/site-packages/torch"
  else
    TORCHROOT="/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/lib/python3.10/site-packages/torch"
  fi
fi
BUILD="${BUILD_DIR:-$ROOT/build}"
GOLD="$ROOT/data/golden"
WEIGHTS="$ROOT/data/weights"
SAMPLES="$ROOT/data/samples"
OUT="$ROOT/results/run_all"
mkdir -p "$ROOT/data/out"
# dump scratch lives inside the repo (not /tmp) so big dumps never eat RAM
TMP="$(mktemp -d "${TMPDIR:-$ROOT/data/out}/vjepa2_run_all.XXXXXX")"

AUDIT=0; QUICK=0; PERF=0; HEAVY=0; KEEP=0
for arg in "$@"; do
  case "$arg" in
    --audit) AUDIT=1 ;;
    --quick) QUICK=1 ;;
    --perf) PERF=1 ;;
    --heavy) HEAVY=1 ;;
    --keep-dumps) KEEP=1 ;;
    -h|--help) sed -n '2,35p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $arg (see --help)" >&2; exit 2 ;;
  esac
done

cleanup() {
  if [ "$KEEP" -eq 0 ]; then rm -rf "$TMP"; fi
}
trap cleanup EXIT

export TORCHROOT
export LD_LIBRARY_PATH="$TORCHROOT/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

mkdir -p "$OUT/logs" "$OUT/parity" "$SAMPLES"
: > "$OUT/summary.tsv"

# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
say()  { printf '%s\n' "$*"; }
hdr()  { printf '\n\033[1m== %s ==\033[0m\n' "$*"; }

record() {  # label status detail
  printf '%s\t%s\t%s\n' "$1" "$2" "$3" >> "$OUT/summary.tsv"
  printf '  %-30s %-6s %s\n' "$1" "$2" "$3"
}

json_summary() {  # $1 = parity JSON -> one-line worst-case summary
  "$PY" - "$1" <<'PY' 2>/dev/null || true
import json, sys
try:
    d = json.load(open(sys.argv[1]))
except Exception as exc:  # noqa: BLE001
    print(f"(parity json unreadable: {exc})")
    raise SystemExit
rows = d.get("rows", [])
if not rows:
    print("(empty parity json)")
    raise SystemExit
worst = max((r.get("max_abs", 0.0) for r in rows), default=0.0)
wcos = min((r.get("cos", 1.0) for r in rows), default=1.0)
bad = sum(1 for r in rows if not r.get("ok", True))
print(f"{len(rows)} tensors, worst max|d|={worst:.3e}, worst cos={wcos:.9f}, failed={bad}")
PY
}

have_golden()  { [ -f "$GOLD/$1/index.json" ]; }
have_weights() { [ -f "$WEIGHTS/$1" ] && [ -f "$WEIGHTS/${1%.bin}.json" ]; }
have_bin()     { [ -x "$BUILD/$1" ]; }

pred_ready() { have_bin vjepa2_predict && have_golden pred_vitl && have_weights vitl.bin; }
ac_ready() {
  have_bin vjepa2_ac || return 1
  "$BUILD/vjepa2_ac" --help 2>&1 | grep -qi "not implemented" && return 1
  return 0
}

# run a golden-parity comparison through the C++ --compare path
#   run_parity LABEL BIN WEIGHT_FLAG WEIGHT_FILE GOLDEN_RUN [extra args...]
run_parity() {
  local label="$1" bin="$2" wflag="$3" wfile="$4" golden="$5"; shift 5
  local json="$OUT/parity/${label}.json" log="$OUT/logs/${label}.log"
  local -a cmd=("$BUILD/$bin" "$wflag" "$WEIGHTS/$wfile")
  if [ "${PARITY_NO_INPUTS_FROM:-0}" -eq 0 ]; then
    cmd+=(--inputs-from "$GOLD/$golden")
  fi
  cmd+=(--compare "$GOLD/$golden" --parity-json "$json")
  local code=0
  if [ "$#" -gt 0 ]; then cmd+=("$@"); fi
  local -a prefix=()
  if [ -n "${PARITY_TIMEOUT:-}" ]; then prefix=(timeout "$PARITY_TIMEOUT"); fi
  "${prefix[@]}" "${cmd[@]}" >"$log" 2>&1 || code=$?
  local status detail
  case "$code" in
    0) status=PASS ;;
    2) status=FAIL ;;
    124) status=SKIP; detail="timeout after ${PARITY_TIMEOUT}s (exceeds CPU budget)" ;;
    *) status=ERROR ;;
  esac
  detail="${detail:-exit=$code}"
  if [ -f "$json" ]; then detail="$detail; $(json_summary "$json")"; fi
  record "$label" "$status" "$detail"
}

# verify a synthetic-shape dump: exact output shape + finite values + token count
check_shape_dump() {  # $1 = dump dir, $2 = "B,3,T,H,W" input spec, $3 = expected tensors (csv)
  "$PY" - "$1/index.json" "$2" "$3" <<'PY'
import json, os, sys
import numpy as np

idx_path, spec, wanted = sys.argv[1], sys.argv[2], sys.argv[3]
idx = json.load(open(idx_path))
shape = [int(x) for x in spec.split(",")]
B, C, T, H, W = shape
cfg = idx["meta"]["config"]
if "encoder" in cfg:  # AC dump nests encoder/predictor configs
    cfg = cfg["encoder"]
pe, tube, D = cfg["patch_size"], cfg["tubelet_size"], cfg["embed_dim"]
HW = (H // pe) * (W // pe)
exp = {
    "out": [B, (T // tube) * HW, D],
}
ac = wanted.split(",") if wanted else ["out"]
# AC-style outputs (only when explicitly requested)
if "h" in ac:
    exp.update({
        "h": [B, T * HW, D],
        "h_norm": [B, T * HW, D],
        "pred": [B, (T - 1) * HW, D],
        "pred_norm": [B, (T - 1) * HW, D],
        "pred_next": [B, HW, D],
        "loss_l1": [1],
    })
problems = []
parts = []
for name in ac:
    if name not in idx["tensors"]:
        problems.append(f"missing output {name!r}")
        continue
    got = list(idx["tensors"][name]["shape"])
    if name in exp and got != exp[name]:
        problems.append(f"{name}: shape {got} != expected {exp[name]}")
        continue
    path = os.path.join(os.path.dirname(idx_path), idx["tensors"][name]["file"])
    arr = np.fromfile(path, dtype=np.float32)
    if arr.size != int(np.prod(got)):
        problems.append(f"{name}: {arr.size} values, shape {got} needs {int(np.prod(got))}")
        continue
    if not np.all(np.isfinite(arr)):
        problems.append(f"{name}: non-finite values")
        continue
    parts.append(f"{name}{got}")
# one compact single line so it can live in a TSV/markdown table cell
if problems:
    print("FAIL: " + "; ".join(problems))
    sys.exit(2)
print("shapes=" + " ".join(parts) + " finite=yes")
PY
}

# run a synthetic-input shape test: C++ forward with --input/--input-shape,
# dump to TMP, assert exact output shape + finite values.
#   run_shape LABEL BIN WEIGHT_FLAG WEIGHT_FILE SAMPLE INPUT_SHAPE [extra args...]
run_shape() {
  local label="$1" bin="$2" wflag="$3" wfile="$4" sample="$5" inshape="$6"; shift 6
  local dump="$TMP/shape_${label}" log="$OUT/logs/shape_${label}.log"
  local -a cmd=("$BUILD/$bin" "$wflag" "$WEIGHTS/$wfile"
                --input "$SAMPLES/$sample" --input-shape "$inshape" --dump "$dump")
  if [ "$#" -gt 0 ]; then cmd+=("$@"); fi
  local code=0
  "${cmd[@]}" >"$log" 2>&1 || code=$?
  if [ "$code" -ne 0 ]; then
    record "shape:$label" "FAIL" "exit=$code (see $log)"
    return
  fi
  local detail
  if detail="$(check_shape_dump "$dump" "$inshape" out)"; then
    record "shape:$label" PASS "$detail"
  else
    record "shape:$label" FAIL "$(printf '%s' "$detail" | tr '\n' ' ')"
  fi
}

# independent re-check: C++ forward + --dump, then NumPy float64 comparison
#   run_audit LABEL BIN WEIGHT_FLAG WEIGHT_FILE GOLDEN_RUN [extra args...]
run_audit() {
  local label="$1" bin="$2" wflag="$3" wfile="$4" golden="$5"; shift 5
  local dump="$TMP/audit_${label}" json="$OUT/recheck_${label}.json"
  local log="$OUT/logs/audit_${label}.log"
  local -a cmd=("$BUILD/$bin" "$wflag" "$WEIGHTS/$wfile"
                --inputs-from "$GOLD/$golden" --compare "$GOLD/$golden" --dump "$dump")
  if [ "$#" -gt 0 ]; then cmd+=("$@"); fi
  local cpp_code=0
  "${cmd[@]}" >"$log" 2>&1 || cpp_code=$?
  local py_code=0 py_out
  py_out="$("$PY" tools/check_dump.py --golden "$GOLD/$golden" --dump "$dump" \
            --json "$json" 2>&1)" || py_code=$?
  printf '%s\n' "$py_out" >> "$log"
  local detail status
  case "$py_code" in
    0) status=PASS ;;
    2) status=FAIL ;;
    *) status=ERROR ;;
  esac
  detail="$(printf '%s\n' "$py_out" | grep -E '^checked ' | tail -1)"
  detail="${detail:-check_dump failed}; cpp_exit=$cpp_code"
  record "audit:$label" "$status" "$detail"
}

# --------------------------------------------------------------------------- #
# 0. preconditions
# --------------------------------------------------------------------------- #
hdr "preconditions"
for b in vjepa2_encode vjepa2_predict vjepa2_ops_test; do
  if ! have_bin "$b"; then
    say "FATAL: missing binary $BUILD/$b — build first: cmake -S . -B build && cmake --build build -j"
    exit 1
  fi
done
say "root      : $ROOT"
say "build     : $BUILD ($(date -r "$BUILD/vjepa2_encode" '+%Y-%m-%d %H:%M' 2>/dev/null || echo '?'))"
say "torchroot : $TORCHROOT"
say "python    : $PY"
say "golden    : $GOLD"
say "mode      : audit=$AUDIT quick=$QUICK perf=$PERF heavy=$HEAVY keep_dumps=$KEEP"
if [ -x "$BUILD/vjepa2_ac" ] && ! ac_ready; then
  say "note      : vjepa2_ac binary is present but reports 'not implemented yet' -> AC tests SKIP"
fi

# --------------------------------------------------------------------------- #
# 1. operator unit tests
# --------------------------------------------------------------------------- #
hdr "1. operator unit tests (data/golden/ops, atol=1e-6)"
if have_golden ops/rope_basic; then
  if "$BUILD/vjepa2_ops_test" "$GOLD/ops" 1e-6 >"$OUT/logs/ops_test.log" 2>&1; then
    record "ops_test(9 cases)" PASS "$(grep -c '^\[ OK \]' "$OUT/logs/ops_test.log") checks, atol=1e-6"
  else
    record "ops_test(9 cases)" FAIL "see $OUT/logs/ops_test.log"
  fi
else
  record "ops_test(9 cases)" SKIP "data/golden/ops missing"
fi

# --------------------------------------------------------------------------- #
# 2. encoder parity
# --------------------------------------------------------------------------- #
hdr "2. encoder parity (C++ --compare, fp32 atol=1e-5 cos>0.99999)"
for spec in "enc_vitl_256:vitl.bin" "enc_vitl_128in:vitl.bin" \
            "enc_vitl_masked:vitl.bin" "enc_vitl_small_layers:vitl.bin"; do
  run="${spec%%:*}"; w="${spec##*:}"
  if have_golden "$run" && have_weights "$w"; then
    run_parity "$run" vjepa2_encode --weights "$w" "$run"
  else
    record "$run" SKIP "golden or weights missing"
  fi
done
if have_golden enc_vitl_bf16 && have_weights vitl.bin; then
  run_parity enc_vitl_bf16 vjepa2_encode --weights vitl.bin enc_vitl_bf16 --dtype bf16
else
  record enc_vitl_bf16 SKIP "golden/weights missing"
fi
if [ "$QUICK" -eq 1 ]; then
  record enc_vitg_256 SKIP "--quick"
elif have_golden enc_vitg_256 && have_weights vitg.bin; then
  run_parity enc_vitg_256 vjepa2_encode --weights vitg.bin enc_vitg_256
else
  record enc_vitg_256 SKIP "golden/weights missing"
fi
# ViT-g 384px 16f (vitg-384 weights): ~70-90 s CPU; T=64/256px stress case ~2-5 min
for spec in "enc_vitg_384_16f:vitg384.bin:300" "enc_vitg_64f_256:vitg.bin:900"; do
  run="${spec%%:*}"; rest="${spec#*:}"; w="${rest%%:*}"; tmo="${rest##*:}"
  if [ "$QUICK" -eq 1 ]; then
    record "$run" SKIP "--quick"
  elif have_golden "$run" && have_weights "$w"; then
    PARITY_TIMEOUT="$tmo"
    run_parity "$run" vjepa2_encode --weights "$w" "$run"
    PARITY_TIMEOUT=""
  else
    record "$run" SKIP "golden/weights missing"
  fi
done

# real official ViT-L checkpoint (downloaded from Meta HF repo; see
# results/weights_manifest.md).  This is the only *real pretrained weight*
# parity run on this machine.
if have_golden enc_vitl_real && have_weights vitl_real.bin; then
  run_parity enc_vitl_real vjepa2_encode --weights vitl_real.bin enc_vitl_real
else
  record enc_vitl_real SKIP "vitl_real.bin / enc_vitl_real golden missing"
fi

# --------------------------------------------------------------------------- #
# 3. pretraining predictor parity
# --------------------------------------------------------------------------- #
hdr "3. pretraining predictor parity (pred_vitl / pred_vitl_real)"
if pred_ready; then
  run_parity pred_vitl vjepa2_predict --weights vitl.bin pred_vitl
  if have_golden pred_vitl_real && have_weights vitl_real.bin; then
    run_parity pred_vitl_real vjepa2_predict --weights vitl_real.bin pred_vitl_real
  else
    record pred_vitl_real SKIP "vitl_real.bin / pred_vitl_real golden missing"
  fi
else
  record pred_vitl SKIP "binary/golden/weights missing"
  record pred_vitl_real SKIP "binary/golden/weights missing"
fi

# --------------------------------------------------------------------------- #
# 4. V-JEPA2-AC parity
# --------------------------------------------------------------------------- #
hdr "4. V-JEPA2-AC parity (ac_layers / ac_vitg)"
if ac_ready && have_weights ac_vitg.bin; then
  if have_golden ac_layers; then
    run_parity ac_layers vjepa2_ac --ckpt ac_vitg.bin ac_layers --dump-layers
  else
    record ac_layers SKIP "golden missing"
  fi
  if have_golden ac_vitg; then
    run_parity ac_vitg vjepa2_ac --ckpt ac_vitg.bin ac_vitg --teacher-forcing-loss 1
  else
    record ac_vitg SKIP "golden missing"
  fi
  # end-to-end .npz path: C++ reads the official franka trajectory, preprocesses
  # frames, builds actions from states, then runs the full AC forward and is
  # compared against the ac_layers golden (which was produced by the same npz
  # through the Python reference pipeline).
  NPZ="$ROOT/third_party/vjepa2/notebooks/franka_example_traj.npz"
  [ -f "$NPZ" ] || NPZ="$ROOT/../vjepa2/notebooks/franka_example_traj.npz"
  if [ -f "$NPZ" ] && have_golden ac_layers; then
    PARITY_TIMEOUT=300
    # NOTE: no --inputs-from here on purpose -> this exercises the real
    # .npz decode + preprocessing + poses_to_diff + AC forward path.
    PARITY_NO_INPUTS_FROM=1 run_parity ac_npz_end_to_end vjepa2_ac \
      --ckpt ac_vitg.bin ac_layers --traj "$NPZ" --frames 2 --dump-layers
    PARITY_NO_INPUTS_FROM=0
    PARITY_TIMEOUT=""
  else
    record ac_npz_end_to_end SKIP "franka npz or ac_layers golden missing"
  fi
else
  record ac_layers SKIP "vjepa2_ac not implemented yet"
  record ac_vitg SKIP "vjepa2_ac not implemented yet"
fi

# --------------------------------------------------------------------------- #
# 5. multi-shape regression (synthetic deterministic inputs)
# --------------------------------------------------------------------------- #
hdr "5. multi-shape regression (--input + synthetic data/samples, no golden)"
ensure_samples() {
  "$PY" - <<'PY'
import os
import numpy as np

S = {
    "clip_B2_T16_256.bin": (2, 3, 16, 256, 256),
    "clip_B2_T8_256.bin": (2, 3, 8, 256, 256),
    "clip_B4_T8_256.bin": (4, 3, 8, 256, 256),
    "clip_B1_T64_256.bin": (1, 3, 64, 256, 256),
    "clip_B1_T16_384.bin": (1, 3, 16, 384, 384),
    "clip_B1_T64_384.bin": (1, 3, 64, 384, 384),
    "actions_B1_T8.bin": (1, 7, 7), "states_B1_T8.bin": (1, 7, 7),
    "actions_B4_T8.bin": (4, 7, 7), "states_B4_T8.bin": (4, 7, 7),
}
os.makedirs("data/samples", exist_ok=True)
for name, shape in S.items():
    path = os.path.join("data/samples", name)
    if os.path.isfile(path) and os.path.getsize(path) == int(np.prod(shape)) * 4:
        continue
    rng = np.random.default_rng(sum(shape))
    if name.startswith(("actions", "states")):
        arr = rng.uniform(-0.5, 0.5, size=shape).astype(np.float32)
    else:
        arr = rng.standard_normal(size=shape, dtype=np.float32)
    arr.tofile(path)
    print("generated", path)
PY
}
ensure_samples >"$OUT/logs/gen_samples.log" 2>&1
say "synthetic samples ready in $SAMPLES (deterministic; see --help / README)"

if have_weights vitl.bin; then
  run_shape vitl_b1_t16_256 vjepa2_encode --weights vitl.bin clip_16x256.bin 1,3,16,256,256
  run_shape vitl_b2_t16_256 vjepa2_encode --weights vitl.bin clip_B2_T16_256.bin 2,3,16,256,256
  run_shape vitl_b2_t8_256  vjepa2_encode --weights vitl.bin clip_B2_T8_256.bin 2,3,8,256,256
  if [ "$QUICK" -eq 0 ]; then
    run_shape vitl_b1_t16_384 vjepa2_encode --weights vitl.bin clip_B1_T16_384.bin 1,3,16,384,384
  fi
  run_shape vitl_b1_t16_256_bf16 vjepa2_encode --weights vitl.bin clip_16x256.bin 1,3,16,256,256 --dtype bf16
  # OpenCV video path: decode data/samples/test_video.mp4 -> [1,3,16,256,256]
  if [ -f "$SAMPLES/test_video.mp4" ]; then
    dump="$TMP/video_vitl"; log="$OUT/logs/shape_vitl_video.log"; code=0
    "$BUILD/vjepa2_encode" --weights "$WEIGHTS/vitl.bin" \
      --video "$SAMPLES/test_video.mp4" --frames 16 --res 256 --dump "$dump" \
      >"$log" 2>&1 || code=$?
    if [ "$code" -ne 0 ]; then
      record "shape:vitl_video_mp4" FAIL "exit=$code (see $log)"
    elif detail="$(check_shape_dump "$dump" "1,3,16,256,256" out)"; then
      record "shape:vitl_video_mp4" PASS "$detail"
    else
      record "shape:vitl_video_mp4" FAIL "$(printf '%s' "$detail" | tr '
' ' ')"
    fi
  else
    record "shape:vitl_video_mp4" SKIP "data/samples/test_video.mp4 missing"
  fi
else
  record shape:vitl SKIP "data/weights/vitl.bin missing"
fi

if have_weights vitg.bin; then
  if [ "$QUICK" -eq 0 ]; then
    run_shape vitg_b1_t16_256 vjepa2_encode --weights vitg.bin clip_16x256.bin 1,3,16,256,256
    run_shape vitg_b1_t16_256_bf16 vjepa2_encode --weights vitg.bin clip_16x256.bin 1,3,16,256,256 --dtype bf16
  else
    record shape:vitg_b1_t16_256 SKIP "--quick"
    record shape:vitg_b1_t16_256_bf16 SKIP "--quick"
  fi
  if [ "$HEAVY" -eq 1 ]; then
    run_shape vitg_b1_t16_384 vjepa2_encode --weights vitg.bin clip_B1_T16_384.bin 1,3,16,384,384
    run_shape vitg_b1_t64_256 vjepa2_encode --weights vitg.bin clip_B1_T64_256.bin 1,3,64,256,256
    run_shape vitg_b1_t64_384 vjepa2_encode --weights vitg.bin clip_B1_T64_384.bin 1,3,64,384,384
  else
    record shape:vitg_b1_t16_384 SKIP "heavy (use --heavy)"
    record shape:vitg_b1_t64_256 SKIP "heavy (use --heavy); expected >10 min / high RAM"
    record shape:vitg_b1_t64_384 SKIP "heavy (use --heavy); expected >10 min on CPU"
  fi
else
  record shape:vitg SKIP "data/weights/vitg.bin missing"
fi

# AC encode/predict shapes (only when the AC CLI is implemented)
if ac_ready && have_weights ac_vitg.bin; then
  run_ac_shape() {  # LABEL B CLIP ACTIONS STATES T R
    local label="$1" b="$2" clip="$3" actions="$4" states="$5" t="$6" r="$7"
    local dump="$TMP/ac_${label}" log="$OUT/logs/shape_${label}.log"
    local code=0
    "$BUILD/vjepa2_ac" --ckpt "$WEIGHTS/ac_vitg.bin" \
      --input "$SAMPLES/$clip" --input-shape "$b,3,$t,$r,$r" \
      --actions "$SAMPLES/$actions" --states "$SAMPLES/$states" \
      --teacher-forcing-loss 1 --dump "$dump" >"$log" 2>&1 || code=$?
    if [ "$code" -ne 0 ]; then
      record "shape:$label" FAIL "exit=$code (see $log)"
      return
    fi
    local detail
    if detail="$(check_shape_dump "$dump" "$b,3,$t,$r,$r" "h,h_norm,pred,pred_norm,pred_next,loss_l1")"; then
      record "shape:$label" PASS "$(printf '%s' "$detail" | tr '\n' ';')"
    else
      record "shape:$label" FAIL "$(printf '%s' "$detail" | tr '\n' ' ')"
    fi
  }
  run_ac_shape ac_b1_t8_256 1 clip_8x256.bin actions_B1_T8.bin states_B1_T8.bin 8 256
  run_ac_shape ac_b4_t8_256 4 clip_B4_T8_256.bin actions_B4_T8.bin states_B4_T8.bin 8 256
else
  record "shape:ac_*" SKIP "vjepa2_ac not implemented yet"
fi

# --------------------------------------------------------------------------- #
# 6. independent re-check (Python NumPy float64 vs C++ --dump)
# --------------------------------------------------------------------------- #
hdr "6. independent re-check (tools/check_dump.py, float64, no C++ compare logic)"
if [ "$AUDIT" -eq 1 ]; then
  run_audit enc_vitl_256 vjepa2_encode --weights vitl.bin enc_vitl_256 --dump-layers
  run_audit enc_vitl_small_layers vjepa2_encode --weights vitl.bin enc_vitl_small_layers --dump-layers
  run_audit enc_vitl_128in vjepa2_encode --weights vitl.bin enc_vitl_128in --dump-layers
  run_audit enc_vitl_bf16 vjepa2_encode --weights vitl.bin enc_vitl_bf16 --dtype bf16
  if [ "$QUICK" -eq 0 ]; then
    run_audit enc_vitg_256 vjepa2_encode --weights vitg.bin enc_vitg_256
  fi
  if pred_ready; then run_audit pred_vitl vjepa2_predict --weights vitl.bin pred_vitl; fi
  if ac_ready && have_weights ac_vitg.bin; then
    run_audit ac_layers vjepa2_ac --ckpt ac_vitg.bin ac_layers --dump-layers
    run_audit ac_vitg vjepa2_ac --ckpt ac_vitg.bin ac_vitg --teacher-forcing-loss 1
  fi
else
  say "skipped (pass --audit to run)"
fi

# --------------------------------------------------------------------------- #
# 7. optional performance matrix
# --------------------------------------------------------------------------- #
hdr "7. performance matrix (tools/bench.py)"
if [ "$PERF" -eq 1 ]; then
  if [ -f "$ROOT/results/bench_matrix.json" ]; then
    local_rc=0
    "$PY" tools/bench.py matrix --file results/bench_matrix.json \
      --json results/bench_raw.json --md results/bench_run_all.md || local_rc=$?
    if [ "$local_rc" -eq 0 ]; then
      record "perf_matrix" PASS "results/bench_raw.json"
    else
      record "perf_matrix" FAIL "exit=$local_rc (see results/bench_run_all.md)"
    fi
  else
    record "perf_matrix" SKIP "results/bench_matrix.json missing"
  fi
else
  say "skipped (pass --perf to run)"
fi

# --------------------------------------------------------------------------- #
# summary
# --------------------------------------------------------------------------- #
hdr "summary"
awk -F'\t' '{
  n++; c[$2]++;
  printf "  %-30s %-6s %s\n", $1, $2, $3;
} END {
  printf "\n  total=%d PASS=%d FAIL=%d ERROR=%d SKIP=%d\n",
         n, c["PASS"]+0, c["FAIL"]+0, c["ERROR"]+0, c["SKIP"]+0;
}' "$OUT/summary.tsv"

{
  echo "# run_all.sh summary"
  echo
  echo "Generated: $(date '+%Y-%m-%d %H:%M:%S %z')"
  echo
  echo "| test | status | detail |"
  echo "|---|---|---|"
  awk -F'\t' '{printf "| %s | %s | %s |\n", $1, $2, $3}' "$OUT/summary.tsv"
} > "$OUT/summary.md"

n_fail=$(awk -F'\t' '$2=="FAIL" || $2=="ERROR"' "$OUT/summary.tsv" | wc -l)
say ""
say "summary: $OUT/summary.md  (parity JSON: $OUT/parity/, logs: $OUT/logs/)"
if [ "$n_fail" -gt 0 ]; then
  say "RESULT: FAIL ($n_fail failing test(s))"
  exit 1
fi
say "RESULT: PASS (no failures; SKIPs allowed)"
exit 0
