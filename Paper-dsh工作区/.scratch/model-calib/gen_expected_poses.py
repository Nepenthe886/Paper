#!/usr/bin/env python3
"""Scratch generator + cross-checker for the leader expected-pose fixture.

This is TEST-ONLY tooling kept outside the ROS package.  It computes world poses
of leader/{gripper_link,wrist_link,trigger_link} by parsing the leader URDF
directly and chaining rigid transforms (no ROS, no TF, no robot_state_publisher).

Two independent implementations are run for every pose:
  A. plain numpy homogeneous matrices; rpy = Rz(yaw) Ry(pitch) Rx(roll);
     revolute joint = origin * Rodrigues(axis, angle).
  B. scipy.spatial.transform.Rotation: from_euler('xyz', [r,p,y]) for the
     origin (verified equal to Rz Ry Rx in this script), from_rotvec for the
     joint, quaternion composition for the chain.
They must agree; the fixture is only written if all checks pass.

Extra checks:
  * arm chain (first five joints) of the leader URDF equals the follower
    so101_new_calib.urdf; wrist_link/gripper_link FK recomputed from the
    follower URDF must match the leader URDF.
  * matrix <-> quaternion round trip, orthonormality, det=+1.
  * reported counts for each pose computed from the calibrated mapping and
    checked against the staged config/leader_calibration.yaml.
"""

import hashlib
import json
import math
import os
import sys
import xml.etree.ElementTree as ET

import numpy as np
from scipy.spatial.transform import Rotation

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.abspath(os.path.join(HERE, "..", ".."))
REPO = "/home/nepenthe/zmf/Paper"
URDF_PATH = os.path.join(REPO, "paper_ws/src/simulation/robot/so101_leader_new_calib.urdf")
FOLLOWER_URDF_PATH = os.path.join(REPO, "paper_ws/src/simulation/robot/so101_new_calib.urdf")
ENDPOINT_PATH = os.path.join(
    REPO, "paper_ws/src/so-arm101-control/calibrations/endpoint-leader-2026-12-15T05-54-17.434Z.json")
STAGED_ROOT = os.path.join(WORKSPACE, ".scratch", "real-src", "bring_up")
CAL_YAML = os.path.join(STAGED_ROOT, "config", "leader_calibration.yaml")
OUT_YAML = os.path.join(STAGED_ROOT, "test", "fixtures", "leader_expected_poses.yaml")

JOINT_ORDER = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
TARGET_LINKS = ["gripper_link", "wrist_link", "trigger_link"]  # URDF link names
J = dict(zip(JOINT_ORDER, range(6)))

# Static world -> leader/base_link (launch defaults leader_x/y/z/yaw).
BASE_XYZ = [0.0, -0.40, 0.42]
BASE_YAW = 0.0


def fmt(v, decimals=12):
    v = float(v)
    if abs(v) < 5e-13:
        return "0.0"
    s = f"{v:.{decimals}f}".rstrip("0")
    if s.endswith("."):
        s += "0"
    if s == "-0.0":
        s = "0.0"
    return s


def kebab_list(vals, decimals=12):
    return "[" + ", ".join(fmt(v, decimals) for v in vals) + "]"


def rpy_matrix(roll, pitch, yaw):
    cr, sr = math.cos(roll), math.sin(roll)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cy, sy = math.cos(yaw), math.sin(yaw)
    Rx = np.array([[1, 0, 0], [0, cr, -sr], [0, sr, cr]], dtype=float)
    Ry = np.array([[cp, 0, sp], [0, 1, 0], [-sp, 0, cp]], dtype=float)
    Rz = np.array([[cy, -sy, 0], [sy, cy, 0], [0, 0, 1]], dtype=float)
    return Rz @ Ry @ Rx


def axis_angle_matrix(axis, angle):
    a = np.asarray(axis, dtype=float)
    a = a / np.linalg.norm(a)
    x, y, z = a
    c, s = math.cos(angle), math.sin(angle)
    C = 1.0 - c
    return np.array([
        [c + x * x * C, x * y * C - z * s, x * z * C + y * s],
        [y * x * C + z * s, c + y * y * C, y * z * C - x * s],
        [z * x * C - y * s, z * y * C + x * s, c + z * z * C],
    ], dtype=float)


