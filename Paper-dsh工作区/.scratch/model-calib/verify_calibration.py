#!/usr/bin/env python3
"""Scratch verification of the leader endpoint calibration algebra.

Reads the endpoint JSON written by robonine-local-ui (rows ordered 6..1) and
re-derives endpointComputeRow() from server/index.mjs, then checks the
candidate mapping used by real_bring_up:
    angle = reference_angle + sign * wrap4096(reported - reference_count) / scale
"""
import json
import math
import sys

EP = "/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/calibrations/endpoint-leader-2026-12-15T05-54-17.434Z.json"
LIM = "/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/calibrations/limits-leader.json"

# Order in the YAML / joint order: shoulder_pan..gripper (servo id 1..6)
JOINT_NAMES = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
# from URDF
URDF = {
    "shoulder_pan": (-1.91986, 1.91986),
    "shoulder_lift": (-1.74533, 1.74533),
    "elbow_flex": (-1.69, 1.69),
    "wrist_flex": (-1.65806, 1.65806),
    "wrist_roll": (-2.74385, 2.84121),
    "gripper": (0.0, 0.785398163397),
}
# UI REF_ANGLES[leader]
REF_ANGLES = {"shoulder_pan": 0.0, "shoulder_lift": 1.3, "elbow_flex": -1.25,
              "wrist_flex": -0.05, "wrist_roll": 0.0, "gripper": 0.0}

LIMIT_MARGIN = 10


def wrap4096(v):
    return ((v % 4096) + 4096) % 4096


def normalize_correction(v):
    w = wrap4096(v)
    return w - 4096 if w > 2047 else w


