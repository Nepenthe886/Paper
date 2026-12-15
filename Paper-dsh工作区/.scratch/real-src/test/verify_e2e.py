#!/usr/bin/env python3
"""Independent end-to-end verification of the REAL-FOLLOWER mirroring stack.

Acceptance under test (user-corrected requirement)
--------------------------------------------------
When Gazebo is launched, the physical follower arm must mirror the simulated
follower shown in Gazebo/RViz2:

    /joint_commands -> Gazebo plugin -> /joint_states (sim follower pose)
      -> follower_bridge (angle -> target counts, clamp to EEPROM limits)
      -> real follower STS3215 servos (SYNC_WRITE 0x29..0x2F, torqueEnable 0x28)
      -> /real_follower/{joint_states,servo_counts,target_counts} readback

The physical arm is replaced by an *independent* STS3215 PTY emulator
(`sts3215_emulator.py`) and, for the deterministic scenario, /joint_states is
published by this harness itself.  No real hardware is accessed.

Verified per scenario
---------------------
  build      : installed package/executable/launch/calibration resources;
               calibration YAML vs an independent derivation from the
               2026-12-15 follower endpoint calibration data; EEPROM limits.
  fixture    : test/fixtures/follower_expected_targets.yaml cross-checked
               against the harness' own oracle (exact integer target counts).
  bridge-only: `ros2 run real_bring_up follower_bridge` + PTY emulator (no
               Gazebo): preflight, seed-before-torque, no motion before the
               first /joint_states, exact targets for all fixture poses
               (interior + clamped at/beyond URDF limits), readback, strict
               write audit, shutdown holds torque/target.
  gazebo     : `ros2 launch real_bring_up bring_up.launch.py rviz:=false
               follower_port=/dev/pts/N` (real simulation): /joint_commands ->
               sim /joint_states -> target counts == clamp(inverse(sim angles)),
               real emulated follower readback tracks sim follower, telemetry,
               TF/timestamps, follower regression, write audit, shutdown hold.
  full       : same with rviz:=true under Xvfb/RViz; screenshot + no RViz/TF
               errors (optional GUI evidence).

NOT verified here (requires the physical follower + adapter): real servo
tracking/backlash, actual motion direction/zero on the arm, true CH343 timing,
udev symlink.  See README.md for the hardware smoke test.
"""

import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from ros_probe import (JOINT_ORDER, LaunchProcess, Probe, group_processes,
                       qos_reliable, stamp_ns)
from sts3215_emulator import FollowerEmulator  # noqa: E402

import rclpy  # noqa: E402

# ---------------------------------------------------------------------------
# Independent reference data, derived from the follower endpoint calibration
# applied 2026-12-15 (paper_ws/src/so-arm101-control/calibrations/
# endpoint-follower-2026-12-15T05-50-39.318Z.json and limits-follower.json):
#   id, URDF lower, URDF upper, measuredMin, measuredMax, sign, JSON scale,
#   newCorr (logical positionCorrection)
# The harness recomputes counts_per_radian from the spans and, when the JSON
# files are available, re-reads them to check these constants.
# ---------------------------------------------------------------------------
ENDPOINT_ROWS = [
    (1, -1.91986, 1.91986, 686, 3406, 1, 708.38, -1563),
    (2, -1.74533, 1.74533, 1859, 4224, -1, 677.52, -1285),
    (3, -1.69, 1.69, -154, 2062, -1, 655.62, 943),
    (4, -1.65806, 1.65806, 1919, 4219, 1, 693.58, -1965),
    (5, -2.74385, 2.84121, 142, 3993, 1, 689.52, -434),
    (6, -0.174533, 1.74533, 2038, 3522, 1, 772.97, -2027),
]
ENDPOINT_SIGNS = [row[5] for row in ENDPOINT_ROWS]
# Physical direction signs (2026-12-15 22:18 observation): M2 and M3 moved
# opposite to RViz with the endpoint-derived -1 signs, so both were flipped to
# +1.  Endpoint JSON row.sign is still cross-checked below as historical data,
# but the live calibration YAML must use these physical signs.
PHYSICAL_SIGNS = [1.0, 1.0, 1.0, 1.0, 1.0, 1.0]
ENDPOINT_CPR = [(row[4] - row[3]) / (row[2] - row[1]) for row in ENDPOINT_ROWS]
ENDPOINT_ROUNDED_CPR = [row[6] for row in ENDPOINT_ROWS]
ENDPOINT_CORRECTIONS = [row[7] for row in ENDPOINT_ROWS]
ENDPOINT_EEPROM_LIMITS = [(698, 3398), (875, 3220), (950, 3146),
                          (908, 3188), (166, 3997), (1923, 3387)]
# Factory position-offset encoding of the corrections (firmware
# register_encode_position_offset; STS32XX-Firmware firmware/core/registers).
ENDPOINT_CORRECTIONS_ENCODED = [
    0x0800 - c if c < 0 else c for c in ENDPOINT_CORRECTIONS]
ZERO_COUNT = 2048.0

# Initial present positions in the emulated follower (deliberately != 2048 so
# the seed-before-torque behaviour is observable).
INITIAL_PRESENT = [2300, 1700, 2200, 1900, 2400, 2100]

# Timeouts / rate limits.
WAIT_STACK_S = 90.0
WAIT_BRIDGE_S = 15.0
WAIT_RVIZ_S = 45.0
MIN_SIM_RATE_HZ = 10.0
MIN_TELEMETRY_RATE_HZ = 5.0
MIN_TARGET_RATE_HZ = 10.0
MIN_CLOCK_RATE_HZ = 5.0  # gazebo_ros_init publishes /clock at ~10 Hz here

# Launch defaults assumed for telemetry/calibration checks (read from the log
# line of follower_bridge where possible).
DEFAULT_ACCEL_REG = 20
DEFAULT_GOAL_VEL_REG = 2000

# Lines in a launch log that indicate a real failure (harmless renderer noise
# is filtered by LOG_ALLOW_PATTERNS below).
LOG_FAIL_PATTERNS = [
    re.compile(r"process has died"),
    re.compile(r"Traceback \(most recent call last\)"),
    re.compile(r"\[follower_bridge\] failed"),
    re.compile(r"follower_bridge failed"),
    re.compile(r"\[FATAL\]"),
    re.compile(r"\[ERROR\]"),
    re.compile(r"No transform from"),
    re.compile(r"ExtrapolationException"),
    re.compile(r"LookupException"),
    re.compile(r"Could not load"),
    re.compile(r"Failed to load"),
    re.compile(r"Failed to read"),
    re.compile(r"parameter file.*not found", re.IGNORECASE),
    re.compile(r"Could not find parameter"),
]
LOG_ALLOW_PATTERNS = [
    re.compile(r"libgazebo_ros_camera|gazebo_ros_camera|RenderEngine|Ogre|"
               r"X11|DISPLAY|OpenGL|X server|Stereo is not supported|GLX|"
               r"swrast|Mesa|libGL|camera", re.IGNORECASE),
]


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------
class Abort(Exception):
    pass


class Report:
    def __init__(self):
        self.checks = []
        self.notes = []
        self.artifacts = {"logs": [], "screenshots": []}

    def check(self, name, ok, detail="", skipped=False):
        status = "SKIP" if skipped else ("PASS" if ok else "FAIL")
        rec = {"check": name, "status": status, "detail": str(detail)}
        self.checks.append(rec)
        print("  [%s] %s%s" % (status, name, (" -- " + str(detail)) if detail else ""),
              flush=True)
        return ok

    def note(self, text):
        self.notes.append(str(text))
        print("  [note] %s" % text, flush=True)

    def artifact(self, kind, path):
        self.artifacts.setdefault(kind, []).append(path)

    def section(self, title):
        print("\n=== %s ===" % title, flush=True)

    def failures(self):
        return [c for c in self.checks if c["status"] == "FAIL"]

    def summary(self):
        counts = Counter(c["status"] for c in self.checks)
        print("\n=== SUMMARY ===  PASS=%d FAIL=%d SKIP=%d" % (
            counts.get("PASS", 0), counts.get("FAIL", 0), counts.get("SKIP", 0)))
        for c in self.failures():
            print("  FAILED: %s -- %s" % (c["check"], c["detail"]))
        return counts


# ---------------------------------------------------------------------------
# Path / environment resolution
# ---------------------------------------------------------------------------
def resolve_paper_ws():
    env = os.environ.get("PAPER_WS")
    if env:
        return os.path.abspath(env)
    cand = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
    if os.path.isdir(os.path.join(cand, "src", "simulation")):
        return cand
    return "/home/nepenthe/zmf/Paper/paper_ws"


def resolve_log_dir(cli_value):
    if cli_value:
        return os.path.abspath(cli_value)
    env = os.environ.get("VERIFY_LOG_DIR")
    if env:
        return os.path.abspath(env)
    ws = resolve_paper_ws()
    scratch = os.path.join(os.path.dirname(ws), "Paper-dsh工作区", ".scratch",
                           "real-verify", "logs")
    if os.path.isdir(os.path.dirname(scratch)):
        return scratch
    return os.path.join("/tmp", "so101-real-verify-logs")


def run_cmd(cmd, timeout=30, env=None):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              env=env)
    except Exception as exc:  # noqa: BLE001
        return subprocess.CompletedProcess(cmd, 1, "", "%s: %s" % (type(exc).__name__, exc))


def pkg_prefix(name):
    res = run_cmd(["ros2", "pkg", "prefix", name], timeout=30)
    text = (res.stdout or "") + (res.stderr or "")
    if res.returncode != 0:
        return None, text.strip()
    lines = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]
    return (lines[-1], "") if lines else (None, text.strip())


def installed_share_file(pkg, *parts):
    prefix, _ = pkg_prefix(pkg)
    if not prefix:
        return None
    path = os.path.join(prefix, "share", pkg, *parts)
    return path if os.path.isfile(path) else None


def find_calibration_yaml():
    env = os.environ.get("CALIBRATION_FILE")
    if env and os.path.isfile(env):
        return env
    ws = resolve_paper_ws()
    installed = installed_share_file("real_bring_up", "config",
                                     "follower_calibration.yaml")
    cands = [installed] if installed else []
    cands += [
        os.path.join(ws, "src", "real", "bring_up", "config",
                     "follower_calibration.yaml"),
        os.path.join(os.path.dirname(ws), "Paper-dsh工作区", ".scratch",
                     "real-src", "bring_up", "config", "follower_calibration.yaml"),
    ]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def find_fixture():
    env = os.environ.get("FOLLOWER_FIXTURE")
    if env and os.path.isfile(env):
        return env
    ws = resolve_paper_ws()
    cands = [
        os.path.join(ws, "src", "real", "bring_up", "test", "fixtures",
                     "follower_expected_targets.yaml"),
        os.path.join(os.path.dirname(ws), "Paper-dsh工作区", ".scratch",
                     "real-src", "bring_up", "test", "fixtures",
                     "follower_expected_targets.yaml"),
        os.path.join(HERE, "fixtures", "follower_expected_targets.yaml"),
    ]
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def find_sim_urdf():
    env = os.environ.get("SIM_URDF")
    if env and os.path.isfile(env):
        return env
    ws = resolve_paper_ws()
    cands = [installed_share_file("bring_up", "robot", "so101_new_calib_camera.urdf"),
             os.path.join(ws, "src", "simulation", "robot",
                          "so101_new_calib_camera.urdf")]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def find_endpoint_json(role="follower"):
    ws = resolve_paper_ws()
    d = os.path.join(ws, "src", "so-arm101-control", "calibrations")
    if not os.path.isdir(d):
        return None, None
    files = sorted(f for f in os.listdir(d)
                   if f.startswith("endpoint-%s-" % role) and f.endswith(".json"))
    endpoint = os.path.join(d, files[-1]) if files else None
    limits = os.path.join(d, "limits-%s.json" % role)
    return endpoint, (limits if os.path.isfile(limits) else None)


# ---------------------------------------------------------------------------
# Calibration / mapping oracle
# ---------------------------------------------------------------------------
def load_calibration(path):
    """Return the follower_bridge parameter dict from the ROS 2 YAML file."""
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError("calibration YAML is not a mapping")
    params = data
    for key in ("follower_bridge", "ros__parameters"):
        if isinstance(params.get(key), dict):
            params = params[key]
    if isinstance(params.get("ros__parameters"), dict):
        params = params["ros__parameters"]

    def arr(name, count=6, cast=float):
        values = params.get(name)
        if not isinstance(values, (list, tuple)) or len(values) != count:
            raise ValueError("calibration YAML: '%s' must be a list of %d, got %r"
                             % (name, count, values))
        return [cast(v) for v in values]

    cal = {
        "joint_names": params.get("joint_names", list(JOINT_ORDER)),
        "signs": arr("signs"),
        "counts_per_radian": arr("counts_per_radian"),
        "reference_counts": arr("reference_counts"),
        "reference_angles": arr("reference_angles"),
        "expected_position_corrections": arr("expected_position_corrections", cast=int)
        if "expected_position_corrections" in params else None,
    }
    if list(cal["joint_names"]) != list(JOINT_ORDER):
        raise ValueError("calibration YAML joint_names %r != expected %r"
                         % (cal["joint_names"], JOINT_ORDER))
    return cal


def llround(value):
    """C++ std::llround: round half away from zero."""
    if value >= 0:
        return int(math.floor(value + 0.5))
    return int(math.ceil(value - 0.5))


def oracle_targets(angles, signs, cpr, ref_counts, ref_angles, limits):
    """Independent target-count oracle: raw -> llround -> clamp to EEPROM limits."""
    targets = []
    clipped = []
    for i in range(6):
        raw = ref_counts[i] + signs[i] * (angles[i] - ref_angles[i]) * cpr[i]
        rounded = llround(raw)
        lo, hi = limits[i]
        target = min(hi, max(lo, rounded))
        targets.append(target)
        clipped.append(target != rounded)
    return targets, clipped


def counts_to_angles(counts, signs, cpr, ref_counts, ref_angles):
    return [ref_angles[i] + signs[i] * (counts[i] - ref_counts[i]) / cpr[i]
            for i in range(6)]


def cal_oracle(cal, angles, limits=None):
    return oracle_targets(angles, cal["signs"], cal["counts_per_radian"],
                          cal["reference_counts"], cal["reference_angles"],
                          limits or ENDPOINT_EEPROM_LIMITS)


