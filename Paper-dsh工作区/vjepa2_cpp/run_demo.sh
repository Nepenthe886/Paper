#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# run_demo.sh — one-shot launcher for the two-stage V-JEPA 2 validation demo.
#
# Usage (from the deliverable tree, e.g. paper_ws/src/v-jepa2):
#
#   ./run_demo.sh                 # both stages
#   ./run_demo.sh pretrain        # stage 1: mask -> predict -> compare real latents
#   ./run_demo.sh ac              # stage 2: image + action -> future latent
#   ./run_demo.sh all --num-images 5 --action "0.05,0,0,0,0,0,-0.5"
#
# It auto-detects, in order:
#   python : $VJEPA2_PY -> <this box venv> -> python3 (must import torch/cv2/matplotlib)
#   data   : $VJEPA2_DATA_DIR -> <tree>/data (if weights exist) -> dev workspace data
#   build  : $VJEPA2_BUILD_DIR -> <tree>/build -> dev workspace build -> build here
#
# Heavy jobs on the 22 GiB / 2 GiB-swap dev box should still be wrapped by
# tools/heavy_run.sh; run_demo.sh does a light single-process check and refuses
# to start if MemAvailable is below 800 MB.
# ---------------------------------------------------------------------------
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEV="${VJEPA2_DEV_TREE:-/home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2_cpp}"
STAGE="${1:-all}"
case "$STAGE" in
  pretrain|ac|all) shift || true ;;
  -h|--help|help)
    sed -n '2,25p' "$0"; exit 0 ;;
  *) echo "usage: $0 [pretrain|ac|all] [extra args...]" >&2; exit 2 ;;
esac

avail_mb() { awk '/^MemAvailable:/{printf "%d", $2/1024}' /proc/meminfo; }
if [ "$(avail_mb)" -lt 800 ]; then
  echo "[run_demo] refusing to start: only $(avail_mb) MB RAM available (< 800 MB)" >&2
  exit 1
fi

# ---- python ---------------------------------------------------------------
PY="${VJEPA2_PY:-}"
if [ -z "$PY" ]; then
  for cand in \
      "$ROOT/.venv/bin/python" \
      "$ROOT/venv/bin/python" \
      "$DEV/.setup/venv/bin/python" \
      "$(dirname "$DEV")/.setup/venv/bin/python" \
      "/home/nepenthe/zmf/Paper/Paper-dsh工作区/.setup/venv/bin/python"; do
    if [ -x "$cand" ]; then PY="$cand"; break; fi
  done
fi
if [ -z "$PY" ]; then PY="$(command -v python3 || true)"; fi
if [ -z "$PY" ]; then echo "[run_demo] no python3 found; set VJEPA2_PY" >&2; exit 1; fi
if ! "$PY" -c "import torch, cv2, matplotlib, numpy" >/dev/null 2>&1; then
  echo "[run_demo] $PY is missing torch/cv2/matplotlib/numpy." >&2
  echo "           create the reference env (README 1.2) or set VJEPA2_PY to a suitable python." >&2
  exit 1
fi

# ---- official reference repo (needed to rebuild goldens; demo uses cached weights) ----
if [ -z "${VJEPA2_REPO:-}" ]; then
  for cand in "$ROOT/third_party/vjepa2" "$(dirname "$DEV")/vjepa2" "/home/nepenthe/zmf/Paper/Paper-dsh工作区/vjepa2"; do
    if [ -f "$cand/src/models/vision_transformer.py" ]; then
      export VJEPA2_REPO="$cand"
      break
    fi
  done
fi

# ---- data (weights) -------------------------------------------------------
if [ -z "${VJEPA2_DATA_DIR:-}" ]; then
  if [ -f "$ROOT/data/weights/vitl_real.bin" ] || [ -f "$ROOT/data/weights/ac_vitg.bin" ]; then
    VJEPA2_DATA_DIR="$ROOT/data"
  elif [ -f "$DEV/data/weights/vitl_real.bin" ]; then
    VJEPA2_DATA_DIR="$DEV/data"
  else
    echo "[run_demo] cannot find weights (vitl_real.bin / ac_vitg.bin)." >&2
    echo "           put them under $ROOT/data/weights or set VJEPA2_DATA_DIR." >&2
    exit 1
  fi
fi
export VJEPA2_DATA_DIR

# ---- build (C++ binaries) -------------------------------------------------
if [ -z "${VJEPA2_BUILD_DIR:-}" ]; then
  if [ -x "$ROOT/build/vjepa2_encode" ]; then
    VJEPA2_BUILD_DIR="$ROOT/build"
  elif [ -x "$DEV/build/vjepa2_encode" ]; then
    VJEPA2_BUILD_DIR="$DEV/build"
  fi
fi
if [ -z "${VJEPA2_BUILD_DIR:-}" ] || [ ! -x "$VJEPA2_BUILD_DIR/vjepa2_encode" ]; then
  echo "[run_demo] no compiled C++ binaries found; building into $ROOT/build ..."
  TORCHROOT="${TORCHROOT:-$("$PY" -c 'import torch, os; print(os.path.dirname(torch.__file__))')}"
  cmake -S "$ROOT" -B "$ROOT/build" -DCMAKE_PREFIX_PATH="$TORCHROOT" -DCMAKE_BUILD_TYPE=Release \
    && cmake --build "$ROOT/build" -j8 || { echo "[run_demo] build failed" >&2; exit 1; }
  VJEPA2_BUILD_DIR="$ROOT/build"
fi
export VJEPA2_BUILD_DIR

echo "[run_demo] project : $ROOT"
echo "[run_demo] python  : $PY"
echo "[run_demo] data    : $VJEPA2_DATA_DIR"
echo "[run_demo] build   : $VJEPA2_BUILD_DIR"
echo "[run_demo] stage   : $STAGE"
exec "$PY" "$ROOT/tools/run_stage_demo.py" --stage "$STAGE" "$@"
