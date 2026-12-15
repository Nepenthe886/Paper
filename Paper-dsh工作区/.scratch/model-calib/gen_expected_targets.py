#!/usr/bin/env python3
"""Scratch generator + cross-checker for test/fixtures/follower_expected_targets.yaml.

TEST-ONLY tooling kept outside the ROS package.  Independent implementation of
the follower inverse mapping from the endpoint JSON (does not import the YAML or
the production code; the staged YAML is cross-checked against the derivation):

    raw_i    = 2048.0 + sign_i * angle_i * counts_per_radian_i
    rounded  = llround(raw_i)                       # half away from zero
    target   = clamp(rounded, eepromMin_i, eepromMax_i)
    clipped  = (target != rounded)

EEPROM limits are the 2026-12-15 endpoint apply values (the bridge reads the
live registers at preflight and clamps to those).
"""

import json
import math
import os
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.abspath(os.path.join(HERE, "..", ".."))
REPO = "/home/nepenthe/zmf/Paper"
ENDPOINT = os.path.join(
    REPO, "paper_ws/src/so-arm101-control/calibrations/endpoint-follower-2026-12-15T05-50-39.318Z.json")
LIMITS = os.path.join(
    REPO, "paper_ws/src/so-arm101-control/calibrations/limits-follower.json")
STAGED = os.path.join(WORKSPACE, ".scratch", "real-src", "bring_up")
CAL_YAML = os.path.join(STAGED, "config", "follower_calibration.yaml")
OUT_YAML = os.path.join(STAGED, "test", "fixtures", "follower_expected_targets.yaml")

JOINTS = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
# UI URDF_LIMITS.follower == simulation so101_new_calib(.camera).urdf joint limits
URDF_LIMITS = {
    "shoulder_pan": (-1.91986, 1.91986),
    "shoulder_lift": (-1.74533, 1.74533),
    "elbow_flex": (-1.69, 1.69),
    "wrist_flex": (-1.65806, 1.65806),
    "wrist_roll": (-2.74385, 2.84121),
    "gripper": (-0.174533, 1.74533),
}


def llround(x):
    """C++ std::llround: nearest integer, exact halves away from zero."""
    return int(math.floor(x + 0.5)) if x >= 0 else int(math.ceil(x - 0.5))


def fnum(v, dec=9):
    v = float(v)
    if abs(v) < 0.5 * 10 ** (-dec):
        return "0.0"
    s = f"{v:.{dec}f}".rstrip("0")
    if s.endswith("."):
        s += "0"
    if s == "-0.0":
        s = "0.0"
    return s


def ylist(vals, dec=9):
    return "[" + ", ".join(fnum(v, dec) for v in vals) + "]"


def ilist(vals):
    """Integer list formatter (no trailing-zero stripping!)."""
    return "[" + ", ".join(str(int(round(v))) for v in vals) + "]"


