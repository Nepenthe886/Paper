#!/usr/bin/env python3
"""Scratch independent verification of the FOLLOWER endpoint calibration and
the inverse mapping (sim URDF joint angle -> follower target reported counts).

Re-derives endpointComputeRow() from robonine-local-ui/server/index.mjs and
checks the values Lead supplied / staged.
"""
import json
import math
import os
import sys

import yaml

EP = "/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/calibrations/endpoint-follower-2026-12-15T05-50-39.318Z.json"
LIM = "/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/calibrations/limits-follower.json"
STAGED = "/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch/real-src/bring_up"
CAL_YAML = os.path.join(STAGED, "config", "follower_calibration.yaml")
FIX_YAML = os.path.join(STAGED, "test", "fixtures", "follower_expected_targets.yaml")

JOINTS = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
# URDF limits, same table as UI URDF_LIMITS.follower
URDF = {
    "shoulder_pan": (-1.91986, 1.91986),
    "shoulder_lift": (-1.74533, 1.74533),
    "elbow_flex": (-1.69, 1.69),
    "wrist_flex": (-1.65806, 1.65806),
    "wrist_roll": (-2.74385, 2.84121),
    "gripper": (-0.174533, 1.74533),
}
# UI REF_ANGLES.follower
REF = {"shoulder_pan": 0.0, "shoulder_lift": 1.3, "elbow_flex": -1.25,
       "wrist_flex": -0.05, "wrist_roll": 0.0, "gripper": -0.174533}
MARGIN = 10

# Values Lead supplied for the YAML
LEAD_SIGNS = [1.0, -1.0, -1.0, 1.0, 1.0, 1.0]
LEAD_SCALES = [708.384986405, 677.522302373, 655.621301775, 693.581655670, 689.518107236, 772.971821427]
LEAD_CORR = [-1563, -1285, 943, -1965, -434, -2027]
LEAD_POSE1 = [2296, 1879, 2343, 2256, 2186, 2434]
LEAD_POSE2 = [2261, 1777, 2179, 2117, 2048, 2434]


def wrap4096(v):
    return ((v % 4096) + 4096) % 4096


def normalize_corr(v):
    w = wrap4096(v)
    return w - 4096 if w > 2047 else w


def llround(x):
    """C++ std::llround: round half away from zero."""
    return int(math.floor(x + 0.5)) if x >= 0 else int(math.ceil(x - 0.5))


def js_round(x):
    """JavaScript Math.round: nearest integer, exact .5 rounds toward +inf."""
    return int(math.floor(x + 0.5))