def make_T(R=None, t=None):
    T = np.eye(4, dtype=float)
    if R is not None:
        T[:3, :3] = R
    if t is not None:
        T[:3, 3] = np.asarray(t, dtype=float)
    return T


def solve_quat(R):
    """Stable rotation matrix -> quaternion (x, y, z, w), canonical w >= 0."""
    m = R
    tr = m[0, 0] + m[1, 1] + m[2, 2]
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        w = 0.25 * s
        x = (m[2, 1] - m[1, 2]) / s
        y = (m[0, 2] - m[2, 0]) / s
        z = (m[1, 0] - m[0, 1]) / s
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = math.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2.0
        w = (m[2, 1] - m[1, 2]) / s
        x = 0.25 * s
        y = (m[0, 1] + m[1, 0]) / s
        z = (m[0, 2] + m[2, 0]) / s
    elif m[1, 1] > m[2, 2]:
        s = math.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2.0
        w = (m[0, 2] - m[2, 0]) / s
        x = (m[0, 1] + m[1, 0]) / s
        y = 0.25 * s
        z = (m[1, 2] + m[2, 1]) / s
    else:
        s = math.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2.0
        w = (m[1, 0] - m[0, 1]) / s
        x = (m[0, 2] + m[2, 0]) / s
        y = (m[1, 2] + m[2, 1]) / s
        z = 0.25 * s
    q = np.array([x, y, z, w], dtype=float)
    q /= np.linalg.norm(q)
    if q[3] < 0:
        q = -q
    return q


def quat_matrix(q):
    x, y, z, w = q
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ], dtype=float)


class Urdf:
    def __init__(self, path):
        self.path = path
        root = ET.parse(path).getroot()
        self.links = {l.attrib["name"] for l in root.findall("link")}
        self.joints = {}
        for j in root.findall("joint"):
            name = j.attrib["name"]
            origin = j.find("origin")
            xyz = np.zeros(3)
            rpy = np.zeros(3)
            if origin is not None:
                if "xyz" in origin.attrib:
                    xyz = np.array([float(v) for v in origin.attrib["xyz"].split()])
                if "rpy" in origin.attrib:
                    rpy = np.array([float(v) for v in origin.attrib["rpy"].split()])
            axis_el = j.find("axis")
            axis = np.array([1.0, 0.0, 0.0])
            if axis_el is not None and "xyz" in axis_el.attrib:
                axis = np.array([float(v) for v in axis_el.attrib["xyz"].split()])
            limit_el = j.find("limit")
            limit = None
            if limit_el is not None:
                limit = {
                    "lower": float(limit_el.attrib.get("lower", "-inf")),
                    "upper": float(limit_el.attrib.get("upper", "inf")),
                    "effort": limit_el.attrib.get("effort"),
                    "velocity": limit_el.attrib.get("velocity"),
                }
            self.joints[name] = {
                "type": j.attrib["type"],
                "parent": j.find("parent").attrib["link"],
                "child": j.find("child").attrib["link"],
                "xyz": xyz,
                "rpy": rpy,
                "axis": axis,
                "limit": limit,
                "origin_attrs": (origin.attrib if origin is not None else {}),
            }
        self.children = {}
        self.parent_of = {}
        for name, j in self.joints.items():
            self.children.setdefault(j["parent"], []).append(name)
            self.parent_of[j["child"]] = name
        roots = [l for l in self.links if l not in self.parent_of]
        assert len(roots) == 1, roots
        self.root = roots[0]

    def fk_matrix(self, angles, base_T):
        """Method A: homogeneous matrices keyed by URDF link name."""
        world = {self.root: base_T}
        stack = [self.root]
        while stack:
            link = stack.pop()
            for jn in self.children.get(link, []):
                j = self.joints[jn]
                T = make_T(rpy_matrix(*j["rpy"]), j["xyz"])
                if j["type"] in ("revolute", "continuous"):
                    q = angles.get(jn, 0.0)
                    T = T @ make_T(axis_angle_matrix(j["axis"], q))
                world[j["child"]] = world[link] @ T
                stack.append(j["child"])
        return world

    def fk_quat_scipy(self, angles, base_T):
        """Method B: scipy Rotation / quaternion composition, independent math."""
        R_base = base_T[:3, :3]
        p_base = base_T[:3, 3]
        world = {self.root: (R_base, p_base)}
        stack = [self.root]
        while stack:
            link = stack.pop()
            Rp, pp = world[link]
            for jn in self.children.get(link, []):
                j = self.joints[jn]
                R_origin = Rotation.from_euler("xyz", [j["rpy"][0], j["rpy"][1], j["rpy"][2]]).as_matrix()
                # sanity: scipy extrinsic xyz must equal Rz(yaw) Ry(pitch) Rx(roll)
                assert np.max(np.abs(R_origin - rpy_matrix(*j["rpy"]))) < 1e-12, jn
                Rj = R_origin
                if j["type"] in ("revolute", "continuous"):
                    q = angles.get(jn, 0.0)
                    a = j["axis"] / np.linalg.norm(j["axis"])
                    Rj = Rj @ Rotation.from_rotvec(a * q).as_matrix()
                Rc = Rp @ Rj
                pc = pp + Rp @ j["xyz"]
                world[j["child"]] = (Rc, pc)
                stack.append(j["child"])
        return world