def cal_counts_to_angles(cal, counts):
    return counts_to_angles(counts, cal["signs"], cal["counts_per_radian"],
                            cal["reference_counts"], cal["reference_angles"])


def js_angles_in_order(msg):
    """JointState -> list[float] in JOINT_ORDER (None if incomplete)."""
    if msg is None or len(msg.name) != len(msg.position):
        return None
    index = {name: i for i, name in enumerate(msg.name)}
    if any(name not in index for name in JOINT_ORDER):
        return None
    return [float(msg.position[index[name]]) for name in JOINT_ORDER]


def targets_of_js(msg, cal, limits=None):
    angles = js_angles_in_order(msg)
    if angles is None:
        return None
    return cal_oracle(cal, angles, limits)[0]


# ---------------------------------------------------------------------------
# Launch log / process helpers
# ---------------------------------------------------------------------------
def scan_log(rep, launch, name="launch log", allow_extra=None):
    text = launch.log_text()
    bad = []
    errorish = []
    allow = LOG_ALLOW_PATTERNS + list(allow_extra or [])
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("# CMD:"):
            continue
        if re.search(r"(?i)(error|fatal|traceback|exception|process has died|failed)",
                     line):
            errorish.append("%d: %s" % (lineno, line))
        if any(p.search(line) for p in LOG_FAIL_PATTERNS):
            if any(a.search(line) for a in allow):
                continue
            bad.append("%d: %s" % (lineno, line))
    ok = not bad
    rep.check("log: " + name, ok,
              "no error lines" if ok else "%d error line(s): %s"
              % (len(bad), " | ".join(bad[:3])))
    if errorish:
        rep.note("error-like log lines (%d): %s" % (len(errorish),
                                                    " | ".join(errorish[:6])))
    return ok


def wait_or_abort(rep, probe, launch, pred, timeout, name, what, poll=0.05):
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        rclpy.spin_once(probe.node, timeout_sec=poll)
        if launch is not None and not launch.alive():
            rep.check(name, False, "process exited early rc=%s; see %s"
                      % (launch.proc.returncode, launch.log_path))
            raise Abort(name)
        try:
            if pred():
                rep.check(name, True, "%s (%.1fs)" % (what, time.monotonic() - start))
                return
        except Exception:
            pass
    rep.check(name, False, "timeout after %.1fs waiting for %s; log=%s"
              % (timeout, what, getattr(launch, "log_path", "?")))
    raise Abort(name)


def wait_emulator(rep, probe, launch, pred, timeout, name, what, poll=0.05):
    """Wait for an in-process emulator condition while spinning ROS callbacks."""
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        rclpy.spin_once(probe.node, timeout_sec=poll)
        if launch is not None and not launch.alive():
            rep.check(name, False, "process exited early rc=%s; see %s"
                      % (launch.proc.returncode, launch.log_path))
            raise Abort(name)
        try:
            if pred():
                rep.check(name, True, "%s (%.1fs)" % (what, time.monotonic() - start))
                return
        except Exception:
            pass
    rep.check(name, False, "timeout after %.1fs waiting for %s; log=%s"
              % (timeout, what, getattr(launch, "log_path", "?")))
    raise Abort(name)


def emu_targets(emu):
    t = emu.target()
    return [t[i] for i in sorted(t)]


def emu_present(emu):
    p = emu.present()
    return [p[i] for i in sorted(p)]


def emu_torque(emu):
    t = emu.torque()
    return [t[i] for i in sorted(t)]


def emu_target_equals(emu, expected):
    return emu_targets(emu) == list(expected)


def emu_ready(emu):
    return all(v == 1 for v in emu_torque(emu))


# ---------------------------------------------------------------------------
# Preflight / write-audit / tracking checks
# ---------------------------------------------------------------------------
def check_preflight(rep, launch, label, expect_sim):
    text = launch.log_text()
    checks = [
        ("PING discovery OK", "PING discovery OK" in text),
        ("preflight block logged", "preflight:" in text),
        ("firmware 3.10", "fw 3.10" in text),
        ("positionCorrection decoded (corr=-1563)", "corr=-1563" in text),
        ("positionCorrection decoded (corr=-2027)", "corr=-2027" in text),
        ("EEPROM limits read (limits=[698,3398])", "limits=[698,3398]" in text),
        ("EEPROM limits read (limits=[1923,3387])", "limits=[1923,3387]" in text),
        ("configFlags 0x0C", "flags=0x0C" in text),
        ("positionCorrection calibration check passed",
         "EEPROM positionCorrection matches the calibration for all 6 servos" in text),
        ("torque seeded + enabled, ready for /joint_states tracking",
         "follower ready: all 6 servos are seeded at their current positions and "
         "torque is enabled; waiting for simulation /joint_states to track" in text),
    ]
    if expect_sim:
        checks += [
            ("received first sim /joint_states",
             "received first sim /joint_states" in text),
            ("tracking simulation follower",
             "tracking simulation follower: target counts" in text),
        ]
    for name, ok in checks:
        rep.check("%s: %s" % (label, name), ok, "log line present" if ok else "missing")


def parse_motion_params(log_text):
    """Extract max_speed/accel from follower_bridge's 'started:' log line and
    compute the expected motion-register values (flags 12 -> rate scale 1)."""
    m = re.search(
        r"rate=([\d.]+) Hz max_speed=([\d.]+) counts/s accel=([\d.]+) counts/s\^2",
        log_text)
    if not m:
        return None
    max_speed = float(m.group(2))
    accel = float(m.group(3))
    accel_reg = max(1, min(int(math.floor(accel / 100.0 + 0.5)), 50))
    goal_vel_reg = max(1, min(32767, int(math.floor(min(max_speed, 65.0 * 50.0) / 1.0))))
    return {
        "max_speed": max_speed, "accel": accel,
        "accel_reg": accel_reg, "goal_vel_reg": goal_vel_reg, "goal_pwm": 0,
    }


def check_emulator_audit(rep, emu, launch, label):
    reqs = list(emu.requests)
    writes = list(emu.writes)
    viol = list(emu.violations)
    instrs = Counter(q["name"] for q in reqs)
    allowed_instr = {"PING", "READ", "SYNC_READ", "BULK_READ", "WRITE", "SYNC_WRITE"}
    rep.check("%s: only whitelisted bus instructions (PING/READ/SYNC_READ + WRITE/SYNC_WRITE)"
              % label,
              set(instrs) <= allowed_instr and len(reqs) >= 10,
              "instructions=%r frames=%d" % (dict(instrs), len(reqs)))
    rep.check("%s: every request frame had a valid checksum" % label,
              all(q["checksum_ok"] for q in reqs),
              "bad=%d" % sum(1 for q in reqs if not q["checksum_ok"]))
    rep.check("%s: NO EEPROM/settings write, NO out-of-whitelist write, NO protocol violation"
              % label,
              not viol and not emu.out_of_range_targets,
              "violations=%r out_of_range_targets=%r"
              % ([(v.get("kind"), v.get("addr"), v.get("servo_id") or v.get("ids"))
                  for v in viol], emu.out_of_range_targets[:3]))

    def write_ok(w):
        if w["instr"] == "WRITE":
            data = w["data"].split()
            return (w["addr"] == 0x28 and len(data) == 1
                    and w["servo_id"] in range(1, 7))
        if w["instr"] == "SYNC_WRITE":
            return (w["addr"] == 0x29 and w["block_len"] == 7
                    and list(w["ids"]) == [1, 2, 3, 4, 5, 6])
        return False

    bad_writes = [w for w in writes if not write_ok(w)]
    rep.check("%s: all applied writes are whitelisted RAM writes "
              "(WRITE 0x28 torqueEnable len 1; SYNC_WRITE 0x29..0x2F len 7, ids 1..6)"
              % label,
              not bad_writes and len(writes) > 0,
              "writes=%d bad=%r" % (len(writes),
                                    [(w.get("instr"), w.get("addr")) for w in bad_writes[:3]]))
    syncs = [w for w in writes if w["instr"] == "SYNC_WRITE"]
    torque_writes = [w for w in writes if w["instr"] == "WRITE"]
    rep.check("%s: torqueEnable writes only ever set 1 (never disable torque)"
              % label,
              len(torque_writes) >= 6 and all(w["value"] == 1 for w in torque_writes),
              "n=%d values=%r" % (len(torque_writes),
                                  sorted(set(w["value"] for w in torque_writes))))

    motion = parse_motion_params(launch.log_text())
    if motion is not None:
        regs_ok = all(
            all(w["acceleration"].get(str(i)) == motion["accel_reg"]
                and w["goal_velocity"].get(str(i)) == motion["goal_vel_reg"]
                and w["goal_pwm"].get(str(i)) == motion["goal_pwm"]
                for i in range(1, 7)) for w in syncs)
        obs_accel = sorted(set(v for w in syncs for v in w["acceleration"].values()))
        obs_vel = sorted(set(v for w in syncs for v in w["goal_velocity"].values()))
        obs_pwm = sorted(set(v for w in syncs for v in w["goal_pwm"].values()))
        rep.check("%s: SYNC_WRITE motion regs accel=%d goalVelocity=%d goalPWM=0 "
                  "(max_speed=%.0f, accel=%.0f, flags 0x0C -> scale 1)"
                  % (label, motion["accel_reg"], motion["goal_vel_reg"],
                     motion["max_speed"], motion["accel"]),
                  regs_ok,
                  "observed accel=%r goalVel=%r goalPWM=%r"
                  % (obs_accel, obs_vel, obs_pwm))
    else:
        rep.check("%s: motion parameter log line parsed" % label, False,
                  "could not parse 'started:' line")
    # Snapshot taken while the bridge may still be running: at most one request
    # can be awaiting its trailing 0x00 flush byte at this instant (the final
    # log/state checks verify flushes == requests after shutdown).
    rep.check("%s: CH343-style flush handshake used (0x00 after every request)"
              % label,
              emu.flushes + 1 >= len(reqs) and emu.flushes > 0,
              "flushes=%d requests=%d (one in-flight allowed)" % (emu.flushes, len(reqs)))
    rep.check("%s: emulator thread reports no error" % label,
              emu.error is None, emu.error or "ok")
    return {"writes": writes, "syncs": syncs, "torque_writes": torque_writes,
            "instrs": dict(instrs)}


def check_seed_before_torque(rep, emu, label, init_present):
    writes = list(emu.writes)
    syncs = [w for w in writes if w["instr"] == "SYNC_WRITE"]
    torque = [w for w in writes if w["instr"] == "WRITE"]
    ok = False
    seed = None
    first_torque_t = None
    if syncs and torque:
        seed = syncs[0]
        first_torque_t = torque[0]["t"]
        seed_targets = [seed["targets"][str(i)] for i in range(1, 7)]
        ok = (seed_targets == list(init_present) and seed["t"] < first_torque_t)
    rep.check("%s: initial seeding writes target = current present for all 6 servos "
              "BEFORE any torqueEnable write" % label, ok,
              "seed targets=%r init_present=%r seed_t=%s first_torque_t=%s"
              % ([seed["targets"][str(i)] for i in range(1, 7)] if seed else None,
                 init_present, seed["t"] if seed else None, first_torque_t))
    rep.check("%s: 6 torqueEnable=1 WRITE frames were sent after seeding" % label,
              len(torque) >= 6 and all(w["value"] == 1 for w in torque[:6])
              and (seed is None or all(w["t"] > seed["t"] for w in torque[:6])),
              "torque writes=%r" % [(w["servo_id"], w["value"]) for w in torque[:8]])
    # Present position must never move before the first non-seed target write.
    track = [w for w in syncs
             if [w["targets"][str(i)] for i in range(1, 7)] != list(init_present)]
    first_track_t = track[0]["t"] if track else None
    hist = list(emu.present_history)
    bad = []
    for t, present in hist:
        # write entries store t rounded to microseconds; allow for that when
        # deciding which snapshots belong to the tracking write itself.
        if first_track_t is not None and t >= first_track_t - 1e-4:
            break
        vals = [present[str(i)] if str(i) in present else present[i]
                for i in range(1, 7)]
        if vals != list(init_present):
            bad.append((t, vals))
    rep.check("%s: presentPosition never moves before the first tracking target "
              "(no torque-on jump)" % label,
              not bad,
              "first_track_t=%s bad=%r" % (first_track_t, bad[:2]))
    return {"seed": seed, "first_torque_t": first_torque_t,
            "first_track_t": first_track_t}


def check_tracking_state(rep, probe, emu, cal, label, expect_sim,
                         fixture_target=None, readback_tol=0.01,
                         target_tol_exact=True):
    """Wait until the bridge's and emulator's targets equal the oracle applied
    to the latest sim /joint_states, then verify topics/readback."""
    sim_msg = probe.joint_states
    sim_angles = js_angles_in_order(sim_msg)
    if sim_angles is None:
        rep.check("%s: sim /joint_states available for target comparison" % label,
                  False, "no/incomplete /joint_states")
        raise Abort(label)
    expected = cal_oracle(cal, sim_angles)[0]
    ok, elapsed = probe.wait_for(
        lambda: emu_target_equals(emu, expected)
        and probe.target_counts is not None
        and list(probe.target_counts.data) == expected, 1.5)
    emu_now = emu_targets(emu)
    tc = list(probe.target_counts.data) if probe.target_counts is not None else None
    rep.check("%s: SYNC_WRITE targets and /real_follower/target_counts == "
              "clamp(round(inverse(latest sim /joint_states)))" % label,
              ok, "expected=%r emulator_target=%r topic=%r sim_angles=%s"
              % (expected, emu_now, tc, ["%.5f" % a for a in sim_angles]))
    if fixture_target is not None:
        rep.check("%s: targets equal fixture expected counts %r" % (label, fixture_target),
                  expected == list(fixture_target),
                  "oracle=%r fixture=%r sim_angles=%s"
                  % (expected, list(fixture_target),
                     ["%.6f" % a for a in sim_angles]))
    probe.spin(0.45)
    sc = list(probe.servo_counts.data) if probe.servo_counts is not None else None
    present = emu_present(emu)
    rep.check("%s: /real_follower/servo_counts == emulated presentPosition == target"
              % label,
              sc == present and present == expected,
              "servo_counts=%r emulator_present=%r target=%r"
              % (sc, present, expected))
    r_angles = js_angles_in_order(probe.real_joint_states)
    expected_angles = cal_counts_to_angles(cal, expected)
    if r_angles is not None:
        errs = [abs(a - b) for a, b in zip(r_angles, expected_angles)]
        rep.check("%s: /real_follower/joint_states == YAML mapping of servo_counts"
                  % label, max(errs) < 1e-9,
                  "maxerr=%.2e positions=%s"
                  % (max(errs), ["%.6f" % a for a in r_angles]))
        sim_err = max(abs(a - b) for a, b in zip(r_angles, sim_angles))
        rep.check("%s: real follower readback tracks sim follower (max |diff| <= %.3f rad)"
                  % (label, readback_tol), sim_err <= readback_tol,
                  "max|readback-sim|=%.5f rad; readback=%s sim=%s"
                  % (sim_err, ["%.5f" % a for a in r_angles],
                     ["%.5f" % a for a in sim_angles]))
    else:
        rep.check("%s: /real_follower/joint_states available" % label, False,
                  "no/incomplete message")
    if probe.target_counts is not None:
        tc2 = list(probe.target_counts.data)
        rep.check("%s: /real_follower/target_counts == targets sent to servos" % label,
                  tc2 == emu_now, "topic=%r emulator_target=%r" % (tc2, emu_now))
    return expected


