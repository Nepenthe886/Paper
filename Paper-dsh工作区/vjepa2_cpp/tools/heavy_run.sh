#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# tools/heavy_run.sh -- serialize + memory-watchdog any HEAVY V-JEPA 2 job.
#
# Why: this dev box has 22 GiB RAM and only 2 GiB swap.  A ViT-g encoder needs
# ~4 GB (weights+model), V-JEPA 2-AC ~11 GB peak, and 16 parallel g++ jobs
# another ~8-15 GB.  Running several of these concurrently exhausts RAM, the
# kernel falls into swap thrash and the whole desktop can freeze (this actually
# happened once, see results/freeze_postmortem.md).
#
# Guarantees:
#   * only one heavy job per workspace at a time (flock on results/.heavy.lock)
#   * refuses to start if MemAvailable < VJEPA2_MIN_AVAIL_MB (default 1500 MB)
#   * watchdog kills the whole process group if MemAvailable drops below the
#     threshold while running (instead of letting the box thrash)
#   * optional wall-clock timeout (VJEPA2_TIMEOUT_S, 0 = unlimited)
#
# Usage:
#   tools/heavy_run.sh -- ./build/vjepa2_encode --weights ... --compare ...
#   VJEPA2_MIN_AVAIL_MB=2000 VJEPA2_TIMEOUT_S=900 tools/heavy_run.sh -- make -j8
# ---------------------------------------------------------------------------
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCK="${VJEPA2_HEAVY_LOCK:-$ROOT/results/.heavy.lock}"
MIN_MB="${VJEPA2_MIN_AVAIL_MB:-1500}"
TIMEOUT="${VJEPA2_TIMEOUT_S:-0}"

if [ "$#" -gt 0 ] && [ "$1" = "--" ]; then shift; fi
if [ "$#" -eq 0 ]; then
  echo "usage: tools/heavy_run.sh [--] <command> [args...]" >&2
  exit 2
fi

mkdir -p "$(dirname "$LOCK")"
exec 9>"$LOCK"
if ! flock -w 3600 9; then
  echo "[heavy_run] could not acquire $LOCK within 1h" >&2
  exit 1
fi

avail_mb() { awk '/^MemAvailable:/{printf "%d", $2/1024}' /proc/meminfo; }

cur=$(avail_mb)
if [ "$cur" -lt "$MIN_MB" ]; then
  echo "[heavy_run] refusing to start: MemAvailable=${cur}MB < ${MIN_MB}MB" >&2
  exit 1
fi

echo "[heavy_run] start (MemAvailable=${cur}MB, min=${MIN_MB}MB, timeout=${TIMEOUT}s): $*" >&2
start_ts=$(date +%s)

setsid "$@" &
pid=$!
rc=0
while kill -0 "$pid" 2>/dev/null; do
  cur=$(avail_mb)
  if [ "$cur" -lt "$MIN_MB" ]; then
    echo "[heavy_run] WATCHDOG: MemAvailable=${cur}MB < ${MIN_MB}MB -> killing process group $pid" >&2
    kill -TERM -"$pid" 2>/dev/null || true
    sleep 5
    kill -KILL -"$pid" 2>/dev/null || true
    rc=137
    break
  fi
  if [ "$TIMEOUT" -gt 0 ] && [ $(( $(date +%s) - start_ts )) -gt "$TIMEOUT" ]; then
    echo "[heavy_run] WATCHDOG: wall timeout ${TIMEOUT}s -> killing process group $pid" >&2
    kill -TERM -"$pid" 2>/dev/null || true
    sleep 5
    kill -KILL -"$pid" 2>/dev/null || true
    rc=124
    break
  fi
  sleep 2
done

if [ "$rc" -eq 0 ]; then
  wait "$pid"
  rc=$?
fi
echo "[heavy_run] done rc=${rc} elapsed=$(( $(date +%s) - start_ts ))s" >&2
exit "$rc"