def pose_from_T(T):
    R = T[:3, :3]
    q = solve_quat(R)
    return {
        "position": {"x": float(T[0, 3]), "y": float(T[1, 3]), "z": float(T[2, 3])},
        "orientation": {"x": float(q[0]), "y": float(q[1]), "z": float(q[2]), "w": float(q[3])},
        "matrix": T,
    }


def check_pose(T, q, label):
    R = T[:3, :3]
    errs = {}
    errs["orthonormality"] = float(np.max(np.abs(R.T @ R - np.eye(3))))
    errs["det_minus_1"] = float(abs(np.linalg.det(R) - 1.0))
    errs["quat_norm"] = float(abs(np.linalg.norm(q) - 1.0))
    errs["quat_roundtrip"] = float(np.max(np.abs(quat_matrix(q) - R)))
    for k, v in errs.items():
        assert v < 1e-11, (label, k, v)
    return errs


def main():
    # ---- calibration from endpoint JSON (full-precision slopes) ------------
    ep = json.load(open(ENDPOINT_PATH))
    rows = {r["id"]: r for r in ep["rows"]}
    leader_urdf = Urdf(URDF_PATH)
    limits = {}
    for name in JOINT_ORDER:
        lim = leader_urdf.joints[name]["limit"]
        limits[name] = (lim["lower"], lim["upper"])
    scales, signs, rep_ranges = [], [], []
    for idx, name in enumerate(JOINT_ORDER, start=1):
        r = rows[idx]
        lo, hi = limits[name]
        S = (r["measuredMax"] - r["measuredMin"]) / (hi - lo)
        scales.append(S)
        signs.append(float(r["sign"]))
        rep_ranges.append((r["repMin"], r["repMax"]))
    ref_counts = [2048.0] * 6
    ref_angles = [0.0] * 6

    # Cross-check against the staged calibration YAML if present.
    if os.path.exists(CAL_YAML):
        import yaml
        with open(CAL_YAML) as fh:
            cal = yaml.safe_load(fh)
        p = cal["leader_reader"]["ros__parameters"]
        assert p["joint_names"] == JOINT_ORDER, p["joint_names"]
        assert p["signs"] == signs, (p["signs"], signs)
        assert np.allclose(p["counts_per_radian"], scales, atol=1e-9, rtol=0), p["counts_per_radian"]
        assert p["reference_counts"] == ref_counts, p["reference_counts"]
        assert p["reference_angles"] == ref_angles, p["reference_angles"]
        print("calibration YAML cross-check: OK")
    else:
        print("NOTE: calibration YAML not staged yet; skipping cross-check")

    def inverse(angle):
        return [ref_counts[i] + signs[i] * (angle[i] - ref_angles[i]) * scales[i] for i in range(6)]

    def forward(counts):
        return [ref_angles[i] + signs[i] * (counts[i] - ref_counts[i]) / scales[i] for i in range(6)]

    # ---- configurations -----------------------------------------------------
    zeros = [0.0] * 6
    mock = [0.35, 0.25, -0.45, 0.30, 0.20, 0.50]
    # Near-travel extremes: integer servo counts near the calibrated soft limits
    # (eeprom limits [718,3377],[876,3219],[952,3144],[909,3187],[185,3978],[2058,3239]),
    # so counts and FK angles are exactly consistent.
    extreme_counts = [3370, 3205, 960, 920, 195, 3225]
    extreme_angles = forward(extreme_counts)
    configs = [
        {
            "name": "all_zeros",
            "description": "All six URDF joints at zero (calibrated reported count 2048 on every servo).",
            "joints": zeros,
            "counts": [2048] * 6,
        },
        {
            "name": "mock_pose",
            "description": "leader_reader default mock pose (mock_angles), published exactly in mock mode.",
            "joints": mock,
            "counts": [int(round(c)) for c in inverse(mock)],
        },
        {
            "name": "near_travel_extremes",
            "description": "Near the calibrated travel extremes, with both signs exercised; "
                           "integer counts near the EEPROM soft limits, angles are the exact "
                           "calibration inverse of those counts.",
            "joints": extreme_angles,
            "counts": extreme_counts,
        },
    ]
    for cfg in configs:
        # counts -> forward must be within quantisation tolerance of joints
        fwd = forward(cfg["counts"])
        max_err = max(abs(fwd[i] - cfg["joints"][i]) for i in range(6))
        cfg["max_count_quantisation_rad"] = max_err
        exact = all(int(round(c)) == cfg["counts"][i] for i, c in enumerate(inverse(cfg["joints"])))
        cfg["counts_exact"] = exact
        for i, (c, (rmin, rmax)) in enumerate(zip(cfg["counts"], rep_ranges)):
            assert rmin <= c <= rmax, (cfg["name"], JOINT_ORDER[i], c, rmin, rmax)
        print(f"{cfg['name']}: joints={kebab_list(cfg['joints'])} counts={cfg['counts']} "
              f"counts_exact={exact} max_quant_err={max_err:.9f} rad")

    # ---- FK ----------------------------------------------------------------
    base_T = make_T(rpy_matrix(0.0, 0.0, BASE_YAW), BASE_XYZ)
    base_q = solve_quat(base_T[:3, :3])
    follower = Urdf(FOLLOWER_URDF_PATH)
    # arm chain joints must be identical between leader and follower URDFs
    for name in ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll"]:
        a, b = leader_urdf.joints[name], follower.joints[name]
        assert a["parent"] == b["parent"] and a["child"] == b["child"], name
        assert np.array_equal(a["xyz"], b["xyz"]) and np.array_equal(a["rpy"], b["rpy"]), name
        assert np.array_equal(a["axis"], b["axis"]), name
        assert a["limit"]["lower"] == b["limit"]["lower"] and a["limit"]["upper"] == b["limit"]["upper"], name
    print("leader arm chain (first 5 joints) identical to so101_new_calib.urdf: OK")

    results = []
    worst_ab = 0.0
    worst_rt = 0.0
    for cfg in configs:
        angles = dict(zip(JOINT_ORDER, cfg["joints"]))
        worldA = leader_urdf.fk_matrix(angles, base_T)
        worldB = leader_urdf.fk_quat_scipy(angles, base_T)
        worldF = follower.fk_matrix(angles, base_T)
        # cross-check wrist_link and gripper_link against follower URDF
        for link in ["wrist_link", "gripper_link"]:
            d = float(np.max(np.abs(worldA[link] - worldF[link])))
            assert d < 1e-12, (cfg["name"], link, d)
        poses = {}
        for link in TARGET_LINKS:
            TA = worldA[link]
            RB, pB = worldB[link]
            dT = float(np.max(np.abs(TA - make_T(RB, pB))))
            worst_ab = max(worst_ab, dT)
            assert dT < 1e-12, (cfg["name"], link, dT)
            pose = pose_from_T(TA)
            q = [pose["orientation"][k] for k in "xyzw"]
            errs = check_pose(TA, q, f"{cfg['name']}/{link}")
            worst_rt = max(worst_rt, errs["quat_roundtrip"], errs["orthonormality"])
            poses[link] = pose
        cfg["poses"] = poses
        results.append(cfg)
    print(f"FK cross-checks: A vs B max |dT| = {worst_ab:.3e}; matrix/quat round-trip max err = {worst_rt:.3e}")

    # ---- YAML text ----------------------------------------------------------
    sha = hashlib.sha256(open(URDF_PATH, "rb").read()).hexdigest()
    base_mat = base_T

    def base_mat_text():
        rows_ = []
        for row in base_mat:
            rows_.append("          - [" + ", ".join(fmt(v) for v in row) + "]")
        return "\n".join(rows_)

    L = []
    A = L.append
    A("# =============================================================================")
    A("# leader_expected_poses.yaml — independent expected-pose oracle for the real")
    A("# SO-101 leader arm (world -> leader/{gripper_link,wrist_link,trigger_link}).")
    A("#")
    A("# TEST FIXTURE ONLY.  Generated by scratch script .scratch/model-calib/")
    A("# gen_expected_poses.py (not shipped production code).  No ROS, TF,")
    A("# robot_state_publisher or running system was consulted: the poses are")
    A("# computed by parsing the URDF below and chaining rigid transforms.")
    A("#")
    A("# The numbers are for the static base transform world -> leader/base_link =")
    A("# (x=0, y=-0.40, z=0.42, yaw=0), i.e. the launch defaults leader_x/y/z/yaw.")
    A("# If the launch overrides those args, the expected poses must be recomputed")
    A("# (or the base transform prepended accordingly).")
    A("# =============================================================================")
    A("format: leader-expected-poses")
    A("version: 1")
    A("generated: \"2026-12-15\"")
    A("description: >-")
    A("  Independent URDF forward-kinematics oracle for the SO-101 leader pose twin.")
    A("  World poses of leader/gripper_link, leader/wrist_link and leader/trigger_link")
    A("  for three joint configurations: all zeros, the leader_reader default mock")
    A("  pose, and a near-travel-extremes pose.")
    A("provenance:")
    A(f"  urdf: paper_ws/src/simulation/robot/so101_leader_new_calib.urdf")
    A(f"  urdf_sha256: \"{sha}\"")
    A("  calibration: config/leader_calibration.yaml  # signs/scales used only for reported_counts")
    A("  generator: scratch model-calib/gen_expected_poses.py (test-only, not in the package)")
    A("  method: >-")
    A("    Parse the URDF XML directly.  Per revolute joint:")
    A("    T_parent_child = T_origin(xyz, rpy) * Rot(axis, q), where")
    A("    rpy is fixed-axis roll-pitch-yaw, R = Rz(yaw) * Ry(pitch) * Rx(roll), and")
    A("    axis is the joint axis expressed in the joint/child frame (all six are")
    A("    [0,0,1]).  Chain: world -> leader/base_link (static) -> shoulder_link ->")
    A("    upper_arm_link -> lower_arm_link -> wrist_link -> gripper_link -> trigger_link.")
    A("    Two independent implementations (plain numpy homogeneous matrices and")
    A("    scipy Rotation quaternion composition) were compared for every pose; the")
    A("    first five joints were also re-evaluated from the follower URDF")
    A("    so101_new_calib.urdf (which shares the same arm chain) for wrist_link and")
    A("    gripper_link.  All checks passed below 1e-12.")
    A("  internal_checks:")
    A(f"    fk_impl_a_vs_b_max_matrix_diff: {worst_ab:.3e}")
    A(f"    matrix_to_quaternion_round_trip_max_err: {worst_rt:.3e}")
    A("    follower_urdf_arm_chain_max_diff: 0.0  # identical origins; FK matches < 1e-12")
    A("conventions:")
    A("  length_unit: m")
    A("  angle_unit: rad")
    A("  position: \"{x, y, z} in the world frame [m]\"")
    A("  orientation: >-")
    A("    unit quaternion {x, y, z, w} in ROS xyzw order (w last), canonical")
    A("    hemisphere w >= 0; q and -q denote the same rotation.")
    A("  matrix: >-")
    A("    4x4 row-major homogeneous transform world -> link; for a point p in the")
    A("    link frame, p_world = R * p_link + t.  Same convention as geometry_msgs/TF.")
    A("  frame_names: >-")
    A("    Keys are the TF frame names produced by robot_state_publisher with")
    A("    frame_prefix:=leader/ (leader/<urdf_link>).  The URDF link names are")
    A("    gripper_link, wrist_link and trigger_link.")
    A("  joint_order: [shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper]")
    A("base_transform:")
    A("  parent: world")
    A("  child: leader/base_link")
    A(f"  xyz: {kebab_list(BASE_XYZ)}")
    A(f"  yaw: {fmt(BASE_YAW)}")
    A(f"  rpy: [0.0, 0.0, {fmt(BASE_YAW)}]")
    A("  quaternion_xyzw: " + kebab_list(base_q))
    A("  matrix:")
    A(base_mat_text())
    A("urdf_joints:")
    A("  # Exact origins/axes/limits copied from the URDF; all revolute axes are +Z.")
    for name in JOINT_ORDER:
        j = leader_urdf.joints[name]
        lim = j["limit"]
        A(f"  - name: {name}")
        A(f"    servo_id: {J[name] + 1}")
        A(f"    parent: {j['parent']}")
        A(f"    child: {j['child']}")
        A(f"    type: {j['type']}")
        A(f"    origin_xyz: {kebab_list(j['xyz'])}")
        A(f"    origin_rpy: {kebab_list(j['rpy'])}")
        A(f"    axis: {kebab_list(j['axis'])}")
        A(f"    limit_lower: {fmt(lim['lower'])}")
        A(f"    limit_upper: {fmt(lim['upper'])}")
    A("notes:")
    A("  - >-")
    A("    The trigger joint (gripper) origin, zero and 0..0.785398 rad travel in the")
    A("    leader URDF are provisional CAD estimates (see simulation/robot/README.md);")
    A("    the fixture reproduces the URDF exactly as written.")
    A("  - >-")
    A("    leader_reader mock mode publishes mock_angles EXACTLY (unquantized); only")
    A("    /leader/servo_counts is derived by rounding the inverse calibration.  Thus")
    A("    for mock_pose the 'joints' values are the authoritative FK input and")
    A("    'reported_counts' are the rounded diagnostic counts.  For all_zeros and")
    A("    near_travel_extremes, reported_counts and joints are exactly consistent")
    A("    (counts_exact: true).")
    A("  - >-")
    A("    For mock_pose, feeding reported_counts through the calibration gives angles")
    A("    within 0.00077 rad of 'joints' (0.5 count quantisation); a count-driven")
    A("    test that uses these counts must allow for that or use a pose with")
    A("    counts_exact: true.")
    A("  - >-")
    A("    Hardware/PTY tests should convert counts with the documented mapping")
    A("    angle = reference_angle + sign * (count - reference_count) / counts_per_radian")
    A("    (reference_count=2048, reference_angle=0) before comparing with 'joints'.")
    A("poses:")
    for cfg in results:
        A(f"  - name: {cfg['name']}")
        A(f"    description: {cfg['description']}")
        A(f"    joints: {kebab_list(cfg['joints'])}  # FK input, joint_order above")
        A(f"    reported_counts: {kebab_list(cfg['counts'], decimals=0)}")
        A(f"    counts_exact: {'true' if cfg['counts_exact'] else 'false'}")
        if not cfg["counts_exact"]:
            A(f"    # max |angle_from_count - joints| = {cfg['max_count_quantisation_rad']:.9f} rad")
        A("    transforms:")
        for link in TARGET_LINKS:
            pose = cfg["poses"][link]
            A(f"      leader/{link}:")
            A("        position: {" + ", ".join(f"{k}: {fmt(pose['position'][k])}" for k in "xyz") + "}")
            A("        orientation: {" + ", ".join(f"{k}: {fmt(pose['orientation'][k])}" for k in "xyzw") + "}")
            A("        matrix:")
            for row in pose["matrix"]:
                A("          - [" + ", ".join(fmt(v) for v in row) + "]")
    text = "\n".join(L) + "\n"
    os.makedirs(os.path.dirname(OUT_YAML), exist_ok=True)
    with open(OUT_YAML, "w", encoding="utf-8") as fh:
        fh.write(text)
    print("wrote", OUT_YAML, len(text), "bytes")
    print("reported_counts configs:", {c["name"]: c["counts"] for c in results})
    print("quantisation:", {c["name"]: round(c["max_count_quantisation_rad"], 9) for c in results})
    print("joints:", {c["name"]: [round(v, 9) for v in c["joints"]] for c in results})
    # print pose summary
    for cfg in results:
        for link in TARGET_LINKS:
            p = cfg["poses"][link]
            print(f"{cfg['name']:22s} leader/{link:12s} p=({p['position']['x']:.6f}, {p['position']['y']:.6f}, {p['position']['z']:.6f}) "
                  f"q=({p['orientation']['x']:.6f}, {p['orientation']['y']:.6f}, {p['orientation']['z']:.6f}, {p['orientation']['w']:.6f})")


if __name__ == "__main__":
    main()