def main():
    ep = json.load(open(EP))
    lim = json.load(open(LIM))
    rows = {r["id"]: r for r in ep["rows"]}
    print("endpoint row order:", [r["id"] for r in ep["rows"]])
    ok = True

    print("\n=== Re-derive endpointComputeRow (follower) ===")
    derived = {}
    for sid in range(1, 7):
        r = rows[sid]
        name = JOINTS[sid - 1]
        lower, upper = URDF[name]
        ref_angle = REF[name]
        span_angle = upper - lower
        old_corr = r["oldCorr"]
        raw_min = r["measuredMin"] + old_corr
        raw_max = r["measuredMax"] + old_corr
        span = raw_max - raw_min
        raw_ref = 2048 + old_corr

        def raw_at(angle, sign):
            if sign > 0:
                return raw_min + ((angle - lower) / span_angle) * span
            return raw_max - ((angle - lower) / span_angle) * span

        err_plus = wrap4096(raw_at(ref_angle, 1) - raw_ref + 2048) - 2048
        err_minus = wrap4096(raw_at(ref_angle, -1) - raw_ref + 2048) - 2048
        weak = abs(ref_angle - (lower + upper) / 2) < 0.25
        sign = 1 if weak else (1 if abs(err_plus) <= abs(err_minus) else -1)
        raw_zero = raw_at(0.0, sign)
        new_corr = js_round(normalize_corr(raw_zero - 2048))
        scale = span / span_angle
        rep_a = wrap4096(raw_min - new_corr)
        rep_b = wrap4096(raw_max - new_corr)
        rep_min, rep_max = min(rep_a, rep_b), max(rep_a, rep_b)
        eeprom_min = max(0, js_round(rep_min) + MARGIN)
        eeprom_max = min(4095, js_round(rep_max) - MARGIN)
        chosen_err = (err_plus if sign > 0 else err_minus) / scale * 180 / math.pi
        derived[sid] = dict(sign=sign, scale=scale, new_corr=new_corr, rep_min=rep_min, rep_max=rep_max,
                            eeprom_min=eeprom_min, eeprom_max=eeprom_max, weak=weak, raw_min=raw_min,
                            raw_max=raw_max, raw_zero=raw_zero)
        checks = {
            "sign": (sign, r["sign"]), "weak": (weak, r["weakDirection"]),
            "span": (round(span), r["span"]), "scale": (round(scale, 2), r["scale"]),
            "newCorr": (new_corr, r["newCorr"]), "repMin": (js_round(rep_min), r["repMin"]),
            "repMax": (js_round(rep_max), r["repMax"]), "eepromMin": (eeprom_min, r["eepromMin"]),
            "eepromMax": (eeprom_max, r["eepromMax"]),
            "resid": (round(chosen_err, 2), r["referenceResidualDeg"]),
        }
        mism = {k: v for k, v in checks.items() if v[0] != v[1]}
        if mism:
            ok = False
        print(f"M{sid} {name:13s} raw[{raw_min:7.1f},{raw_max:7.1f}] rawZero={raw_zero:8.2f} "
              f"sign={sign:+d} weak={weak} newCorr={new_corr:6d} rep[{rep_min:5.0f},{rep_max:5.0f}] "
              f"eeprom[{eeprom_min},{eeprom_max}] resid={chosen_err:7.2f}deg  {'OK' if not mism else 'MISMATCH ' + str(mism)}")

    print("\n=== limits-follower.json vs endpoint rows ===")
    for sid in range(1, 7):
        lj = lim["joints"][str(sid)]
        d = derived[sid]
        good = (lj["measuredMin"] == d["eeprom_min"] and lj["measuredMax"] == d["eeprom_max"]
                and abs(lj["center"] - (d["eeprom_min"] + d["eeprom_max"]) / 2) < 1e-9
                and lj["span"] == d["eeprom_max"] - d["eeprom_min"])
        ok &= good
        print(f"M{sid}: limits [{lj['measuredMin']},{lj['measuredMax']}] vs endpoint eeprom "
              f"[{d['eeprom_min']},{d['eeprom_max']}] {'OK' if good else 'MISMATCH'}")

    print("\n=== signs / scales / expected_position_corrections supplied by Lead ===")
    signs = [derived[s]["sign"] for s in range(1, 7)]
    scales = [derived[s]["scale"] for s in range(1, 7)]
    corr = [derived[s]["new_corr"] for s in range(1, 7)]
    print("signs:", signs, "OK" if [float(s) for s in signs] == LEAD_SIGNS else f"MISMATCH vs {LEAD_SIGNS}")
    ok &= [float(s) for s in signs] == LEAD_SIGNS
    for i, (a, b) in enumerate(zip(scales, LEAD_SCALES), 1):
        d = a - b
        good = abs(d) < 1e-9
        ok &= good
        print(f"scale M{i}: full={a:.12f} lead={b:.12f} diff={d:+.3e} {'OK' if good else 'MISMATCH'}")
    print("expected_position_corrections:", corr, "OK" if corr == LEAD_CORR else f"MISMATCH vs {LEAD_CORR}")
    ok &= corr == LEAD_CORR

    print("\n=== Inverse mapping: target = round(2048 + sign*(angle)*scale), clamp to EEPROM limits ===")
    lo = [derived[s]["eeprom_min"] for s in range(1, 7)]
    hi = [derived[s]["eeprom_max"] for s in range(1, 7)]
    print("EEPROM limits (joint order 1..6):", list(zip(lo, hi)))

    def target(angles, clamp=True):
        out, clipped = [], []
        for i in range(6):
            raw = 2048.0 + signs[i] * (angles[i] - 0.0) * scales[i]
            r = llround(raw)
            c = max(lo[i], min(hi[i], r)) if clamp else r
            out.append(c)
            clipped.append(c != r)
        return out, clipped

    def angles_from_counts(counts):
        return [signs[i] * (counts[i] - 2048.0) / scales[i] for i in range(6)]

    for label, angles, expected in [
        ("all_zeros", [0.0] * 6, [2048] * 6),
        ("pose1", [0.35, 0.25, -0.45, 0.30, 0.20, 0.50], LEAD_POSE1),
        ("pose2", [0.3, 0.4, -0.2, 0.1, 0.0, 0.5], LEAD_POSE2),
    ]:
        t, clipped = target(angles)
        good = t == expected
        ok &= good
        print(f"{label}: angles={angles}")
        print(f"  raw = {[round(2048.0 + signs[i]*angles[i]*scales[i], 6) for i in range(6)]}")
        print(f"  target={t} clipped={clipped}  expected={expected}  {'OK' if good else 'MISMATCH'}")
        print(f"  round-trip angles from target = {[round(a, 6) for a in angles_from_counts(t)]}")

    print("\n=== Angle ranges and count ranges per joint ===")
    print(f"{'joint':13s} {'sign':>4s} {'scale':>12s} {'repMin':>6s} {'repMax':>6s} {'ang@repMin':>10s} {'ang@repMax':>10s} "
          f"{'angMin':>9s} {'angMax':>9s} {'URDFlo':>9s} {'URDFhi':>9s} {'eepromLo':>8s} {'eepromHi':>8s} "
          f"{'ang@eLo':>9s} {'ang@eHi':>9s}")
    for sid in range(1, 7):
        r = rows[sid]
        d = derived[sid]
        name = JOINTS[sid - 1]
        ulo, uhi = URDF[name]
        s = d["sign"]
        sc = d["scale"]
        a1 = s * (d["rep_min"] - 2048) / sc
        a2 = s * (d["rep_max"] - 2048) / sc
        amin, amax = sorted([a1, a2])
        e1 = s * (d["eeprom_min"] - 2048) / sc
        e2 = s * (d["eeprom_max"] - 2048) / sc
        in_range = (ulo - 0.002 <= amin <= uhi + 0.002) and (ulo - 0.002 <= amax <= uhi + 0.002)
        ok &= in_range
        print(f"{name:13s} {s:+4d} {sc:12.6f} {d['rep_min']:6.0f} {d['rep_max']:6.0f} {a1:10.6f} {a2:10.6f} "
              f"{amin:9.6f} {amax:9.6f} {ulo:9.5f} {uhi:9.5f} {d['eeprom_min']:8d} {d['eeprom_max']:8d} "
              f"{e1:9.6f} {e2:9.6f}  {'OK' if in_range else 'OUT-OF-URDF'}")
    print("note: eeprom soft limits map inside URDF limits; repMin/repMax angle spans may exceed by <0.001 rad")

    print("\n=== Clamp validation cases ===")
    for label, angles in [
        ("beyond_upper", [3.0, 3.0, 3.0, 3.0, 3.0, 3.0]),
        ("beyond_lower", [-3.0, -3.0, -3.0, -3.0, -3.0, -3.0]),
        ("urdf_limits_exact", [URDF[n][1] for n in JOINTS]),
        ("urdf_lower_exact", [URDF[n][0] for n in JOINTS]),
    ]:
        t, clipped = target(angles)
        print(f"{label}: target={t} clipped={clipped}")
    print("clamp target at upper:", hi, "at lower:", lo)

    print("\n=== Near-travel-extremes candidates from endpoint repMin/repMax ===")
    rep_angles = []
    for sid in range(1, 7):
        d = derived[sid]
        s = d["sign"]
        sc = d["scale"]
        # choose the reported-count end that maps to the URDF-lower / upper side
        a_lo = s * (d["rep_min"] - 2048) / sc
        a_hi = s * (d["rep_max"] - 2048) / sc
        rep_angles.append((min(a_lo, a_hi), max(a_lo, a_hi)))
        print(f"M{sid} {JOINTS[sid-1]:13s} rep angles [{min(a_lo, a_hi):.6f}, {max(a_lo, a_hi):.6f}] "
              f"URDF [{URDF[JOINTS[sid-1]][0]:.6f}, {URDF[JOINTS[sid-1]][1]:.6f}]")
    e_angles = []
    for sid in range(1, 7):
        d = derived[sid]
        s = d["sign"]
        sc = d["scale"]
        a_lo = s * (d["eeprom_min"] - 2048) / sc
        a_hi = s * (d["eeprom_max"] - 2048) / sc
        e_angles.append((min(a_lo, a_hi), max(a_lo, a_hi)))
        print(f"M{sid} {JOINTS[sid-1]:13s} eeprom angles [{min(a_lo, a_hi):.6f}, {max(a_lo, a_hi):.6f}] -> counts [{d['eeprom_min']},{d['eeprom_max']}]")

    # ---- staged YAML / fixture cross-check if present ----------------------
    print("\n=== Staged YAML cross-check ===")
    if os.path.exists(CAL_YAML):
        cal = yaml.safe_load(open(CAL_YAML))
        p = cal["follower_bridge"]["ros__parameters"]
        print("staged follower_calibration.yaml keys:", sorted(p.keys()))
        exp = {
            "joint_names": JOINTS,
            "signs": [float(s) for s in signs],
            "counts_per_radian": [round(s, 9) for s in scales],
            "reference_counts": [2048.0] * 6,
            "reference_angles": [0.0] * 6,
            "expected_position_corrections": corr,
        }
        for k, v in exp.items():
            if k not in p:
                print(f"  MISSING key {k}")
                ok = False
                continue
            got = p[k]
            if isinstance(v[0], float):
                good = len(got) == 6 and all(abs(got[i] - v[i]) < 1e-9 for i in range(6))
            else:
                good = list(got) == list(v)
            ok &= good
            print(f"  {k}: {'OK' if good else 'MISMATCH'} got={got}")
    else:
        print("  not yet staged:", CAL_YAML)
    if os.path.exists(FIX_YAML):
        fx = yaml.safe_load(open(FIX_YAML))
        print("staged fixture top-level keys:", list(fx.keys()) if isinstance(fx, dict) else type(fx))
        print("  (full structural cross-check will be done once Lead's fixture is complete)")
    else:
        print("  not yet staged:", FIX_YAML)

    print("\nOVERALL:", "PASS" if ok else "FAIL")
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