def check_shutdown_hold(rep, emu, launch, label):
    """After SIGINT: torque still enabled, target retained, present == target."""
    log = launch.log_text()
    rep.check("%s: shutdown log says last target held and torque stays enabled" % label,
              "shutting down: holding last target, torque remains enabled" in log,
              "log line present" if "holding last target" in log else "missing")
    writes = list(emu.writes)
    syncs = [w for w in writes if w["instr"] == "SYNC_WRITE"]
    last = syncs[-1]
    last_targets = [last["targets"][str(i)] for i in range(1, 7)]
    torque = emu_torque(emu)
    present = emu_present(emu)
    target = emu_targets(emu)
    rep.check("%s: after shutdown torqueEnable remains 1 on all 6 servos" % label,
              torque == [1] * 6, "torque=%r" % torque)
    rep.check("%s: after shutdown targetPosition retains the last commanded target"
              % label, target == last_targets, "target=%r last=%r" % (target, last_targets))
    rep.check("%s: after shutdown presentPosition == last target (arm holds pose)"
              % label, present == last_targets, "present=%r target=%r"
              % (present, last_targets))
    rep.check("%s: no torque-disable (0x28=0) write ever occurred" % label,
              all(w["value"] == 1 for w in writes if w["instr"] == "WRITE"),
              "values=%r" % sorted(set(w["value"] for w in writes if w["instr"] == "WRITE")))
    return last_targets


def check_wall_stamp(rep, probe, label):
    js = probe.latest_real_js()
    if js is None:
        rep.check("%s: /real_follower/joint_states timestamp" % label, False,
                  "no message")
        return
    stamp_s = js[3] * 1e-9
    wall = time.time()
    ok = stamp_s > 1_000_000_000.0 and abs(stamp_s - wall) < 5.0
    rep.check("%s: /real_follower/joint_states stamped with wall time (bridge is "
              "wall-time, no use_sim_time)" % label, ok,
              "stamp=%.3f wall=%.3f" % (stamp_s, wall))


def check_sim_timing(rep, probe, label):
    clock = probe.sim_now()
    js = probe.latest_sim_js()
    if js is None or clock is None:
        rep.check("%s: sim /joint_states and /clock present" % label, False,
                  "js=%r clock=%r" % (js is not None, clock))
        return
    stamp_s = js[3] * 1e-9
    wall = time.time()
    lag = abs(stamp_s - clock)
    ok = (0.0 < stamp_s < 1_000_000.0) and lag < 0.5 and stamp_s < wall - 1_000_000.0
    rep.check("%s: sim /joint_states stamped with current sim time (/clock)" % label,
              ok, "stamp=%.6f clock=%.6f lag=%.3fs" % (stamp_s, clock, lag))


def parse_sim_urdf():
    """Return (edges, limits) from the installed simulation URDF."""
    path = find_sim_urdf()
    if not path:
        return None, None
    root = ET.parse(path).getroot()
    edges = []
    limits = {}
    for j in root.findall("joint"):
        edges.append((j.find("parent").attrib["link"], j.find("child").attrib["link"],
                      j.attrib["type"], j.attrib["name"]))
        if j.attrib["type"] == "revolute":
            lim = j.find("limit")
            if lim is not None:
                limits[j.attrib["name"]] = (float(lim.attrib["lower"]),
                                            float(lim.attrib["upper"]))
    return edges, limits


def check_tf(rep, probe, label, expect_sim):
    edges, limits = parse_sim_urdf()
    if edges is None:
        rep.check("%s: simulation URDF available for TF audit" % label, False,
                  "URDF not found")
        return
    tf = probe.tf_edges()
    missing = []
    wrong_parent = []
    wrong_source = []
    for parent, child, jtype, jname in edges:
        entries = tf.get(child, [])
        if not entries:
            missing.append(child)
            continue
        if len(entries) != 1 or entries[0][0] != parent:
            wrong_parent.append("%s <- %r" % (child, entries))
            continue
        want_source = "tf_static" if jtype == "fixed" else "tf"
        if entries[0][2] != want_source:
            wrong_source.append("%s:%s!=%s" % (child, entries[0][2], want_source))
    rep.check("%s: follower TF tree matches simulation URDF (parent + /tf vs /tf_static)"
              % label, not missing and not wrong_parent and not wrong_source,
              "missing=%r wrong_parent=%r wrong_source=%r"
              % (missing, wrong_parent[:3], wrong_source[:3]))
    leader_frames = [c for c in tf if c.startswith("leader/")]
    rep.check("%s: no leader/* TF frames (leader pipeline removed)" % label,
              not leader_frames, "leader frames=%r" % leader_frames[:3])
    if expect_sim:
        world_children = sorted(
            c for c, lst in tf.items() if any(p == "world" for p, _, _ in lst))
        rep.check("%s: world has exactly one root (base_link)" % label,
                  world_children == ["base_link"], "world children=%r" % world_children)
        # static world->base_link must be identity (URDF world_joint)
        rec = probe.latest_static.get("base_link")
        if rec is not None:
            tr = rec["transform"]
            err = max(abs(tr.translation.x), abs(tr.translation.y),
                      abs(tr.translation.z))
            rep.check("%s: static TF world->base_link is identity (URDF world_joint)"
                      % label, rec["parent"] == "world" and err < 1e-6,
                      "parent=%s xyz=(%.6f, %.6f, %.6f)" % (
                          rec["parent"], tr.translation.x, tr.translation.y,
                          tr.translation.z))
        # sim-time TF: newest dynamic transform stamp ~ /clock
        clock = probe.sim_now()
        stamps = []
        static_children = {c for c, lst in tf.items()
                           if any(src == "tf_static" for _, _, src in lst)}
        for child, rec in probe.latest_tf.items():
            if child not in static_children:
                stamps.append(rec["stamp_ns"])
        if stamps and clock is not None:
            newest = max(stamps) * 1e-9
            lag = abs(newest - clock)
            rep.check("%s: follower TF stamped in current sim time (lag<0.5 s)" % label,
                      newest < 1_000_000.0 and lag < 0.5,
                      "newest=%.6f clock=%.6f lag=%.3fs" % (newest, clock, lag))
        # tf2 reachability at latest and at the simulation joint-state stamp
        js = probe.latest_sim_js()
        try:
            ts = probe.lookup("world", "moving_jaw_so101_v1_link", None, timeout=0.5)
            rep.check("%s: tf2 world->moving_jaw_so101_v1_link reachable" % label,
                      True, "stamp=%.3f" % (stamp_ns(ts.header.stamp) * 1e-9))
        except Exception as exc:  # noqa: BLE001
            rep.check("%s: tf2 world->moving_jaw_so101_v1_link reachable" % label,
                      False, str(exc))
        if js is not None:
            # robot_state_publisher's TF can trail /joint_states by one frame
            # (~20 ms at 50 Hz), so querying exactly at the newest joint-state
            # stamp can race into "extrapolation into the future".  Query 50 ms
            # earlier: still sim time, but safely inside the TF buffer.
            at_ns = max(0, js[3] - 50_000_000)
            try:
                ts = probe.lookup("world", "moving_jaw_so101_v1_link",
                                  at_ns=at_ns, timeout=0.5)
                rep.check("%s: tf2 lookup at latest sim /joint_states stamp succeeds"
                          % label, True, "query=%.6f stamp=%.6f"
                          % (at_ns * 1e-9, stamp_ns(ts.header.stamp) * 1e-9))
            except Exception as exc:  # noqa: BLE001
                rep.check("%s: tf2 lookup at latest sim /joint_states stamp succeeds"
                          % label, False, str(exc))


def check_rates(rep, probe, label, expect_sim, leader_min=None):
    probe.spin(2.2)
    sim_rate = probe.rate_hz(probe.joint_states_history, 2.0)
    if expect_sim:
        rep.check("%s: sim /joint_states rate >= %.0f Hz" % (label, MIN_SIM_RATE_HZ),
                  sim_rate >= MIN_SIM_RATE_HZ, "measured %.1f Hz" % sim_rate)
        clock_rate = probe.rate_hz(probe.clock_history, 2.0)
        rep.check("%s: /clock rate >= %.0f Hz" % (label, MIN_CLOCK_RATE_HZ),
                  clock_rate >= MIN_CLOCK_RATE_HZ, "measured %.1f Hz" % clock_rate)
    tele = probe.rate_hz(probe.real_joint_states_history, 2.0)
    rep.check("%s: /real_follower/joint_states telemetry rate >= %.0f Hz"
              % (label, MIN_TELEMETRY_RATE_HZ), tele >= MIN_TELEMETRY_RATE_HZ,
              "measured %.1f Hz" % tele)
    counts = probe.rate_hz(probe.servo_counts_history, 2.0)
    rep.check("%s: /real_follower/servo_counts telemetry rate >= %.0f Hz"
              % (label, MIN_TELEMETRY_RATE_HZ), counts >= MIN_TELEMETRY_RATE_HZ,
              "measured %.1f Hz" % counts)
    tgt = probe.rate_hz(probe.target_counts_history, 2.0)
    rep.check("%s: /real_follower/target_counts rate (control loop) >= %.0f Hz"
              % (label, MIN_TARGET_RATE_HZ), tgt >= MIN_TARGET_RATE_HZ,
              "measured %.1f Hz" % tgt)


def check_topic_list(rep, label, present, absent, types=None):
    res = run_cmd(["ros2", "topic", "list", "-t"], timeout=20)
    if res.returncode != 0:
        rep.check("%s: ros2 topic list" % label, False,
                  (res.stderr or res.stdout or "").strip()[:200])
        return
    mapping = {}
    for line in (res.stdout or "").splitlines():
        m = re.match(r"^(\S+)\s+\[([^\]]+)\]", line.strip())
        if m:
            mapping[m.group(1)] = m.group(2)
    missing = [t for t in present if t not in mapping]
    unexpected = [t for t in absent if t in mapping]
    rep.check("%s: expected topics present" % label, not missing,
              "missing=%r" % missing)
    rep.check("%s: leader/obsolete topics absent" % label, not unexpected,
              "unexpected=%r" % unexpected)
    if types:
        bad_types = ["%s=%r(expected %s)" % (t, mapping.get(t), want)
                     for t, want in types.items() if mapping.get(t) != want]
        rep.check("%s: topic message types" % label, not bad_types,
                  "mismatches=%r" % bad_types)


# ---------------------------------------------------------------------------
# Camera helpers (task-7: real camera replaces the simulated wrist camera)
# ---------------------------------------------------------------------------
CAMERA_MIN_RATE_HZ = 5.0
CAMERA_SAMPLE_TOL = 35.0
MOCK_CAMERA_COLORS = {"tl": (220, 40, 40), "tr": (40, 200, 40),
                      "bl": (40, 40, 220), "br": (220, 220, 40)}


def make_camera_mock(path, width=640, height=480):
    """Create a recognizable synthetic 640x480 camera test image (runtime
    only, never committed): four coloured quadrants + white/black centre ring.

    Colours are chosen to be distinct from the mostly yellow/grey/black RViz
    scene so the mock feed can also be detected in a full-screen screenshot.
    Returns a dict with sample coordinates and the expected colours (used to
    verify pixel content AND orientation of the published image)."""
    from PIL import Image as PILImage, ImageDraw

    img = PILImage.new("RGB", (width, height))
    draw = ImageDraw.Draw(img)
    hw, hh = width // 2, height // 2
    red, green, blue, yellow = (MOCK_CAMERA_COLORS[k] for k in ("tl", "tr", "bl", "br"))
    draw.rectangle([0, 0, hw - 1, hh - 1], fill=red)
    draw.rectangle([hw, 0, width - 1, hh - 1], fill=green)
    draw.rectangle([0, hh, hw - 1, height - 1], fill=blue)
    draw.rectangle([hw, hh, width - 1, height - 1], fill=yellow)
    cx, cy = width // 2, height // 2
    draw.rectangle([cx - 60, cy - 60, cx + 59, cy + 59], fill=(245, 245, 245))
    draw.rectangle([cx - 25, cy - 25, cx + 24, cy + 24], fill=(10, 10, 10))
    img.save(path, format="PNG")
    samples = [
        ("TL red", 100, 100, red),
        ("TR green", width - 100, 100, green),
        ("BL blue", 100, height - 100, blue),
        ("BR yellow", width - 100, height - 100, yellow),
        ("center white", cx, cy - 42, (245, 245, 245)),
        ("center black", cx, cy, (10, 10, 10)),
    ]
    return {"path": path, "width": width, "height": height, "samples": samples}


def camera_msg_to_rgb(msg):
    """sensor_msgs/Image (rgb8) -> HxWx3 uint8 numpy array (None if malformed)."""
    import numpy as np
    if msg.encoding != "rgb8" or msg.step < msg.width * 3:
        return None
    raw = np.frombuffer(bytes(msg.data), dtype=np.uint8)
    if raw.size < msg.step * msg.height:
        return None
    rows = raw[:msg.step * msg.height].reshape(msg.height, msg.step)
    return rows[:, :msg.width * 3].reshape(msg.height, msg.width, 3)