def main():
    ep = json.load(open(EP))
    lim = json.load(open(LIM))
    rows = {r["id"]: r for r in ep["rows"]}
    print("endpoint file row order:", [r["id"] for r in ep["rows"]])
    ok = True

    print("\n=== Re-derive endpointComputeRow and compare with JSON ===")
    for sid in range(1, 7):
        r = rows[sid]
        name = JOINT_NAMES[sid - 1]
        lower, upper = URDF[name]
        ref_angle = REF_ANGLES[name]
        span_angle = upper - lower
        old_corr = r["oldCorr"]
        # measuredMin/Max are UNWRAPPED continuous reported counts (see endpointStartSampling)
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
        new_corr = round(normalize_correction(raw_zero - 2048))
        scale = span / span_angle
        rep_a = wrap4096(raw_min - new_corr)
        rep_b = wrap4096(raw_max - new_corr)
        rep_min, rep_max = min(rep_a, rep_b), max(rep_a, rep_b)
        eeprom_min = max(0, round(rep_min) + LIMIT_MARGIN)
        eeprom_max = min(4095, round(rep_max) - LIMIT_MARGIN)
        chosen_err = (err_plus if sign > 0 else err_minus) / scale * 180 / math.pi

        checks = {
            "sign": (sign, r["sign"]),
            "weakDirection": (weak, r["weakDirection"]),
            "span": (round(span), r["span"]),
            "scale": (round(scale, 2), r["scale"]),
            "newCorr": (new_corr, r["newCorr"]),
            "repMin": (round(rep_min), r["repMin"]),
            "repMax": (round(rep_max), r["repMax"]),
            "eepromMin": (eeprom_min, r["eepromMin"]),
            "eepromMax": (eeprom_max, r["eepromMax"]),
            "referenceResidualDeg": (round(chosen_err, 2), r["referenceResidualDeg"]),
        }
        mism = {k: v for k, v in checks.items() if v[0] != v[1]}
        if mism:
            ok = False
        print(f"M{sid} {name:13s} raw[{raw_min:7.1f},{raw_max:7.1f}] rawZero={raw_zero:8.2f} "
              f"sign={sign:+d} weak={weak} newCorr={new_corr:6d} rep[{rep_min:6.0f},{rep_max:6.0f}] "
              f"resid={chosen_err:7.2f}deg  {'OK' if not mism else 'MISMATCH ' + str(mism)}")

    print("\n=== Candidate mapping: signed angle ranges from repMin/repMax ===")
    print(f"{'joint':13s} {'sign':>4s} {'scale':>8s} {'repMin':>6s} {'repMax':>6s} "
          f"{'ang@repMin':>10s} {'ang@repMax':>10s} {'angMin':>9s} {'angMax':>9s} {'URDFlo':>9s} {'URDFhi':>9s} {'marginLo':>9s} {'marginHi':>9s}")
    total_ok = True
    for sid in range(1, 7):
        r = rows[sid]
        name = JOINT_NAMES[sid - 1]
        lo, hi = URDF[name]
        sign = r["sign"]
        scale = r["scale"]
        refc = 2048
        refa = 0.0
        a_repmin = refa + sign * (r["repMin"] - refc) / scale
        a_repmax = refa + sign * (r["repMax"] - refc) / scale
        amin, amax = min(a_repmin, a_repmax), max(a_repmin, a_repmax)
        # angles of the EEPROM soft limits as seen through the mapping (after apply, counts are final reported counts)
        emin = r["eepromMin"]
        emax = r["eepromMax"]
        alim_a = refa + sign * (emin - refc) / scale
        alim_b = refa + sign * (emax - refc) / scale
        soft_lo, soft_hi = min(alim_a, alim_b), max(alim_a, alim_b)
        in_range = (lo - 0.01 <= amin <= hi + 0.01) and (lo - 0.01 <= amax <= hi + 0.01)
        total_ok &= in_range
        print(f"{name:13s} {sign:+4d} {scale:8.2f} {r['repMin']:6d} {r['repMax']:6d} "
              f"{a_repmin:10.4f} {a_repmax:10.4f} {amin:9.4f} {amax:9.4f} {lo:9.5f} {hi:9.5f} "
              f"{soft_lo:9.4f} {soft_hi:9.4f}  {'OK' if in_range else 'OUT-OF-URDF'}")
    print("all endpoint angle ranges within URDF limits (0.01 rad tol):", total_ok)

    print("\n=== Reference-pose residual: both signs (why sign was chosen / weak default) ===")
    for sid in range(1, 7):
        r = rows[sid]
        name = JOINT_NAMES[sid - 1]
        lower, upper = URDF[name]
        ref_angle = REF_ANGLES[name]
        span_angle = upper - lower
        old_corr = r["oldCorr"]
        raw_min = r["measuredMin"] + old_corr
        raw_max = r["measuredMax"] + old_corr
        raw_ref = 2048 + old_corr
        span = raw_max - raw_min
        scale = span / span_angle

        def ang_at_raw(raw, sign):
            # raw at ref angle: rawMin + (angle-lower)*scale for sign +, rawMax - (angle-lower)*scale for sign -
            return ((raw - raw_min) / scale + lower) if sign > 0 else (upper - (raw - raw_min) / scale)

        # residual as UI computes: count difference at reference angle, i.e. angle implied by raw_ref minus ref_angle
        ang_plus = ang_at_raw(raw_ref, 1)
        ang_minus = ang_at_raw(raw_ref, -1)
        res_plus = (ang_plus - ref_angle) * 180 / math.pi
        res_minus = (ang_minus - ref_angle) * 180 / math.pi
        print(f"M{sid} {name:13s} refAngle={ref_angle:6.2f} rawRef={raw_ref:7.1f}  "
              f"sign+ implies {ang_plus:7.3f} rad (resid {res_plus:+8.2f} deg)  "
              f"sign- implies {ang_minus:7.3f} rad (resid {res_minus:+8.2f} deg)  chosen={r['sign']:+d}")

    print("\n=== limits-leader.json check (should equal endpoint eeprom limits) ===")
    for sid in range(1, 7):
        lj = lim["joints"][str(sid)]
        r = rows[sid]
        good = (lj["measuredMin"] == r["eepromMin"] and lj["measuredMax"] == r["eepromMax"]
                and abs(lj["center"] - (r["eepromMin"] + r["eepromMax"]) / 2) < 1e-9
                and lj["span"] == r["eepromMax"] - r["eepromMin"])
        ok &= good
        print(f"M{sid}: limits measured[{lj['measuredMin']},{lj['measuredMax']}] vs endpoint eeprom[{r['eepromMin']},{r['eepromMax']}] "
              f"center={lj['center']} span={lj['span']} {'OK' if good else 'MISMATCH'}")

    print("\n=== Wrap / offset analysis ===")
    for sid in range(1, 7):
        r = rows[sid]
        sign = r["sign"]
        scale = r["scale"]
        dmin = r["repMin"] - 2048
        dmax = r["repMax"] - 2048
        print(f"M{sid}: reported delta range [{dmin},{dmax}] counts, |delta|max={max(abs(dmin),abs(dmax))} "
              f"vs half-turn 2048 -> {'no wrap ambiguity' if max(abs(dmin),abs(dmax)) < 2048 else 'WRAP RISK'}; "
              f"angle at half-turn = {2048/scale:.4f} rad")

    print("\n=== Expected values for candidate YAML ===")
    signs = [float(rows[s]["sign"]) for s in range(1, 7)]
    scales = [float(rows[s]["scale"]) for s in range(1, 7)]
    print("joint_names =", JOINT_NAMES)
    print("signs =", [int(x) for x in signs])
    print("counts_per_radian =", scales)
    print("reference_counts = [2048, ...]")
    print("reference_angles = [0, ...]")

    if not (ok and total_ok):
        sys.exit(1)


if __name__ == "__main__":
    main()