def main():
    ep = json.load(open(ENDPOINT))
    rows = {r["id"]: r for r in ep["rows"]}
    lim = json.load(open(LIMITS))["joints"]

    signs, scales, eep_min, eep_max, rep_min, rep_max, new_corr = [], [], [], [], [], [], []
    for sid in range(1, 7):
        r = rows[sid]
        lo, hi = URDF_LIMITS[JOINTS[sid - 1]]
        # 2026-12-15 22:18 hardware observation: M2/M3 physically moved opposite
        # with the endpoint-derived -1, so both were flipped to +1; all six
        # joint directions are now +1 (matches the upstream default map).
        signs.append(1.0)
        scales.append((r["measuredMax"] - r["measuredMin"]) / (hi - lo))
        eep_min.append(int(r["eepromMin"]))
        eep_max.append(int(r["eepromMax"]))
        rep_min.append(int(r["repMin"]))
        rep_max.append(int(r["repMax"]))
        new_corr.append(int(r["newCorr"]))
        # limits JSON must mirror the endpoint apply
        assert lim[str(sid)]["measuredMin"] == r["eepromMin"], sid
        assert lim[str(sid)]["measuredMax"] == r["eepromMax"], sid

    # Cross-check staged YAML (not modified here)
    cal = yaml.safe_load(open(CAL_YAML))["follower_bridge"]["ros__parameters"]
    assert cal["joint_names"] == JOINTS
    assert cal["signs"] == signs, (cal["signs"], signs)
    assert all(abs(a - b) < 1e-9 for a, b in zip(cal["counts_per_radian"], scales))
    assert cal["reference_counts"] == [2048.0] * 6
    assert cal["reference_angles"] == [0.0] * 6
    assert list(cal["expected_position_corrections"]) == new_corr
    print("YAML cross-check: OK")

    def evaluate(angles):
        raw, rounded, target, clipped = [], [], [], []
        for i in range(6):
            r = 2048.0 + signs[i] * angles[i] * scales[i]
            rr = llround(r)
            t = max(eep_min[i], min(eep_max[i], rr))
            raw.append(r)
            rounded.append(rr)
            target.append(t)
            clipped.append(t != rr)
        return raw, rounded, target, clipped

    pose_specs = [
        ("all_zeros", "All six sim joints at 0 rad (bridge start pose).",
         [0.0] * 6),
        ("mock_pose", "Common demo/teleop test pose; exercises both sign directions.",
         [0.35, 0.25, -0.45, 0.30, 0.20, 0.50]),
        ("pose_2", "Second interior pose with wrist_roll exactly at zero.",
         [0.30, 0.40, -0.20, 0.10, 0.00, 0.50]),
        ("near_travel_extremes",
         "Near both ends of travel, inside the EEPROM soft limits; derived from "
         "integer target counts so counts and angles are exactly consistent.",
         [1.837983618, -1.670793708, 1.644241877, -1.597504765, -2.607618250, 1.490351871]),
        ("urdf_lower_limits",
         "Exact simulation URDF lower joint limits; every target is clamped to the "
         "EEPROM minAngleLimit (M2's lower angle maps to the low-count end, 875).",
         [URDF_LIMITS[j][0] for j in JOINTS]),
        ("urdf_upper_limits",
         "Exact simulation URDF upper joint limits; every target is clamped to the "
         "EEPROM maxAngleLimit (M2's upper angle maps to the high-count end, 3220).",
         [URDF_LIMITS[j][1] for j in JOINTS]),
        ("past_upper_limits",
         "Angles far beyond the URDF upper limits (+3 rad); all targets clamp to the "
         "same EEPROM limits as urdf_upper_limits.",
         [3.0] * 6),
        ("past_lower_limits",
         "Angles far beyond the URDF lower limits (-3 rad); all targets clamp to the "
         "same EEPROM limits as urdf_lower_limits.",
         [-3.0] * 6),
    ]

    expected_explicit = {
        "all_zeros": [2048, 2048, 2048, 2048, 2048, 2048],
        "mock_pose": [2296, 2217, 1753, 2256, 2186, 2434],
        "pose_2": [2261, 2319, 1917, 2117, 2048, 2434],
        "near_travel_extremes": [3350, 916, 3126, 940, 250, 3200],
        "urdf_lower_limits": [698, 875, 950, 908, 166, 1923],
        "urdf_upper_limits": [3398, 3220, 3146, 3188, 3997, 3387],
        "past_upper_limits": [3398, 3220, 3146, 3188, 3997, 3387],
        "past_lower_limits": [698, 875, 950, 908, 166, 1923],
    }
    expected_clipped = {k: (k.startswith("urdf_") or k.startswith("past_")) for k in expected_explicit}

    poses = []
    for name, desc, angles in pose_specs:
        raw, rounded, target, clipped = evaluate(angles)
        assert target == expected_explicit[name], (name, target, expected_explicit[name])
        assert any(clipped) == expected_clipped[name], (name, clipped)
        # raw target sanity: rounds to `rounded` (before clamp)
        for i in range(6):
            assert rounded[i] == llround(raw[i])
            assert clipped[i] == (rounded[i] != target[i])
        poses.append({"name": name, "description": desc, "joints": angles, "raw": raw,
                      "rounded": rounded, "target": target, "clipped": clipped})
        print(f"{name:22s} joints={[round(a, 9) for a in angles]} raw={[round(r, 6) for r in raw]} "
              f"rounded={rounded} target={target} clipped={any(clipped)}")

    # Additional invariants
    assert [p for p in poses if p["name"] == "urdf_upper_limits"][0]["target"] == \
           [p for p in poses if p["name"] == "past_upper_limits"][0]["target"]
    assert [p for p in poses if p["name"] == "urdf_lower_limits"][0]["target"] == \
           [p for p in poses if p["name"] == "past_lower_limits"][0]["target"]
    # EEPROM limits must be inside 0..4095 and min<max
    assert all(0 <= mn < mx <= 4095 for mn, mx in zip(eep_min, eep_max))

    # ---- YAML generation ----------------------------------------------------
    L = []
    A = L.append
    A("# =============================================================================")
    A("# follower_expected_targets.yaml — independent expected-target oracle for the")
    A("# real SO-101 follower bridge (simulation URDF angle -> STS3215 target count).")
    A("#")
    A("# TEST FIXTURE ONLY.  Generated by the scratch script")
    A("# .scratch/model-calib/gen_expected_targets.py (not shipped production code).")
    A("# The values are an independent re-derivation from the 2026-12-15 follower")
    A("# endpoint calibration, NOT read back from follower_bridge.  The calibration")
    A("# YAML in config/ was cross-checked against that derivation (arrays equal).")
    A("#")
    A("# SIGN CORRECTION (2026-12-15 22:18): physical observation showed M2 and M3")
    A("# moving opposite to RViz with the endpoint-derived -1 signs.  Their signs")
    A("# were flipped to +1, so all six signs are now +1.  Zero/scale/corrections are")
    A("# unchanged from the endpoint derivation.")
    A("#")
    A("# Oracle definition:")
    A("#   raw_i      = reference_counts[i] + signs[i] * (angle_i - reference_angles[i])")
    A("#                                        * counts_per_radian[i]")
    A("#   rounded_i  = llround(raw_i)                # C++ std::llround: half away from zero")
    A("#   target_i   = clamp(rounded_i, eeprom_min_i, eeprom_max_i)")
    A("#   clipped_i  = (target_i != rounded_i)")
    A("# eeprom_min/max are the servo EEPROM minAngleLimit/maxAngleLimit values read")
    A("# by the bridge at preflight; the values below are those written by the")
    A("# 2026-12-15 endpoint apply.  If the live limits differ, the clamp rows are stale.")
    A("#")
    A("# How to use (see test/fixtures/README.md and docs/CALIBRATION.md):")
    A("#   * Sim-driven/PTY tests: capture the bridge's clamped targets from the")
    A("#     /real_follower/target_counts topic (std_msgs/Int32MultiArray, joint order)")
    A("#     or from the targetPosition words written in the 0x29..0x2F SYNC_WRITE")
    A("#     block, and compare EXACTLY with `target_counts` of the matching pose.")
    A("#   * `clipped` is the bridge's overall clip flag (any joint clamped);")
    A("#     `clipped_joints` gives the per-joint flags.")
    A("#   * Do not compare `/real_follower/joint_states` (readback transformed back")
    A("#     to angles) tighter than the 0.5-count quantisation: 1 count is")
    A("#     1/counts_per_radian rad (at most 0.000763 rad here), and real servo")
    A("#     tracking/backlash is additional.")
    A("# =============================================================================")
    A("format: follower-expected-targets")
    A("version: 1")
    A('generated: "2026-12-15"')
    A("description: >-")
    A("  Independent expected-target oracle for the real follower bridge: maps the")
    A("  simulation's URDF joint angles (rad) to the follower's STS3215 target counts")
    A("  (0..4095), clamped to the follower EEPROM limits written by the 2026-12-15")
    A("  endpoint calibration.  Covers interior poses, a near-travel-extremes pose and")
    A("  clamp validation at and beyond the URDF limits.")
    A("provenance:")
    A("  endpoint_json: paper_ws/src/so-arm101-control/calibrations/endpoint-follower-2026-12-15T05-50-39.318Z.json")
    A("  limits_json: paper_ws/src/so-arm101-control/calibrations/limits-follower.json")
    A("  calibration_yaml: config/follower_calibration.yaml")
    A("  simulation_urdf: paper_ws/src/simulation/robot/so101_new_calib.urdf  # limits also so101_new_calib_camera.urdf")
    A("  generator: scratch model-calib/gen_expected_targets.py (test-only)")
    A("  method: >-")
    A("    Re-derive the calibration from the endpoint JSON rows (stored in order")
    A("    6,5,4,3,2,1; arrays here are joint order 1..6):")
    A("    counts_per_radian = (measuredMax - measuredMin) / (URDF upper - URDF lower);")
    A("    signs = [1,1,1,1,1,1] (physical direction check; endpoint JSON row.sign for")
    A("    M2/M3 was wrong); reference = 2048 -> 0 rad.  Then apply the oracle formula")
    A("    above with llround (half away from zero) and clamp to the EEPROM limits.")
    A("    Cross-checked independently against the 2026-12-15 endpoint JSON/limits")
    A("    and against config/follower_calibration.yaml (exact equality to 1e-9).")
    A("conventions:")
    A("  joint_order: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper]")
    A("  servo_ids: [1, 2, 3, 4, 5, 6]")
    A("  angle_unit: rad")
    A("  count_unit: >-")
    A("    STS3215 position step 0..4095 in the calibrated reported/targetPosition")
    A("    frame (after the endpoint positionCorrection is applied).")
    A("  fields:")
    A("    joints: simulation URDF joint angles [rad], joint order above; the test input.")
    A("    raw_targets: continuous target before rounding/clamping (for debugging).")
    A("    rounded_targets: llround(raw_targets), before clamping.")
    A("    target_counts: final clamped integer targets [counts]; the authoritative output.")
    A("    clipped: true if any joint target was clamped (bridge `clipped` flag).")
    A("    clipped_joints: per-joint clamp flags, joint order.")
    A("  limit_basis: >-")
    A("    The bridge clamps to the live EEPROM minAngleLimit/maxAngleLimit read at")
    A("    preflight; the fixture uses the values written by the 2026-12-15 apply")
    A("    (also recorded in limits-follower.json).")
    A("calibration:")
    A("  signs: " + ylist(signs, 1))
    A("  counts_per_radian: " + ylist(scales, 9))
    A("  reference_counts: " + ylist([2048.0] * 6, 1))
    A("  reference_angles: " + ylist([0.0] * 6, 1))
    A("  expected_position_corrections: " + ilist(new_corr))
    A("  eeprom_min_counts: " + ilist(eep_min))
    A("  eeprom_max_counts: " + ilist(eep_max))
    A("  eeprom_limits:  # per joint, from the 2026-12-15 endpoint apply")
    for i, j in enumerate(JOINTS):
        A(f"    - {{id: {i + 1}, joint: {j}, min_counts: {eep_min[i]}, max_counts: {eep_max[i]}}}")
    A("poses:")
    for p in poses:
        A(f"  - name: {p['name']}")
        A(f"    description: {p['description']}")
        A(f"    joints: {ylist(p['joints'], 9)}")
        A(f"    raw_targets: {ylist(p['raw'], 9)}")
        A(f"    rounded_targets: {ilist(p['rounded'])}")
        A(f"    target_counts: {ilist(p['target'])}")
        A(f"    clipped: {'true' if any(p['clipped']) else 'false'}")
        A("    clipped_joints: [" + ", ".join("true" if c else "false" for c in p["clipped"]) + "]")
    text = "\n".join(L) + "\n"
    os.makedirs(os.path.dirname(OUT_YAML), exist_ok=True)
    with open(OUT_YAML, "w", encoding="utf-8") as fh:
        fh.write(text)
    print("wrote", OUT_YAML, len(text), "bytes")

    # round-trip: parse the YAML we wrote and re-verify every pose with the oracle
    fx = yaml.safe_load(open(OUT_YAML))
    assert fx["format"] == "follower-expected-targets"
    assert fx["calibration"]["signs"] == signs
    assert all(abs(a - b) < 1e-9 for a, b in zip(fx["calibration"]["counts_per_radian"], scales))
    assert fx["calibration"]["eeprom_min_counts"] == eep_min
    assert fx["calibration"]["eeprom_max_counts"] == eep_max
    for entry, ref in zip(fx["poses"], poses):
        assert entry["name"] == ref["name"]
        raw, rounded, target, clipped = evaluate(entry["joints"])
        assert target == entry["target_counts"], (entry["name"], target, entry["target_counts"])
        assert rounded == entry["rounded_targets"]
        assert clipped == entry["clipped_joints"]
        assert any(clipped) == entry["clipped"]
        # raw_targets match to 1e-7 (angles in YAML have 9 decimals)
        assert all(abs(a - b) < 1e-6 for a, b in zip(raw, entry["raw_targets"]))
    print("fixture parse + oracle round-trip: OK (%d poses)" % len(fx["poses"]))
    print("clamp targets lower/upper:", expected_explicit["urdf_lower_limits"], expected_explicit["urdf_upper_limits"])


if __name__ == "__main__":
    main()