def check_camera_present(rep, probe, label, mock):
    """Assert /real_camera/image_raw + camera_info: format, content, timing, rate."""
    img = probe.camera_image
    info = probe.camera_info
    if img is None:
        rep.check("%s: /real_camera/image_raw received" % label, False, "no message")
        return None
    fmt_ok = (img.encoding == "rgb8" and img.width == 640 and img.height == 480
              and int(img.is_bigendian) == 0 and img.step == img.width * 3
              and len(img.data) == img.width * img.height * 3)
    rep.check("%s: /real_camera/image_raw is rgb8 640x480, step=1920, bigendian=0, "
              "data=921600 bytes" % label, fmt_ok,
              "encoding=%s %dx%d step=%d bigendian=%d bytes=%d"
              % (img.encoding, img.width, img.height, img.step,
                 int(img.is_bigendian), len(img.data)))
    rep.check("%s: image frame_id == wrist_camera_link" % label,
              img.header.frame_id == "wrist_camera_link",
              "frame_id=%r" % img.header.frame_id)
    arr = camera_msg_to_rgb(img)
    if arr is None:
        rep.check("%s: image payload decodes as rgb8" % label, False,
                  "encoding=%r step=%d" % (img.encoding, img.step))
    else:
        worst = 0.0
        details = []
        for name, x, y, expected in mock["samples"]:
            half = 10
            patch = arr[y - half:y + half, x - half:x + half].astype(float)
            mean = patch.reshape(-1, 3).mean(axis=0)
            diff = max(abs(mean[k] - expected[k]) for k in range(3))
            worst = max(worst, diff)
            details.append("%s exp=%s got=(%.0f,%.0f,%.0f)" % (
                name, expected, mean[0], mean[1], mean[2]))
        rep.check("%s: published image pixels match the mock quadrants/markers "
                  "(orientation + colour; max channel mean diff <= %.0f)"
                  % (label, CAMERA_SAMPLE_TOL), worst <= CAMERA_SAMPLE_TOL,
                  "worst=%.1f; %s" % (worst, "; ".join(details)))
    if info is None:
        rep.check("%s: /real_camera/camera_info received" % label, False, "no message")
    else:
        rep.check("%s: camera_info 640x480, frame_id wrist_camera_link" % label,
                  info.width == 640 and info.height == 480
                  and info.header.frame_id == "wrist_camera_link",
                  "width=%d height=%d frame_id=%r"
                  % (info.width, info.height, info.header.frame_id))
        ds = stamp_ns(info.header.stamp) - stamp_ns(img.header.stamp)
        rep.check("%s: camera_info stamp matches image stamp" % label,
                  abs(ds) <= 200_000_000, "delta=%.3fs" % (ds * 1e-9))
        st = stamp_ns(img.header.stamp) * 1e-9
        wall = time.time()
        rep.check("%s: camera image/info stamped with system (wall) time, current"
                  % label, st > 1_000_000_000.0 and abs(st - wall) < 5.0,
                  "stamp=%.3f wall=%.3f" % (st, wall))
    probe.spin(2.1)
    rate = probe.rate_hz(probe.camera_image_history, 2.0)
    info_rate = probe.rate_hz(probe.camera_info_history, 2.0)
    rep.check("%s: /real_camera/image_raw rate >= %.0f Hz (requested 30 fps)"
              % (label, CAMERA_MIN_RATE_HZ), rate >= CAMERA_MIN_RATE_HZ,
              "measured image %.1f Hz, camera_info %.1f Hz" % (rate, info_rate))
    rep.check("%s: /real_camera/camera_info rate >= %.0f Hz"
              % (label, CAMERA_MIN_RATE_HZ), info_rate >= CAMERA_MIN_RATE_HZ,
              "measured %.1f Hz" % info_rate)
    return arr


def check_no_sim_camera(rep, probe, launch, label, description, check_topics=True):
    """Assert the simulated wrist camera is fully disabled while its links/TF
    stay in the model, and the launch log has no wrist-camera plugin errors."""
    # NOTE: no node of ours subscribes to /wrist_camera/*, so an absent topic
    # in `ros2 topic list` proves no publisher (sim camera plugin) exists.
    if check_topics:
        res = run_cmd(["ros2", "topic", "list", "-t"], timeout=20)
        bad = [ln.strip() for ln in (res.stdout or "").splitlines()
               if "/wrist_camera" in ln]
        rep.check("%s: /wrist_camera/* topics absent from ros2 topic list "
                  "(no simulated camera publisher)" % label,
                  not bad, "found=%r" % bad[:4])
        res2 = run_cmd(["ros2", "topic", "list"], timeout=20)
        all_topics = [ln.strip() for ln in (res2.stdout or "").splitlines()]
        rep.check("%s: /real_camera/image_raw + camera_info are the only camera "
                  "topics listed" % label,
                  "/real_camera/image_raw" in all_topics
                  and "/real_camera/camera_info" in all_topics,
                  "camera topics=%r" % [t for t in all_topics if "camera" in t])
    desc = description or ""
    sensor = bool(re.search(r'<sensor\b[^>]*\bname="wrist_camera"', desc))
    # NOTE: the URDF comments mention "gazebo_ros_camera" too; require an
    # actual <plugin> / libgazebo_ros_camera.so reference, not a comment.
    plugin = ("libgazebo_ros_camera" in desc
              or bool(re.search(r'<plugin\b[^>]*camera', desc)))
    rep.check("%s: /robot_description has NO wrist camera <sensor>/plugin "
              "(spawned+RSP URDF is the patched one)" % label,
              not sensor and not plugin,
              "sensor=%r plugin=%r" % (sensor, plugin))
    rep.check("%s: /robot_description still keeps wrist_camera_link + "
              "wrist_camera_mount_link (meshes/model kept)" % label,
              '<link name="wrist_camera_link"' in desc
              and '<link name="wrist_camera_mount_link"' in desc,
              "links_present=%r/%r" % ('<link name="wrist_camera_link"' in desc,
                                       '<link name="wrist_camera_mount_link"' in desc))
    tf = probe.tf_edges()
    rep.check("%s: wrist camera links still in TF tree (mount + camera link)" % label,
              "wrist_camera_mount_link" in tf and "wrist_camera_link" in tf,
              "mount=%r link=%r" % ("wrist_camera_mount_link" in tf,
                                    "wrist_camera_link" in tf))
    log = launch.log_text() if launch is not None else ""
    bad_lines = [ln for ln in log.splitlines()
                 if re.search(r"gazebo_ros_camera|libgazebo_ros_camera|"
                              r"/wrist_camera/(image_raw|camera_info)|"
                              r"wrist_camera[^\n]*(error|fail|plugin)", ln,
                              re.IGNORECASE)]
    rep.check("%s: launch log has no wrist-camera plugin/topic errors" % label,
              not bad_lines, "lines=%r" % bad_lines[:2])


def check_rviz_config(rep, path, label):
    """Validate the installed RViz config: Image display -> real camera,
    RobotModel -> /robot_description, no simulated-camera topic references."""
    if not path or not os.path.isfile(path):
        rep.check("%s: RViz config installed (%s)" % (label, path), False, "not found")
        return
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    data = yaml.safe_load(text)
    vm = (data or {}).get("Visualization Manager", {}) or {}
    displays = vm.get("Displays", []) or []
    images = [d for d in displays if d.get("Class") == "rviz_default_plugins/Image"]
    robots = [d for d in displays if d.get("Class") == "rviz_default_plugins/RobotModel"]
    tfs = [d for d in displays if d.get("Class") == "rviz_default_plugins/TF"]
    grids = [d for d in displays if d.get("Class") == "rviz_default_plugins/Grid"]

    def topic_value(entry, key):
        t = entry.get(key)
        if isinstance(t, dict):
            return t.get("Value")
        return t

    image_topic = topic_value(images[0], "Topic") if images else None
    image_name = images[0].get("Name") if images else None
    robot_topic = topic_value(robots[0], "Description Topic") if robots else None
    fixed = (vm.get("Global Options") or {}).get("Fixed Frame")
    rep.check("%s: RViz config has exactly one Image display -> /real_camera/image_raw"
              % label, len(images) == 1 and image_topic == "/real_camera/image_raw",
              "image_displays=%d topic=%r name=%r" % (len(images), image_topic, image_name))
    rep.check("%s: RViz RobotModel -> /robot_description (model kept)" % label,
              len(robots) == 1 and robot_topic == "/robot_description",
              "robot_model_displays=%d topic=%r" % (len(robots), robot_topic))
    rep.check("%s: RViz fixed frame world, TF + Grid displays present" % label,
              fixed == "world" and len(tfs) >= 1 and len(grids) >= 1,
              "fixed=%r tf=%d grid=%d" % (fixed, len(tfs), len(grids)))
    rep.check("%s: RViz config has no /wrist_camera/* topic references" % label,
              "/wrist_camera/" not in text,
              "found=%r" % [ln.strip() for ln in text.splitlines()
                            if "/wrist_camera/" in ln][:2])


def screenshot_mock_color_counts(png_path):
    """Count red/green/blue-ish pixels in an RViz screenshot to detect whether
    the mock camera quadrants are actually displayed in the Image panel."""
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(png_path).convert("RGB")).astype(int)
    r, g, b = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    return {
        "red": int(((r > 150) & (g < 90) & (b < 90)).sum()),
        "green": int(((g > 150) & (r < 90) & (b < 90)).sum()),
        "blue": int(((b > 150) & (r < 90) & (g < 90)).sum()),
    }


def check_camera_udev(rep, prefix):
    """Check udev rule + installer script (source and installed); never writes /etc."""
    ws = resolve_paper_ws()
    src_dirs = [os.path.join(ws, "src", "real", "bring_up")]
    staging = os.path.join(os.path.dirname(ws), "Paper-dsh工作区", ".scratch",
                           "real-src", "bring_up")
    if os.path.isdir(staging):
        src_dirs.insert(0, staging)
    inst_dir = os.path.join(prefix, "share", "real_bring_up") if prefix else None

    def find_file(*rel):
        cands = [os.path.join(d, *rel) for d in src_dirs]
        if inst_dir:
            cands.append(os.path.join(inst_dir, *rel))
        return next((c for c in cands if os.path.isfile(c)), None)

    rule_path = find_file("udev", "99-soarm101-camera.rules")
    rep.check("udev: 99-soarm101-camera.rules present (source or installed)",
              bool(rule_path), rule_path or "not found")
    if rule_path:
        with open(rule_path, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        active = [ln.strip() for ln in lines
                  if ln.strip() and not ln.strip().startswith("#")]
        rule = next((ln for ln in active
                     if 'SYMLINK+="soarm101-camera"' in ln), None)
        need = ['SUBSYSTEM=="video4linux"', 'KERNEL=="video*"',
                'ATTR{index}=="0"', 'ATTRS{idVendor}=="05a3"',
                'ATTRS{idProduct}=="9230"', 'ATTRS{serial}=="USB2.0_CAM1"',
                'MODE="0666"', 'GROUP="video"', 'SYMLINK+="soarm101-camera"']
        missing = [n for n in need if rule is None or n not in rule]
        rep.check("udev: active rule binds video4linux index0 05a3:9230 "
                  "serial USB2.0_CAM1 -> SYMLINK soarm101-camera (MODE 0666/group video)",
                  rule is not None and not missing,
                  "missing=%r" % missing if missing else "rule=%s" % (rule or ""))
        rep.check("udev: rule does not touch the serial follower/leader rule or "
                  "bind soarm101-follower/leader",
                  all("soarm101-follower" not in ln and "soarm101-leader" not in ln
                      and "99-soarm101.rules" not in ln for ln in active),
                  "active_lines=%d" % len(active))
        alt = [ln.strip() for ln in lines
               if ln.strip().startswith("#") and 'KERNELS=="' in ln
               and 'soarm101-camera' in ln]
        rep.check("udev: commented USB-port alternative rule documented",
                  bool(alt), "alternatives=%d" % len(alt))

    script_path = find_file("scripts", "setup_camera_udev.sh")
    rep.check("udev: scripts/setup_camera_udev.sh present (source or installed)",
              bool(script_path), script_path or "not found")
    if script_path:
        syn = run_cmd(["bash", "-n", script_path], timeout=15)
        rep.check("udev: setup_camera_udev.sh passes bash -n", syn.returncode == 0,
                  (syn.stderr or "").strip()[:200] or "syntax ok")
        with open(script_path, "r", encoding="utf-8") as fh:
            stext = fh.read()
        checks = [
            ("installs /etc/udev/rules.d/99-soarm101-camera.rules",
             "99-soarm101-camera.rules" in stext and "/etc/udev/rules.d" in stext),
            ("reloads rules (udevadm control --reload-rules)",
             "udevadm control --reload-rules" in stext),
            ("triggers video4linux (udevadm trigger --subsystem-match=video4linux)",
             "udevadm trigger" in stext and "video4linux" in stext),
            ("verifies /dev/soarm101-camera symlink",
             "/dev/soarm101-camera" in stext),
            ("checks root (EUID/root guard)", "EUID" in stext or "root" in stext),
            ("never writes/removes the serial 99-soarm101.rules (only mentions it)",
             re.search(r"(?:install|cp|mv|rm|tee)\b[^\n]*99-soarm101\.rules"
                       r"|>>?\s*[^\n]*99-soarm101\.rules", stext) is None),
        ]
        for name, ok in checks:
            rep.check("udev: script %s" % name, ok, "static check")
        # Never modify /etc from the harness: only run a dry-run if supported.
        target = "/etc/udev/rules.d/99-soarm101-camera.rules"
        existed_before = os.path.exists(target)
        if "--dry-run" in stext:
            dr = run_cmd(["bash", script_path, "--dry-run"], timeout=20)
            out = (dr.stdout or "") + (dr.stderr or "")
            rep.check("udev: setup_camera_udev.sh --dry-run exits 0 and names the "
                      "rule target", dr.returncode == 0 and target in out,
                      "rc=%d out=%r" % (dr.returncode, out.strip()[:220]))
        else:
            rep.check("udev: setup_camera_udev.sh supports --dry-run (documented)",
                      False, "--dry-run not found in script", skipped=True)
        rep.check("udev: harness did not modify /etc in this session",
                  os.path.exists(target) == existed_before,
                  "target_existed_before=%r" % existed_before)
        rep.note("udev install NOT executed in this session (requires root on the host: "
                 "sudo bash scripts/setup_camera_udev.sh)")


# ---------------------------------------------------------------------------
# Scenario: build / install / calibration resources
# ---------------------------------------------------------------------------
def scenario_build(rep, args):
    rep.section("build / install / calibration resource check")
    ws = resolve_paper_ws()
    rep.note("PAPER_WS=%s ROS_DISTRO=%s HOME=%s" % (
        ws, os.environ.get("ROS_DISTRO", "?"), os.environ.get("HOME", "?")))
    prefix, err = pkg_prefix("real_bring_up")
    rep.check("real_bring_up package installed (ros2 pkg prefix)", bool(prefix),
              prefix or err)
    bring_prefix, bring_err = pkg_prefix("bring_up")
    rep.check("simulation package bring_up installed", bool(bring_prefix),
              bring_prefix or bring_err)
    if prefix:
        exe = os.path.join(prefix, "lib", "real_bring_up", "follower_bridge")
        rep.check("follower_bridge executable installed", os.path.isfile(exe)
                  and os.access(exe, os.X_OK), exe)
        cam_exe = os.path.join(prefix, "lib", "real_bring_up", "real_camera")
        rep.check("real_camera executable installed", os.path.isfile(cam_exe)
                  and os.access(cam_exe, os.X_OK), cam_exe)
        for rel in [("launch", "bring_up.launch.py"),
                    ("config", "follower_calibration.yaml"),
                    ("config", "so101_real.rviz"),
                    ("docs", "CALIBRATION.md")]:
            path = os.path.join(prefix, "share", "real_bring_up", *rel)
            rep.check("installed resource share/real_bring_up/%s" % "/".join(rel),
                      os.path.isfile(path), path)
    if bring_prefix:
        for rel in [("launch", "bring_up.launch.py"),
                    ("config", "so101.rviz"),
                    ("robot", "so101_new_calib_camera.urdf")]:
            path = os.path.join(bring_prefix, "share", "bring_up", *rel)
            rep.check("installed simulation resource share/bring_up/%s" % "/".join(rel),
                      os.path.isfile(path), path)

    # The launch file actually used by `ros2 launch` is the installed one (in
    # the overlay it is a symlink to the staging source); prefer its realpath.
    inst_launch = installed_share_file("real_bring_up", "launch", "bring_up.launch.py")
    cands = []
    if inst_launch:
        cands.append(os.path.realpath(inst_launch))
    cands += [os.path.join(ws, "src", "real", "bring_up", "launch",
                           "bring_up.launch.py"),
              os.path.join(os.path.dirname(ws), "Paper-dsh工作区", ".scratch",
                           "real-src", "bring_up", "launch", "bring_up.launch.py")]
    launch_src = next((c for c in cands if c and os.path.isfile(c)), None)
    if launch_src:
        # compile() in memory: never writes __pycache__ into a read-only tree.
        py = run_cmd([sys.executable, "-c",
                      "import sys; compile(open(sys.argv[1], encoding='utf-8').read(), "
                      "sys.argv[1], 'exec')", launch_src], timeout=30)
        rep.check("launch/bring_up.launch.py compiles", py.returncode == 0,
                  (py.stderr or "").strip()[-300:] or launch_src)
    else:
        rep.check("launch/bring_up.launch.py found", False, "not found")

    # --- camera: RViz config, udev deliverables, launch URDF patch ----------
    rviz_path = installed_share_file("real_bring_up", "config", "so101_real.rviz")
    check_rviz_config(rep, rviz_path, "build")
    if launch_src:
        with open(launch_src, "r", encoding="utf-8") as fh:
            launch_text = fh.read()
        cam_args = ["camera_device", "camera_width", "camera_height", "camera_fps",
                    "camera_frame_id", "camera_transform", "camera_mock_image",
                    "sim_urdf"]
        missing_args = [a for a in cam_args
                        if ("'%s'" % a) not in launch_text and ('"%s"' % a) not in launch_text]
        rep.check("launch declares camera args %r" % cam_args, not missing_args,
                  "missing=%r" % missing_args)
        rep.check("launch uses real_bring_up config/so101_real.rviz for RViz",
                  "so101_real.rviz" in launch_text, "reference present")
        rep.check("launch forces simulation include rviz:=false + patched urdf",
                  "'rviz': 'false'" in launch_text and "'urdf': patched_urdf" in launch_text,
                  "static check")
        rep.check("launch removes the wrist camera sensor before spawning",
                  "wrist_camera" in launch_text and "sensor" in launch_text
                  and "_patched_urdf_without_wrist_camera" in launch_text,
                  "static check")
        # Unit-test the launch file's URDF patcher in isolation (no Gazebo).
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("real_bringup_launch", launch_src)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            sim_urdf = find_sim_urdf()
            if sim_urdf is None:
                rep.check("launch URDF patcher unit test: sim URDF available", False,
                          "sim URDF not found")
            else:
                with open(sim_urdf, "r", encoding="utf-8") as fh:
                    orig = fh.read()
                patched_path = mod._patched_urdf_without_wrist_camera(sim_urdf)
                with open(patched_path, "r", encoding="utf-8") as fh:
                    patched = fh.read()
                cam_sensor = bool(re.search(r'<sensor\b[^>]*\bname="wrist_camera"', patched))
                plugin = ("libgazebo_ros_camera" in patched
                          or bool(re.search(r'<plugin\b[^>]*camera', patched)))
                block = "gazebo reference=\"wrist_camera_link\""
                orig_blocks = orig.count(block)
                patched_blocks = patched.count(block)
                try:
                    ET.fromstring(patched)
                    xml_ok = True
                except Exception:
                    xml_ok = False
                links_ok = ('<link name="wrist_camera_link"' in patched
                            and '<link name="wrist_camera_mount_link"' in patched)
                joints_ok = ('wrist_camera_joint' in patched
                             and 'wrist_camera_mount_joint' in patched)
                other_sensors = bool(re.search(r'<sensor\b', patched))
                rep.check("launch URDF patcher: removes wrist_camera sensor+plugin, "
                          "valid XML, keeps wrist camera links/joints and other gazebo blocks",
                          (not cam_sensor) and (not plugin) and xml_ok and links_ok
                          and joints_ok and patched_blocks == orig_blocks - 1,
                          "sensor=%r plugin=%r xml=%r links=%r joints=%r blocks %d->%d"
                          % (cam_sensor, plugin, xml_ok, links_ok, joints_ok,
                             orig_blocks, patched_blocks))
                rep.check("launch URDF patcher: no other <sensor> introduced/left",
                          not other_sensors, "sensor_tags=%r" % other_sensors)
                # Negative test: an already-patched URDF (no camera block) must be
                # rejected clearly instead of launching with a camera / silently.
                try:
                    mod._patched_urdf_without_wrist_camera(patched_path)
                    rejected = False
                    err = "no exception"
                except RuntimeError as exc:
                    rejected = True
                    err = str(exc)[:120]
                rep.check("launch URDF patcher: rejects URDF without a wrist camera "
                          "sensor block with a clear error", rejected, err)
                try:
                    os.remove(patched_path)
                except OSError:
                    pass
        except Exception as exc:  # noqa: BLE001
            rep.check("launch URDF patcher unit test", False,
                      "%s: %s" % (type(exc).__name__, exc))

    check_camera_udev(rep, prefix)

    # --- calibration YAML vs independent endpoint derivation ---------------
    cal_path = find_calibration_yaml()
    rep.check("follower calibration YAML found", bool(cal_path), cal_path or "not found")
    cal = None
    if cal_path:
        rep.note("calibration YAML used for checks: %s" % cal_path)
        try:
            cal = load_calibration(cal_path)
            rep.check("follower calibration YAML parses (6-entry arrays)", True,
                      cal_path)
        except Exception as exc:  # noqa: BLE001
            rep.check("follower calibration YAML parses (6-entry arrays)", False,
                      str(exc))
        if cal is not None:
            sign_ok = all(abs(a - b) < 1e-9 for a, b in zip(cal["signs"],
                                                             PHYSICAL_SIGNS))
            rep.check("calibration signs == physical direction check [+,+,+,+,+,+]", sign_ok,
                      "yaml=%r expected=%r (endpoint JSON had %r; M2/M3 were wrong)"
                      % (cal["signs"], PHYSICAL_SIGNS, ENDPOINT_SIGNS))
            cpr = cal["counts_per_radian"]
            diff_unrounded = [abs(a - b) for a, b in zip(cpr, ENDPOINT_CPR)]
            diff_rounded = [abs(a - b) for a, b in zip(cpr, ENDPOINT_ROUNDED_CPR)]
            ok_unrounded = max(diff_unrounded) < 1e-6
            ok_rounded = max(diff_rounded) < 1e-3
            rep.check("calibration counts_per_radian == unrounded endpoint spans "
                      "(or JSON-rounded scale)", ok_unrounded or ok_rounded,
                      "yaml=%s derived=%s maxdiff_unrounded=%.2e"
                      % (["%.9f" % v for v in cpr], ["%.9f" % v for v in ENDPOINT_CPR],
                         max(diff_unrounded)))
            rep.check("calibration reference_counts == 2048 and reference_angles == 0",
                      all(abs(v - ZERO_COUNT) < 1e-9 for v in cal["reference_counts"])
                      and all(abs(v) < 1e-9 for v in cal["reference_angles"]),
                      "ref_counts=%r ref_angles=%r" % (cal["reference_counts"],
                                                       cal["reference_angles"]))
            if cal["expected_position_corrections"] is not None:
                rep.check("calibration expected_position_corrections == endpoint newCorr "
                          "%r" % (ENDPOINT_CORRECTIONS,),
                          list(cal["expected_position_corrections"])
                          == ENDPOINT_CORRECTIONS,
                          "yaml=%r" % cal["expected_position_corrections"])
            else:
                rep.check("calibration expected_position_corrections present in YAML",
                          False, "missing")
            rep.note("calibration: signs=%r cpr=%r corrections=%r"
                     % (cal["signs"], cpr,
                        cal["expected_position_corrections"]))

    # --- cross-check constants against the live endpoint JSON files --------
    endpoint_json, limits_json = find_endpoint_json("follower")
    if endpoint_json:
        try:
            with open(endpoint_json, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            rows = {int(r["id"]): r for r in data["rows"]}
            signs_live, cpr_live, corr_live = [], [], []
            for row in ENDPOINT_ROWS:
                rid = row[0]
                r = rows[rid]
                span = r["measuredMax"] - r["measuredMin"]
                cpr_live.append(span / (r["upper"] - r["lower"]))
                signs_live.append(int(r["sign"]))
                corr_live.append(int(r["newCorr"]))
            ok = (signs_live == ENDPOINT_SIGNS
                  and max(abs(a - b) for a, b in zip(cpr_live, ENDPOINT_CPR)) < 1e-6
                  and corr_live == ENDPOINT_CORRECTIONS)
            rep.check("harness reference constants match live %s"
                      % os.path.basename(endpoint_json), ok,
                      "signs=%r cpr=%s corr=%r"
                      % (signs_live, ["%.9f" % v for v in cpr_live], corr_live))
        except Exception as exc:  # noqa: BLE001
            rep.check("harness reference constants match live endpoint JSON", False,
                      "%s: %s" % (type(exc).__name__, exc))
    else:
        rep.note("endpoint-follower JSON not found in workspace; using built-in "
                 "reference constants")
    if limits_json:
        try:
            with open(limits_json, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            live = [(int(data["joints"][str(i)]["measuredMin"]),
                     int(data["joints"][str(i)]["measuredMax"])) for i in range(1, 7)]
            rep.check("harness EEPROM limits match live %s" % os.path.basename(limits_json),
                      live == ENDPOINT_EEPROM_LIMITS,
                      "live=%r expected=%r" % (live, ENDPOINT_EEPROM_LIMITS))
        except Exception as exc:  # noqa: BLE001
            rep.check("harness EEPROM limits match limits-follower.json", False,
                      "%s: %s" % (type(exc).__name__, exc))

    for tool in ("gzserver", "ros2"):
        rep.check("tool available: %s" % tool, bool(shutil.which(tool)),
                  shutil.which(tool) or "not in PATH")


# ---------------------------------------------------------------------------
# Scenario: fixture cross-check
# ---------------------------------------------------------------------------
def load_fixture(path):
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict) or "poses" not in data:
        raise ValueError("fixture has no 'poses' list")
    return data


def scenario_fixture(rep, args):
    rep.section("expected-target fixture cross-check (own oracle vs fixture)")
    path = find_fixture()
    if not path:
        rep.check("follower_expected_targets.yaml available", False,
                  "not found (model-calib deliverable)", skipped=True)
        return
    rep.note("fixture=%s" % path)
    try:
        data = load_fixture(path)
    except Exception as exc:  # noqa: BLE001
        rep.check("fixture parses", False, str(exc))
        return
    rep.check("fixture parses with poses list", True,
              "poses=%d" % len(data["poses"]))
    cal_fix = data.get("calibration", {})
    # Own reference data (endpoint-derived zero/scale constants + physical signs).
    signs, cpr = PHYSICAL_SIGNS, ENDPOINT_CPR
    refs = [ZERO_COUNT] * 6
    refa = [0.0] * 6
    limits = ENDPOINT_EEPROM_LIMITS
    if cal_fix:
        ok_cal = (cal_fix.get("signs") == signs
                  and max(abs(a - b) for a, b in zip(cal_fix.get("counts_per_radian", []),
                                                     cpr)) < 1e-6
                  and cal_fix.get("reference_counts") == refs
                  and cal_fix.get("reference_angles") == refa
                  and cal_fix.get("eeprom_min_counts") == [lo for lo, _ in limits]
                  and cal_fix.get("eeprom_max_counts") == [hi for _, hi in limits])
        rep.check("fixture calibration section == harness physical-sign constants",
                  ok_cal, "fixture signs=%r cpr=%r" % (cal_fix.get("signs"),
                                                       cal_fix.get("counts_per_radian")))
    bad = []
    for pose in data["poses"]:
        name = pose.get("name", "?")
        joints = pose["joints"]
        targets, clipped = oracle_targets(joints, signs, cpr, refs, refa, limits)
        if targets != list(pose.get("target_counts", [])):
            bad.append("%s targets own=%r fixture=%r" % (name, targets,
                                                         pose.get("target_counts")))
        if any(clipped) != bool(pose.get("clipped")):
            bad.append("%s clipped own=%r fixture=%r" % (name, any(clipped),
                                                         pose.get("clipped")))
        # raw targets sanity (only when present)
        if "raw_targets" in pose:
            raws = [refs[i] + signs[i] * (joints[i] - refa[i]) * cpr[i]
                    for i in range(6)]
            if max(abs(a - b) for a, b in zip(raws, pose["raw_targets"])) > 1e-6:
                bad.append("%s raw own=%r fixture=%r" % (name, raws,
                                                         pose["raw_targets"]))
    rep.check("all fixture poses match harness oracle exactly (%d poses)"
              % len(data["poses"]), not bad, "; ".join(bad[:3]))
    # Fixture target counts for the E2E scenarios must match the YAML calibration.
    cal_path = find_calibration_yaml()
    if cal_path:
        try:
            cal = load_calibration(cal_path)
            bad2 = []
            for pose in data["poses"]:
                targets, _ = cal_oracle(cal, pose["joints"])
                if targets != list(pose["target_counts"]):
                    bad2.append("%s cal=%r fixture=%r" % (pose.get("name"), targets,
                                                          pose["target_counts"]))
            rep.check("fixture targets equal oracle applied with installed calibration YAML",
                      not bad2, "; ".join(bad2[:3]))
        except Exception as exc:  # noqa: BLE001
            rep.check("installed calibration YAML usable for fixture check", False,
                      str(exc))
    for pose in data["poses"]:
        rep.note("fixture pose %-20s joints=%s -> targets=%s clipped=%s"
                 % (pose.get("name"), pose.get("joints"), pose.get("target_counts"),
                    pose.get("clipped")))


# ---------------------------------------------------------------------------
# Scenario: bridge-only with synthetic /joint_states (deterministic)
# ---------------------------------------------------------------------------
def _bridge_only_run(rep, cal, cal_path, poses, order, logs_dir, mode, tag,
                     hold_s=2.0, full=True):
    """One bridge-only pass: follower_bridge + PTY emulator (ch343/immediate)."""
    if not all(n in poses for n in order):
        rep.check("%s: fixture has required poses" % tag, False,
                  "missing=%r" % [n for n in order if n not in poses])
        return
    emu_log = os.path.join(logs_dir, "%s_emulator.jsonl" % tag.replace("(", "_").replace(")", ""))
    ctrl_path = os.path.join(logs_dir, "%s_control.json" % tag.replace("(", "_").replace(")", ""))
    state_path = os.path.join(logs_dir, "%s_state.json" % tag.replace("(", "_").replace(")", ""))
    log_path = os.path.join(logs_dir, "%s_node.log" % tag.replace("(", "_").replace(")", ""))
    for p in (emu_log, log_path):
        rep.artifact("logs", p)
    with open(ctrl_path, "w", encoding="utf-8") as fh:
        json.dump({"present": {str(i + 1): c for i, c in enumerate(INITIAL_PRESENT)}},
                  fh)
    emu = FollowerEmulator(mode=mode, counts=INITIAL_PRESENT, log_path=emu_log,
                           state_path=state_path, control_file=ctrl_path).start()
    probe = Probe("so101_verify_probe_bridge_%s" % mode)
    cmd = ["ros2", "run", "real_bring_up", "follower_bridge", "--ros-args",
           "--params-file", cal_path,
           "-p", "port:=" + emu.slave_path,
           "-p", "rate_hz:=50.0",
           "-p", "telemetry_rate_hz:=10.0"]
    launch = LaunchProcess(cmd=cmd, log_path=log_path)
    try:
        # 1) preflight + seeding + torque enable (no /joint_states yet)
        wait_emulator(rep, probe, launch,
                      lambda: emu_ready(emu) and len(emu.writes) >= 7,
                      WAIT_BRIDGE_S,
                      "%s: preflight completes, all 6 servos seeded and torque "
                      "enabled" % tag, "seed+torque enable")
        rep.check("%s: no /joint_states published yet" % tag,
                  probe.joint_states_count == 0,
                  "joint_states_count=%d" % probe.joint_states_count)
        # 2) hold with no sim input: no motion, no tracking writes
        probe.spin(hold_s)
        written = list(emu.writes)
        syncs = [w for w in written if w["instr"] == "SYNC_WRITE"]
        torque = [w for w in written if w["instr"] == "WRITE"]
        rep.check("%s: before first /joint_states only the seed target (== present) "
                  "was written; no motion" % tag,
                  emu_present(emu) == INITIAL_PRESENT
                  and emu_targets(emu) == INITIAL_PRESENT
                  and len(syncs) == 1 and len(torque) == 6,
                  "present=%r target=%r sync_writes=%d torque_writes=%d"
                  % (emu_present(emu), emu_targets(emu), len(syncs), len(torque)))
        rjs = probe.real_joint_states
        rep.check("%s: /real_follower/joint_states readback == mapping(initial "
                  "present) while holding" % tag,
                  rjs is not None and js_angles_in_order(rjs) is not None
                  and max(abs(a - b) for a, b in zip(
                      js_angles_in_order(rjs),
                      cal_counts_to_angles(cal, INITIAL_PRESENT))) < 1e-9,
                  "readback=%r" % (list(rjs.position) if rjs else None))
        rep.check("%s: /real_follower/target_counts reports the seed targets" % tag,
                  probe.target_counts is not None
                  and list(probe.target_counts.data) == INITIAL_PRESENT,
                  "target_counts=%r" % (list(probe.target_counts.data)
                                        if probe.target_counts else None))
        check_seed_before_torque(rep, emu, tag, INITIAL_PRESENT)
        check_preflight(rep, launch, tag, expect_sim=False)

        # 3) drive the synthetic sim follower through fixture poses
        for name in order:
            pose = poses[name]
            joints = [float(v) for v in pose["joints"]]
            fixture_target = [int(v) for v in pose["target_counts"]]
            clipped = bool(pose.get("clipped"))
            probe.publish_sim_for(joints, 0.65, rate_hz=50.0)
            probe.spin(0.25)
            check_tracking_state(rep, probe, emu, cal, "%s[%s]" % (tag, name),
                                 expect_sim=False, fixture_target=fixture_target,
                                 readback_tol=0.02 if clipped else 0.01)
            got = emu_targets(emu)
            rep.check("%s[%s]: written targets == fixture target_counts %r"
                      % (tag, name, fixture_target), got == fixture_target,
                      "written=%r" % got)

        if full:
            # 4) synthetic follower stalls -> bridge holds last target
            last_targets = emu_targets(emu)
            probe.spin(1.2)
            rep.check("%s: last target held after synthetic /joint_states stops" % tag,
                      emu_targets(emu) == last_targets
                      and emu_present(emu) == last_targets,
                      "target=%r present=%r" % (emu_targets(emu), emu_present(emu)))

        # 5) audit + rates + stamps
        check_emulator_audit(rep, emu, launch, tag)
        check_wall_stamp(rep, probe, tag)
        probe.spin(2.0)
        tele = probe.rate_hz(probe.real_joint_states_history, 2.0)
        rep.check("%s: /real_follower/joint_states telemetry rate >= 5 Hz" % tag,
                  tele >= MIN_TELEMETRY_RATE_HZ, "measured %.1f Hz" % tele)
        tgt = probe.rate_hz(probe.target_counts_history, 2.0)
        rep.check("%s: /real_follower/target_counts rate >= 10 Hz" % tag,
                  tgt >= MIN_TARGET_RATE_HZ, "measured %.1f Hz" % tgt)
        scan_log(rep, launch, "%s node" % tag)
        if full:
            rep.check("%s: timeout hold warning logged after /joint_states stops" % tag,
                      "no fresh /joint_states" in launch.log_text()
                      and "holding last target" in launch.log_text(),
                      "warning present" if "no fresh /joint_states" in launch.log_text()
                      else "missing")
    finally:
        launch.stop()
        # 6) shutdown holds torque/target
        check_shutdown_hold(rep, emu, launch, tag)
        leftover = group_processes(launch.pgid)
        rep.check("%s: no processes left after shutdown" % tag, not leftover,
                  "%r" % leftover[:3])
        emu.stop()
        probe.close()


def scenario_bridge_only(rep, args, logs_dir):
    rep.section("bridge-only E2E: follower_bridge (ros2 run) + PTY emulator + "
                "synthetic /joint_states")
    cal_path = find_calibration_yaml()
    fixture_path = find_fixture()
    if not cal_path:
        rep.check("bridge-only: calibration YAML available", False, "not found")
        return
    cal = load_calibration(cal_path)
    poses = {}
    if fixture_path:
        try:
            poses = {p["name"]: p for p in load_fixture(fixture_path)["poses"]}
        except Exception as exc:  # noqa: BLE001
            rep.note("fixture not usable in bridge-only: %s" % exc)
    if not poses:
        rep.check("bridge-only: expected-target fixture available", False,
                  "fixture not found; cannot use exact pose targets", skipped=True)
        return
    order = ["all_zeros", "mock_pose", "pose_2", "near_travel_extremes",
             "urdf_upper_limits", "urdf_lower_limits"]
    missing = [n for n in order if n not in poses]
    if missing:
        rep.check("bridge-only: fixture has required poses", False,
                  "missing=%r" % missing)
        return
    # CH343-flush adapter emulation (real adapter quirk): full pose sequence.
    _bridge_only_run(rep, cal, cal_path, poses, order, logs_dir, "ch343",
                     "bridge-only", hold_s=2.0, full=True)
    # Immediate-reply adapter (the driver must also work with adapters that
    # answer before the 0x00 flush): preflight/seed + interior + clamped poses.
    _bridge_only_run(rep, cal, cal_path, poses,
                     ["mock_pose", "urdf_upper_limits", "urdf_lower_limits"],
                     logs_dir, "immediate", "bridge-only(immediate)",
                     hold_s=1.0, full=False)


# ---------------------------------------------------------------------------
# Scenario: Gazebo + launch (main acceptance E2E)
# ---------------------------------------------------------------------------
def scenario_gazebo(rep, args, logs_dir):
    rep.section("gazebo E2E: ros2 launch real_bring_up bring_up.launch.py "
                "(rviz:=false, follower_port=PTY) — sim follower -> real follower")
    cal_path = find_calibration_yaml()
    fixture_path = find_fixture()
    if not cal_path:
        rep.check("gazebo: calibration YAML available", False, "not found")
        return
    cal = load_calibration(cal_path)
    poses = {}
    if fixture_path:
        try:
            data = load_fixture(fixture_path)
            poses = {p["name"]: p for p in data["poses"]}
        except Exception as exc:  # noqa: BLE001
            rep.note("fixture not usable in gazebo scenario: %s" % exc)
    # Poses reachable by the Gazebo follower from /joint_commands.  The full
    # URDF-limit poses (urdf_upper/lower_limits) collide with the table/itself
    # in Gazebo (the physics servo cannot reach them) and are covered with
    # exact synthetic /joint_states in the bridge-only scenario instead.
    order = ["mock_pose", "pose_2", "near_travel_extremes", "mock_pose"]
    have_fixture = all(n in poses for n in order)

    emu_log = os.path.join(logs_dir, "gazebo_emulator.jsonl")
    ctrl_path = os.path.join(logs_dir, "gazebo_control.json")
    state_path = os.path.join(logs_dir, "gazebo_state.json")
    log_path = os.path.join(logs_dir, "gazebo_launch.log")
    for p in (emu_log, log_path):
        rep.artifact("logs", p)
    with open(ctrl_path, "w", encoding="utf-8") as fh:
        json.dump({"present": {str(i + 1): c for i, c in enumerate(INITIAL_PRESENT)}},
                  fh)
    # Gazebo's OGRE/GLX render engine needs a working GL X display (an
    # inherited DISPLAY without GLX makes gzserver abort before its ROS
    # plugins load).  Start our own Xvfb unless --display is given.
    display, xvfb_proc = _ensure_display(rep, args)
    if not display:
        rep.check("gazebo: working X display for Gazebo OGRE/GLX", False,
                  "no --display, no Xvfb, no $DISPLAY", skipped=True)
        return
    rep.note("DISPLAY=%s (Gazebo/OGRE)" % display)
    env = dict(os.environ)
    env["DISPLAY"] = display
    camera_mock_path = os.path.join(logs_dir, "camera_mock.png")
    camera_mock = make_camera_mock(camera_mock_path)
    rep.artifact("logs", camera_mock_path)
    emu = FollowerEmulator(mode="ch343", counts=INITIAL_PRESENT, log_path=emu_log,
                           state_path=state_path, control_file=ctrl_path).start()
    probe = Probe("so101_verify_probe_gazebo")
    launch = LaunchProcess(["rviz:=false", "follower_port:=" + emu.slave_path,
                            "camera_mock_image:=" + camera_mock_path],
                           log_path=log_path, env=env)
    try:
        # 1) wait for bridge ready + Gazebo/sim stack
        wait_emulator(rep, probe, launch,
                      lambda: emu_ready(emu) and len(emu.writes) >= 7,
                      WAIT_STACK_S,
                      "gazebo: follower_bridge preflight + seed + torque enable",
                      "bridge ready on PTY")
        wait_or_abort(
            rep, probe, launch,
            lambda: (probe.robot_description is not None
                     and probe.clock is not None and probe.clock_count >= 5
                     and probe.joint_states_count >= 5
                     and probe.real_joint_states_count >= 3
                     and probe.servo_counts_count >= 2
                     and probe.target_counts_count >= 5
                     and probe.tf_count >= 5
                     and probe.camera_image_count >= 5
                     and probe.camera_info_count >= 5),
            WAIT_STACK_S,
            "gazebo: full stack up (description, /clock, sim+real joint states, "
            "counts, TF, real camera via mock image)", "stack up")

        # 2) static checks: topics, descriptions, preflight, seed ordering
        check_topic_list(
            rep, "gazebo",
            present=["/clock", "/joint_states", "/joint_commands", "/robot_description",
                     "/real_follower/joint_states", "/real_follower/servo_counts",
                     "/real_follower/target_counts", "/tf", "/tf_static",
                     "/real_camera/image_raw", "/real_camera/camera_info"],
            absent=["/leader/joint_states", "/leader/servo_counts",
                    "/leader/robot_description", "/leader/robot_description",
                    "/wrist_camera/image_raw", "/wrist_camera/camera_info"],
            types={"/real_follower/joint_states": "sensor_msgs/msg/JointState",
                   "/real_follower/servo_counts": "std_msgs/msg/Int32MultiArray",
                   "/real_follower/target_counts": "std_msgs/msg/Int32MultiArray",
                   "/joint_states": "sensor_msgs/msg/JointState",
                   "/real_camera/image_raw": "sensor_msgs/msg/Image",
                   "/real_camera/camera_info": "sensor_msgs/msg/CameraInfo"})
        rd = probe.robot_description or ""
        rep.check("gazebo: /robot_description is the simulation follower URDF "
                  "(patched copy, robot name kept)",
                  "so101_new_calib_camera" in rd and '<link name="world"' in rd,
                  "len=%d" % len(rd))
        check_no_sim_camera(rep, probe, launch, "gazebo", rd, check_topics=True)
        check_preflight(rep, launch, "gazebo", expect_sim=True)

        # 3) TF / timestamps / rates
        check_tf(rep, probe, "gazebo", expect_sim=True)
        check_sim_timing(rep, probe, "gazebo")
        check_wall_stamp(rep, probe, "gazebo")
        check_rates(rep, probe, "gazebo", expect_sim=True)
        check_camera_present(rep, probe, "gazebo", camera_mock)

        # 4) seeding + no-motion-before-first-sim-state
        first_sim_t = probe.joint_states_history[0][0] if probe.joint_states_history else None
        seed_info = check_seed_before_torque(rep, emu, "gazebo", INITIAL_PRESENT)
        if first_sim_t is not None:
            track_t = seed_info["first_track_t"]
            rep.check("gazebo: first tracking target was written only after the first "
                      "sim /joint_states was received",
                      track_t is not None and track_t >= first_sim_t - 0.05,
                      "first_sim_t=%.3f first_track_t=%s"
                      % (first_sim_t, "%.3f" % track_t if track_t else None))
        # present history: no motion before first track write (covered inside helper)

        # 5) initial sim pose (all zeros) -> targets [2048]*6, readback
        wait_or_abort(rep, probe, launch,
                      lambda: (probe.joint_states_count >= 5
                               and max(abs(a) for a in (js_angles_in_order(
                                   probe.joint_states) or [9.0])) < 0.05
                               and emu_target_equals(emu, [2048] * 6)),
                      15.0, "gazebo: initial sim pose ~0 -> targets [2048]*6",
                      "initial tracking")
        check_tracking_state(rep, probe, emu, cal, "gazebo[all_zeros]",
                             expect_sim=True, fixture_target=[2048] * 6,
                             readback_tol=0.01)

        # 6) drive the simulated follower through fixture poses
        for name in order:
            if not have_fixture:
                break
            pose = poses[name]
            joints = [float(v) for v in pose["joints"]]
            fixture_target = [int(v) for v in pose["target_counts"]]
            clipped = bool(pose.get("clipped"))
            # publish /joint_commands for ~1.2 s
            end = time.monotonic() + 1.2
            while time.monotonic() < end:
                probe.publish_joint_commands(joints)
                rclpy.spin_once(probe.node, timeout_sec=0.02)
                time.sleep(0.02)
            # wait for sim to converge to the commanded pose
            def sim_at_pose():
                a = js_angles_in_order(probe.joint_states)
                return a is not None and max(abs(x - y) for x, y in
                                             zip(a, joints)) < 0.01
            ok, elapsed = probe.wait_for(sim_at_pose, 8.0)
            sim_angles = js_angles_in_order(probe.joint_states) or []
            sim_err = (max(abs(x - y) for x, y in zip(sim_angles, joints))
                       if len(sim_angles) == 6 else 99.0)
            rep.check("gazebo[%s]: simulated follower converged to commanded pose"
                      % name, ok and sim_err < 0.01,
                      "maxerr=%.4f after %.1fs sim=%s"
                      % (sim_err, elapsed, ["%.4f" % v for v in sim_angles]))
            if not ok:
                raise Abort("gazebo[%s] sim convergence" % name)
            # wait for the bridge/emulator to settle on this pose
            probe.spin(0.35)
            expected = check_tracking_state(
                rep, probe, emu, cal, "gazebo[%s]" % name, expect_sim=True,
                fixture_target=fixture_target if not clipped else None,
                readback_tol=0.02 if clipped else 0.01)
            # For clamped poses verify targets equal the fixture clamp values.
            if clipped:
                rep.check("gazebo[%s]: clamped targets == fixture target_counts %r"
                          % (name, fixture_target), expected == fixture_target,
                          "oracle=%r fixture=%r sim=%s"
                          % (expected, fixture_target,
                             ["%.5f" % a for a in sim_angles]))
                rep.check("gazebo[%s]: clipping actually occurred (targets at EEPROM "
                          "limits, not raw)" % name,
                          min(expected[0], expected[1], expected[2], expected[3],
                              expected[4], expected[5]) >= 0
                          and any(cal_oracle(cal, sim_angles)[1]),
                          "raw clipped flags=%r" % (cal_oracle(cal, sim_angles)[1],))
            if clipped:
                probe.spin(0.35)

        # 7) audit + rates again at the end of motion
        check_emulator_audit(rep, emu, launch, "gazebo")
        probe.spin(2.2)
        tele = probe.rate_hz(probe.real_joint_states_history, 2.0)
        rep.check("gazebo: /real_follower/joint_states telemetry rate >= 5 Hz",
                  tele >= MIN_TELEMETRY_RATE_HZ, "measured %.1f Hz" % tele)
        tgt = probe.rate_hz(probe.target_counts_history, 2.0)
        rep.check("gazebo: /real_follower/target_counts rate >= 10 Hz",
                  tgt >= MIN_TARGET_RATE_HZ, "measured %.1f Hz" % tgt)
        scan_log(rep, launch, "gazebo launch")
    finally:
        launch.stop()
        check_shutdown_hold(rep, emu, launch, "gazebo")
        leftover = group_processes(launch.pgid)
        rep.check("gazebo: no processes left after shutdown", not leftover,
                  "%r" % leftover[:3])
        emu.stop()
        probe.close()
        _stop_xvfb(xvfb_proc)


# ---------------------------------------------------------------------------
# Scenario: full stack with RViz2 screenshot (optional GUI evidence)
# ---------------------------------------------------------------------------
def _find_xvfb():
    xvfb = shutil.which("Xvfb")
    if xvfb:
        return xvfb
    ws = resolve_paper_ws()
    cand = os.path.join(os.path.dirname(ws), "Paper-dsh工作区", ".scratch",
                        "xvfb", "root", "usr", "bin", "Xvfb")
    return cand if os.path.isfile(cand) else None


def _ensure_display(rep, args, prefer_xvfb=True):
    """Return (display, xvfb_proc_or_None).

    An explicitly given --display wins.  Otherwise start our own Xvfb (with
    GLX) when available: Gazebo's OGRE/GLX render engine aborts on a DISPLAY
    that exists but has no usable GLX (an inherited DISPLAY=:1 did exactly
    that in this session), and RViz needs a working GLX display too.  Falls
    back to $DISPLAY when Xvfb is not installed (user's desktop host).
    """
    if args.display:
        return args.display, None
    xvfb = _find_xvfb() if prefer_xvfb else None
    if not xvfb:
        display = os.environ.get("DISPLAY")
        return (display, None) if display else (None, None)
    for num in range(97, 120):
        if os.path.exists("/tmp/.X%d-lock" % num):
            continue
        proc = subprocess.Popen(
            [xvfb, ":%d" % num, "-screen", "0", "1600x1000x24",
             "+extension", "GLX", "+render", "-noreset"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        time.sleep(1.5)
        if proc.poll() is None:
            rep.note("started Xvfb :%d (pid %d)" % (num, proc.pid))
            return ":%d" % num, proc
        try:
            proc.kill()
        except Exception:
            pass
    return None, None


def _stop_xvfb(xvfb_proc):
    if xvfb_proc is None:
        return
    try:
        os.killpg(os.getpgid(xvfb_proc.pid), signal.SIGTERM)
        xvfb_proc.wait(timeout=3)
    except Exception:
        try:
            xvfb_proc.kill()
        except Exception:
            pass


def _xwd_to_png(path_xwd, path_png):
    """Convert an XWD (X Window Dump) file to PNG without ImageMagick.

    Parses the 25-word XWD header directly (PIL's XwdImagePlugin rejects the
    32-bit-unit / 24-bpp root-window dumps captured here) and decodes
    ZPixmap rows (LSBFirst: B,G,R,X; MSBFirst: X,R,G,B).
    """
    import struct
    from PIL import Image

    with open(path_xwd, "rb") as fh:
        data = fh.read()
    if len(data) < 100:
        raise ValueError("xwd file too short")
    hdr = struct.unpack(">25I", data[:100])
    (header_size, _version, pixmap_format, _depth, width, height, _xoff,
     byte_order, _bitmap_unit, _bitmap_bit_order, _bitmap_pad, bits_per_pixel,
     bytes_per_line, _visual_class, _rmask, _gmask, _bmask, _bits_per_rgb,
     _cmap_entries, ncolors) = hdr[:20]
    if pixmap_format != 2:
        raise ValueError("unsupported XWD pixmap_format %d" % pixmap_format)
    offset = header_size + ncolors * 12
    stride = bytes_per_line
    # Xvfb DirectColor XWD quirk: rows are padded to bytes_per_line (often
    # width*4), but 24-bpp pixels are packed into 3 bytes each; 32-bpp pixels
    # occupy 4 bytes.  The remaining row padding is skipped via `stride`.
    if bits_per_pixel == 24:
        bytes_pp = 3
    elif bits_per_pixel == 32:
        bytes_pp = 4
    else:
        raise ValueError("unsupported XWD bits_per_pixel %d" % bits_per_pixel)
    if stride < width * bytes_pp:
        raise ValueError("XWD bytes_per_line %d < width*bytes_pp %d"
                         % (stride, width * bytes_pp))
    if offset + stride * height > len(data):
        raise ValueError("xwd pixel data truncated (%d < %d)"
                         % (len(data), offset + stride * height))
    rgb = bytearray(width * height * 3)
    for y in range(height):
        row = offset + y * stride
        for x in range(width):
            o = row + x * bytes_pp
            if bytes_pp == 3:
                if byte_order == 0:  # LSBFirst: B G R
                    b, g, r = data[o], data[o + 1], data[o + 2]
                else:  # MSBFirst: R G B
                    r, g, b = data[o], data[o + 1], data[o + 2]
            else:
                if byte_order == 0:  # LSBFirst: B G R X
                    b, g, r = data[o], data[o + 1], data[o + 2]
                else:  # MSBFirst: X R G B
                    r, g, b = data[o + 1], data[o + 2], data[o + 3]
            p = (y * width + x) * 3
            rgb[p] = r
            rgb[p + 1] = g
            rgb[p + 2] = b
    img = Image.frombytes("RGB", (width, height), bytes(rgb))
    img.save(path_png)
    return width, height


def _capture_screenshot(display, path_xwd, path_png):
    res = run_cmd(["xwd", "-root", "-silent", "-display", display, "-out", path_xwd],
                  timeout=20)
    if res.returncode != 0:
        return False, (res.stderr or res.stdout or "").strip()
    try:
        w, h = _xwd_to_png(path_xwd, path_png)
        size = os.path.getsize(path_png)
        return size > 5000, "%s (%d bytes, %dx%d)" % (path_png, size, w, h)
    except Exception as exc:  # noqa: BLE001
        return False, "PNG conversion failed: %s" % exc


def rviz_path_installed():
    return installed_share_file("real_bring_up", "config", "so101_real.rviz")


def scenario_full(rep, args, logs_dir):
    rep.section("full E2E: Gazebo + follower_bridge + real camera + RViz2 "
                "(Xvfb screenshot)")
    cal_path = find_calibration_yaml()
    fixture_path = find_fixture()
    if not cal_path:
        rep.check("full: calibration YAML available", False, "not found")
        return
    cal = load_calibration(cal_path)
    poses = {}
    if fixture_path:
        try:
            poses = {p["name"]: p for p in load_fixture(fixture_path)["poses"]}
        except Exception as exc:  # noqa: BLE001
            rep.note("fixture not usable in full scenario: %s" % exc)
    display, xvfb_proc = _ensure_display(rep, args)
    if not display:
        rep.check("full: X display available (set DISPLAY or install Xvfb)", False,
                  "no DISPLAY and no Xvfb found", skipped=True)
        return
    rep.note("DISPLAY=%s" % display)
    env = dict(os.environ)
    env["DISPLAY"] = display
    emu_log = os.path.join(logs_dir, "full_emulator.jsonl")
    state_path = os.path.join(logs_dir, "full_state.json")
    log_path = os.path.join(logs_dir, "full_launch.log")
    for p in (emu_log, log_path):
        rep.artifact("logs", p)
    camera_mock_path = os.path.join(logs_dir, "camera_mock.png")
    camera_mock = make_camera_mock(camera_mock_path)
    rep.artifact("logs", camera_mock_path)
    emu = FollowerEmulator(mode="ch343", counts=INITIAL_PRESENT, log_path=emu_log,
                           state_path=state_path).start()
    probe = Probe("so101_verify_probe_full")
    launch = LaunchProcess(["rviz:=true", "follower_port:=" + emu.slave_path,
                            "camera_mock_image:=" + camera_mock_path],
                           log_path=log_path, env=env)
    try:
        wait_or_abort(
            rep, probe, launch,
            lambda: (emu_ready(emu) and len(emu.writes) >= 7
                     and probe.joint_states_count >= 5
                     and probe.real_joint_states_count >= 3
                     and probe.target_counts_count >= 5
                     and probe.robot_description is not None
                     and probe.clock is not None
                     and probe.camera_image_count >= 5
                     and probe.camera_info_count >= 5
                     and any("rviz2" in cmd for _, cmd in group_processes(launch.pgid))),
            WAIT_STACK_S, "full: Gazebo + bridge + RViz2 + real camera up", "stack up")
        # Render time, then capture.
        probe.spin(10.0)
        procs = group_processes(launch.pgid)
        rviz_procs = [(pid, cmd) for pid, cmd in procs if "rviz2" in cmd]
        rep.check("full: exactly ONE rviz2 process (only our so101_real.rviz window; "
                  "simulation include has rviz:=false)", len(rviz_procs) == 1,
                  "rviz2 processes=%d: %s" % (len(rviz_procs),
                                               [c[:70] for _, c in rviz_procs]))
        rviz_prefixes = set(re.findall(r"\[rviz2-\d+\]", launch.log_text()))
        rep.check("full: launch log started exactly one rviz2 process",
                  len(rviz_prefixes) == 1, "rviz2 log prefixes=%r" % sorted(rviz_prefixes))
        check_rviz_config(rep, rviz_path_installed(), "full")
        rviz_cmd = rviz_procs[0][1] if len(rviz_procs) == 1 else ""
        rep.check("full: the one RViz2 runs with -d .../so101_real.rviz "
                  "(not the simulation so101.rviz)",
                  "so101_real.rviz" in rviz_cmd and "so101.rviz" not in rviz_cmd,
                  "cmd=%s" % rviz_cmd[:170])
        check_no_sim_camera(rep, probe, launch, "full", probe.robot_description or "",
                            check_topics=True)
        check_camera_present(rep, probe, "full", camera_mock)
        xwd = os.path.join(logs_dir, "full_rviz.xwd")
        png = os.path.join(logs_dir, "full_rviz.png")
        ok, detail = _capture_screenshot(display, xwd, png)
        rep.check("full: screenshot captured (%s)" % png, ok, detail)
        if ok:
            rep.artifact("screenshots", png)
            counts = screenshot_mock_color_counts(png)
            rep.check("full: RViz screenshot shows the mock camera quadrants "
                      "(red/green/blue pixel counts >= 500 each → Real Wrist Camera "
                      "panel renders /real_camera/image_raw)",
                      all(v >= 500 for v in counts.values()), "pixel_counts=%r" % counts)
            rep.note("screenshot mock-color pixel counts: %r" % counts)
        # Move the simulated follower to a distinctive pose and re-capture.
        target_name = "mock_pose" if "mock_pose" in poses else None
        if target_name:
            joints = [float(v) for v in poses[target_name]["joints"]]
            end = time.monotonic() + 1.5
            while time.monotonic() < end:
                probe.publish_joint_commands(joints)
                rclpy.spin_once(probe.node, timeout_sec=0.02)
                time.sleep(0.02)
            ok, elapsed = probe.wait_for(
                lambda: js_angles_in_order(probe.joint_states) is not None
                and max(abs(a - b) for a, b in zip(
                    js_angles_in_order(probe.joint_states), joints)) < 0.01, 8.0)
            rep.check("full: simulated follower reached fixture mock_pose", ok,
                      "elapsed=%.1fs sim=%s"
                      % (elapsed, ["%.4f" % a for a in (
                          js_angles_in_order(probe.joint_states) or [])]))
            expected = check_tracking_state(
                rep, probe, emu, cal, "full[mock_pose]", expect_sim=True,
                fixture_target=[int(v) for v in poses[target_name]["target_counts"]],
                readback_tol=0.01)
            probe.spin(4.0)
            png2 = os.path.join(logs_dir, "full_rviz_mock_pose.png")
            xwd2 = os.path.join(logs_dir, "full_rviz_mock_pose.xwd")
            ok2, detail2 = _capture_screenshot(display, xwd2, png2)
            rep.check("full: second screenshot at mock_pose (%s)" % png2, ok2, detail2)
            if ok2:
                rep.artifact("screenshots", png2)
                counts2 = screenshot_mock_color_counts(png2)
                rep.check("full: second screenshot still shows the mock camera quadrants",
                          all(v >= 500 for v in counts2.values()),
                          "pixel_counts=%r" % counts2)
        check_tf(rep, probe, "full", expect_sim=True)
        check_preflight(rep, launch, "full", expect_sim=True)
        check_emulator_audit(rep, emu, launch, "full")
        scan_log(rep, launch, "full launch")
    finally:
        launch.stop()
        check_shutdown_hold(rep, emu, launch, "full")
        leftover = group_processes(launch.pgid)
        rep.check("full: no processes left after shutdown", not leftover,
                  "%r" % leftover[:3])
        emu.stop()
        probe.close()
        if xvfb_proc is not None:
            try:
                os.killpg(os.getpgid(xvfb_proc.pid), signal.SIGTERM)
                xvfb_proc.wait(timeout=3)
            except Exception:
                try:
                    xvfb_proc.kill()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Scenario: camera missing (no mock, nonexistent device) — stack stays up
# ---------------------------------------------------------------------------
def scenario_camera_missing(rep, args, logs_dir):
    rep.section("camera-missing E2E: non-existent camera device, no mock — launch "
                "stays up, camera retries, sim + follower still work")
    cal_path = find_calibration_yaml()
    fixture_path = find_fixture()
    if not cal_path:
        rep.check("camera-missing: calibration YAML available", False, "not found")
        return
    cal = load_calibration(cal_path)
    poses = {}
    if fixture_path:
        try:
            poses = {p["name"]: p for p in load_fixture(fixture_path)["poses"]}
        except Exception as exc:  # noqa: BLE001
            rep.note("fixture not usable in camera-missing: %s" % exc)
    if "mock_pose" not in poses:
        rep.check("camera-missing: fixture mock_pose available", False,
                  "fixture missing", skipped=True)
        return
    display, xvfb_proc = _ensure_display(rep, args)
    if not display:
        rep.check("camera-missing: working X display for Gazebo OGRE/GLX", False,
                  "no display/Xvfb", skipped=True)
        return
    env = dict(os.environ)
    env["DISPLAY"] = display
    missing_dev = "/dev/soarm101-verify-missing"
    emu_log = os.path.join(logs_dir, "camera_missing_emulator.jsonl")
    state_path = os.path.join(logs_dir, "camera_missing_state.json")
    log_path = os.path.join(logs_dir, "camera_missing_launch.log")
    for p in (emu_log, log_path):
        rep.artifact("logs", p)
    emu = FollowerEmulator(mode="ch343", counts=INITIAL_PRESENT, log_path=emu_log,
                           state_path=state_path).start()
    probe = Probe("so101_verify_probe_camera_missing")
    launch = LaunchProcess(["rviz:=false", "follower_port:=" + emu.slave_path,
                            "camera_device:=" + missing_dev],
                           log_path=log_path, env=env)
    try:
        wait_emulator(rep, probe, launch,
                      lambda: emu_ready(emu) and len(emu.writes) >= 7,
                      WAIT_STACK_S,
                      "camera-missing: follower_bridge preflight + seed + torque enable",
                      "bridge ready on PTY")
        wait_or_abort(
            rep, probe, launch,
            lambda: (probe.robot_description is not None
                     and probe.clock is not None and probe.joint_states_count >= 5
                     and probe.real_joint_states_count >= 3
                     and probe.target_counts_count >= 5
                     and probe.tf_count >= 5
                     and any("real_camera" in cmd for _, cmd in
                             group_processes(launch.pgid))),
            WAIT_STACK_S,
            "camera-missing: simulation + follower + real_camera process all up",
            "stack up")
        # Let the camera retry loop log its warning(s) and verify it stays alive.
        probe.spin(6.0)
        procs = group_processes(launch.pgid)
        alive = [cmd for _, cmd in procs if "real_camera" in cmd]
        rep.check("camera-missing: real_camera process still alive (retrying)",
                  bool(alive), "; ".join(c[:70] for c in alive) or "not found")
        rep.check("camera-missing: launch still alive (no crash)", launch.alive(),
                  "rc=%r" % launch.proc.poll())
        log = launch.log_text()
        rep.check("camera-missing: real_camera logs clear retry warning for the "
                  "missing device", ("camera device %s not found" % missing_dev) in log,
                  "warning present" if ("camera device %s not found" % missing_dev) in log
                  else "missing warning")
        rep.check("camera-missing: warning names udev install / camera_device fallback",
                  "setup_camera_udev.sh" in log and "camera_device:=/dev/video0" in log,
                  "hint present" if "setup_camera_udev.sh" in log else "hint missing")
        rep.check("camera-missing: real_camera startup log announces USB camera mode",
                  "USB camera: publishing /real_camera/image_raw" in log,
                  "startup line present")
        rep.check("camera-missing: NO /real_camera/image_raw messages while absent",
                  probe.camera_image_count == 0,
                  "count=%d" % probe.camera_image_count)
        rep.check("camera-missing: NO /real_camera/camera_info messages while absent",
                  probe.camera_info_count == 0,
                  "count=%d" % probe.camera_info_count)
        check_no_sim_camera(rep, probe, launch, "camera-missing",
                            probe.robot_description or "", check_topics=True)
        check_preflight(rep, launch, "camera-missing", expect_sim=True)
        # Follower still tracks the simulation although the camera is absent.
        pose = poses["mock_pose"]
        joints = [float(v) for v in pose["joints"]]
        end = time.monotonic() + 1.2
        while time.monotonic() < end:
            probe.publish_joint_commands(joints)
            rclpy.spin_once(probe.node, timeout_sec=0.02)
            time.sleep(0.02)
        def sim_at_pose():
            a = js_angles_in_order(probe.joint_states)
            return a is not None and max(abs(x - y) for x, y in zip(a, joints)) < 0.01
        ok, elapsed = probe.wait_for(sim_at_pose, 8.0)
        rep.check("camera-missing: simulation follower still follows /joint_commands",
                  ok, "elapsed=%.1fs" % elapsed)
        if ok:
            probe.spin(0.35)
            check_tracking_state(rep, probe, emu, cal, "camera-missing[mock_pose]",
                                 expect_sim=True,
                                 fixture_target=[int(v) for v in pose["target_counts"]],
                                 readback_tol=0.01)
        check_emulator_audit(rep, emu, launch, "camera-missing")
        scan_log(rep, launch, "camera-missing launch")
    finally:
        launch.stop()
        check_shutdown_hold(rep, emu, launch, "camera-missing")
        leftover = group_processes(launch.pgid)
        rep.check("camera-missing: no processes left after shutdown", not leftover,
                  "%r" % leftover[:3])
        emu.stop()
        probe.close()
        _stop_xvfb(xvfb_proc)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv=None):
    # Isolate this harness' ROS/Gazebo session from other agents' sessions and
    # from any Gazebo the user may already run (setdefault: explicit env wins).
    os.environ.setdefault("ROS_DOMAIN_ID", "76")
    os.environ.setdefault("GAZEBO_MASTER_URI", "http://127.0.0.1:11376")

    ap = argparse.ArgumentParser(
        description="Independent E2E verification for the SO-101 real-follower stack",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scenario", default="all",
                    help="one of: all, build, fixture, bridge-only, gazebo, "
                         "camera-missing, full (comma-separated allowed); default "
                         "all = build,fixture,bridge-only,gazebo,camera-missing "
                         "(no GUI/hardware)")
    ap.add_argument("--logs-dir", default=None,
                    help="directory for logs/screenshots (default: $VERIFY_LOG_DIR "
                         "or .scratch/real-verify/logs or /tmp/so101-real-verify-logs)")
    ap.add_argument("--report", default=None,
                    help="JSON report path (default: <logs-dir>/report.json)")
    ap.add_argument("--display", default=None,
                    help="X display for the 'full' RViz scenario (e.g. :98); "
                         "defaults to $DISPLAY, else starts Xvfb if available")
    ap.add_argument("--with-gui", action="store_true",
                    help="include the 'full' RViz screenshot scenario in 'all'")
    args = ap.parse_args(argv)

    if args.scenario == "all":
        scenarios = ["build", "fixture", "bridge-only", "gazebo", "camera-missing"]
        if args.with_gui:
            scenarios.append("full")
    else:
        scenarios = [s.strip() for s in args.scenario.split(",") if s.strip()]
    valid = {"build", "fixture", "bridge-only", "gazebo", "camera-missing", "full"}
    unknown = [s for s in scenarios if s not in valid]
    if unknown:
        ap.error("unknown scenario(s): %r" % unknown)

    logs_dir = resolve_log_dir(args.logs_dir)
    os.makedirs(logs_dir, exist_ok=True)
    report_path = os.path.abspath(args.report) if args.report else os.path.join(
        logs_dir, "report.json")

    rep = Report()
    rep.artifact("logs", report_path)
    print("SO-101 real-follower E2E verification")
    print("  scenarios : %s" % ", ".join(scenarios))
    print("  logs dir  : %s" % logs_dir)
    print("  report    : %s" % report_path)
    print("  env       : ROS_DOMAIN_ID=%s GAZEBO_MASTER_URI=%s"
          % (os.environ.get("ROS_DOMAIN_ID"), os.environ.get("GAZEBO_MASTER_URI")))

    rclpy.init(args=None)
    t0 = time.monotonic()
    try:
        dispatch = {
            "build": lambda: scenario_build(rep, args),
            "fixture": lambda: scenario_fixture(rep, args),
            "bridge-only": lambda: scenario_bridge_only(rep, args, logs_dir),
            "gazebo": lambda: scenario_gazebo(rep, args, logs_dir),
            "camera-missing": lambda: scenario_camera_missing(rep, args, logs_dir),
            "full": lambda: scenario_full(rep, args, logs_dir),
        }
        for name in scenarios:
            try:
                dispatch[name]()
            except Abort as exc:
                rep.note("scenario %r aborted: %s" % (name, exc))
            except Exception as exc:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                rep.check("scenario %r completed without harness exception" % name,
                          False, "%s: %s" % (type(exc).__name__, exc))
    finally:
        try:
            rclpy.shutdown()
        except Exception:
            pass

    counts = rep.summary()
    result = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "duration_s": round(time.monotonic() - t0, 2),
        "scenarios": scenarios,
        "logs_dir": logs_dir,
        "summary": dict(counts),
        "checks": rep.checks,
        "notes": rep.notes,
        "artifacts": rep.artifacts,
        "environment": {
            "ROS_DISTRO": os.environ.get("ROS_DISTRO"),
            "ROS_DOMAIN_ID": os.environ.get("ROS_DOMAIN_ID"),
            "GAZEBO_MASTER_URI": os.environ.get("GAZEBO_MASTER_URI"),
            "PAPER_WS": resolve_paper_ws(),
            "HOME": os.environ.get("HOME"),
            "hostname": os.uname().nodename,
        },
    }
    try:
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2)
        print("Report written: %s" % report_path)
    except OSError as exc:
        print("WARNING: could not write report %s: %s" % (report_path, exc))
    return 1 if counts.get("FAIL", 0) else 0


if __name__ == "__main__":
    sys.exit(main())
