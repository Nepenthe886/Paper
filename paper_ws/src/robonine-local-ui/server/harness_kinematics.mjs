/**
 * harness_kinematics.mjs — SO-101 5 自由度手臂正/逆运动学（纯 JS，无任何依赖）
 *
 * 与现有 C++ 实现 `real/bring_up/src/ik_solver.cpp`（KDL + Eigen）等价：
 *   - 链：base_link → shoulder_link → upper_arm_link → lower_arm_link → wrist_link
 *         → gripper_link → gripper_frame_link（tip = gripper_frame_link）
 *   - 活动关节（顺序）：shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll
 *     （gripper 是第 6 个关节，不参与 IK；gripper_frame_link 是固定关节）
 *   - URDF 固定轴 RPY 约定：R = Rz(yaw) * Ry(pitch) * Rx(roll)
 *   - 关节轴均为 (0,0,1)，关节变换 T = T_origin * Rz(q)
 *   - IK：加权阻尼最小二乘（DLS）
 *       A = W J, b = W e, Δq = Aᵀ(AAᵀ + λ²I)⁻¹b
 *     位置误差 e_p = p_target - p_current（base_link 下），
 *     姿态误差 e_o = log(R_target R_currentᵀ)（base_link 下，与 KDL Jacobian 角速度行同坐标系），
 *     每步按 maxStep 限幅（所有关节同一缩放系数）、按 URDF 限位 ± jointLimitMargin 裁剪。
 *     迭代/收敛判定/最终残差与 C++ 完全一致（含 iterations 计数与 maxIterations 边界）。
 *
 * 所有位姿均在 base_link 下；world → base_link 只是零偏移固定挂接，不参与运动学。
 * 本文件不 import 任何模块，可直接在 Node ESM 与浏览器 ESM 中使用。
 */

/* ================================================================== *
 * 1. 常量：关节名、URDF 限位、IK 默认参数
 * ================================================================== */

/** 参与 IK 的 5 个臂关节，顺序与 URDF 链 base → tip 一致。 */
export const ARM_JOINT_NAMES = Object.freeze([
  'shoulder_pan',
  'shoulder_lift',
  'elbow_flex',
  'wrist_flex',
  'wrist_roll',
]);

/** 全部 6 个关节（5 个臂关节 + gripper），顺序与 URDF 一致。 */
export const JOINT_NAMES = Object.freeze([...ARM_JOINT_NAMES, 'gripper']);

/**
 * 6 个关节的 URDF 限位 `{ [jointName]: [lower, upper] }`（单位 rad）。
 * 数值逐字取自 so101_new_calib_camera.urdf / follower.urdf（两文件该链一致）。
 * gripper 不参与 IK，仅作为常量提供。
 */
export const URDF_LIMITS = Object.freeze({
  shoulder_pan: Object.freeze([-1.91986, 1.91986]),
  shoulder_lift: Object.freeze([-1.74533, 1.74533]),
  elbow_flex: Object.freeze([-1.69, 1.69]),
  wrist_flex: Object.freeze([-1.65806, 1.65806]),
  wrist_roll: Object.freeze([-2.74385, 2.84121]),
  gripper: Object.freeze([-0.174533, 1.74533]),
});

/** solveIK 的默认 options（与 C++ IkSolverOptions / ik_node 参数默认值一致）。 */
export const DEFAULT_IK_OPTIONS = Object.freeze({
  positionTolerance: 1e-4, // m
  orientationTolerance: 1e-3, // rad
  damping: 0.05, // DLS λ
  maxStep: 0.2, // 单次迭代每关节最大步长 [rad]
  jointLimitMargin: 0.01, // 距 URDF 限位的安全边距 [rad]
  maxIterations: 100,
  positionWeight: 1,
  orientationWeight: 1,
});

/* ================================================================== *
 * 2. 基础数学工具（3x3 矩阵 / 向量）
 * ================================================================== */

const IDENTITY3 = [
  [1, 0, 0],
  [0, 1, 0],
  [0, 0, 1],
];

function clamp(value, lower, upper) {
  return value < lower ? lower : value > upper ? upper : value;
}

/** 只接受普通数组或 TypedArray（如 Float64Array），返回长度为 length 的纯数字数组；否则抛错。 */
function readFiniteArray(value, length, label) {
  let source;
  if (Array.isArray(value)) {
    source = value;
  } else if (ArrayBuffer.isView(value) && !(value instanceof DataView)) {
    source = Array.from(value);
  } else {
    throw new TypeError(`${label} must be an array of ${length} finite numbers`);
  }
  if (source.length !== length) {
    throw new RangeError(`${label} must contain ${length} values (got ${source.length})`);
  }
  const out = new Array(length);
  for (let i = 0; i < length; i++) {
    const item = source[i];
    if (typeof item !== 'number' || !Number.isFinite(item)) {
      throw new RangeError(`${label}[${i}] is not a finite number`);
    }
    out[i] = item;
  }
  return out;
}

function mat3Mul(a, b) {
  const out = [
    [0, 0, 0],
    [0, 0, 0],
    [0, 0, 0],
  ];
  for (let i = 0; i < 3; i++) {
    const a0 = a[i][0];
    const a1 = a[i][1];
    const a2 = a[i][2];
    const row = out[i];
    for (let j = 0; j < 3; j++) {
      row[j] = a0 * b[0][j] + a1 * b[1][j] + a2 * b[2][j];
    }
  }
  return out;
}

function mat3Transpose(m) {
  return [
    [m[0][0], m[1][0], m[2][0]],
    [m[0][1], m[1][1], m[2][1]],
    [m[0][2], m[1][2], m[2][2]],
  ];
}

/** 右乘 Rz(angle)：R * Rz(angle)（只用于关节绕自身 z 轴旋转，省去通用矩阵乘）。 */
function mat3MulRz(m, angle) {
  const c = Math.cos(angle);
  const s = Math.sin(angle);
  const out = [
    [0, 0, 0],
    [0, 0, 0],
    [0, 0, 0],
  ];
  for (let i = 0; i < 3; i++) {
    const a = m[i][0];
    const b = m[i][1];
    out[i][0] = c * a + s * b;
    out[i][1] = -s * a + c * b;
    out[i][2] = m[i][2];
  }
  return out;
}

/** 校验并复制 3x3 旋转矩阵。 */
function asRotationMatrix(rotation, label) {
  if (!Array.isArray(rotation) || rotation.length !== 3) {
    throw new TypeError(`${label}: rotation matrix must be a 3x3 array of numbers`);
  }
  const out = [
    [0, 0, 0],
    [0, 0, 0],
    [0, 0, 0],
  ];
  for (let i = 0; i < 3; i++) {
    const row = rotation[i];
    if (!Array.isArray(row) || row.length !== 3) {
      throw new TypeError(`${label}: rotation matrix must be a 3x3 array of numbers`);
    }
    for (let j = 0; j < 3; j++) {
      const value = row[j];
      if (typeof value !== 'number' || !Number.isFinite(value)) {
        throw new RangeError(`${label}: rotation matrix[${i}][${j}] is not a finite number`);
      }
      out[i][j] = value;
    }
  }
  return out;
}

/* ================================================================== *
 * 3. 旋转表示工具（对外导出，可单独使用）
 *    约定：rpy = [roll, pitch, yaw]，quaternion = [x, y, z, w]
 * ================================================================== */

/**
 * 欧拉角 → 旋转矩阵。URDF 固定轴 RPY 约定：R = Rz(yaw) * Ry(pitch) * Rx(roll)。
 * @param {number[]} rpy [roll, pitch, yaw] (rad)
 * @returns {number[][]} 3x3 行主序旋转矩阵
 */
export function rpyToRotation(rpy) {
  const [roll, pitch, yaw] = readFiniteArray(rpy, 3, 'rpyToRotation: rpy');
  const cr = Math.cos(roll);
  const sr = Math.sin(roll);
  const cp = Math.cos(pitch);
  const sp = Math.sin(pitch);
  const cy = Math.cos(yaw);
  const sy = Math.sin(yaw);
  return [
    [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
    [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
    [-sp, cp * sr, cp * cr],
  ];
}

/**
 * 旋转矩阵 → 欧拉角（URDF RPY 约定，R = Rz(yaw)Ry(pitch)Rx(roll)）。
 * pitch ∈ [-π/2, π/2]；万向锁（|pitch| = π/2）时令 roll = 0，yaw 吸收全部旋转。
 * @param {number[][]} rotation 3x3 旋转矩阵
 * @returns {number[]} [roll, pitch, yaw] (rad)
 */
export function rotationToRpy(rotation) {
  const R = asRotationMatrix(rotation, 'rotationToRpy');
  const sp = -R[2][0];
  const cp = Math.hypot(R[0][0], R[1][0]);
  const pitch = Math.atan2(sp, cp);
  let roll;
  let yaw;
  if (cp > 1e-12) {
    roll = Math.atan2(R[2][1], R[2][2]);
    yaw = Math.atan2(R[1][0], R[0][0]);
  } else {
    // 万向锁：pitch = ±π/2，roll 与 yaw 只有组合可辨识，取 roll = 0。
    roll = 0;
    yaw = sp > 0 ? Math.atan2(-R[0][1], R[0][2]) : Math.atan2(R[0][1], R[0][2]);
  }
  return [roll, pitch, yaw];
}

/**
 * 四元数 → 旋转矩阵；输入自动归一化（零四元数 / 非有限值抛错）。
 * @param {number[]} quaternion [x, y, z, w]
 * @returns {number[][]} 3x3 旋转矩阵
 */
export function quatToRotation(quaternion) {
  const q = readFiniteArray(quaternion, 4, 'quatToRotation: quaternion');
  const norm = Math.hypot(q[0], q[1], q[2], q[3]);
  if (!(norm >= 1e-9)) {
    throw new RangeError(
      `quatToRotation: quaternion is not valid (norm=${norm}); zero quaternion is rejected`,
    );
  }
  const x = q[0] / norm;
  const y = q[1] / norm;
  const z = q[2] / norm;
  const w = q[3] / norm;
  const xx = x * x;
  const yy = y * y;
  const zz = z * z;
  const xy = x * y;
  const xz = x * z;
  const yz = y * z;
  const wx = w * x;
  const wy = w * y;
  const wz = w * z;
  return [
    [1 - 2 * (yy + zz), 2 * (xy - wz), 2 * (xz + wy)],
    [2 * (xy + wz), 1 - 2 * (xx + zz), 2 * (yz - wx)],
    [2 * (xz - wy), 2 * (yz + wx), 1 - 2 * (xx + yy)],
  ];
}

/**
 * 旋转矩阵 → 四元数 [x, y, z, w]（单位四元数，取 w ≥ 0 的规范符号）。
 * @param {number[][]} rotation 3x3 旋转矩阵
 * @returns {number[]} [x, y, z, w]
 */
export function rotationToQuat(rotation) {
  const R = asRotationMatrix(rotation, 'rotationToQuat');
  const m00 = R[0][0];
  const m01 = R[0][1];
  const m02 = R[0][2];
  const m10 = R[1][0];
  const m11 = R[1][1];
  const m12 = R[1][2];
  const m20 = R[2][0];
  const m21 = R[2][1];
  const m22 = R[2][2];
  const trace = m00 + m11 + m22;
  let x;
  let y;
  let z;
  let w;
  if (trace > 0) {
    const s = Math.sqrt(trace + 1) * 2; // s = 4w
    w = 0.25 * s;
    x = (m21 - m12) / s;
    y = (m02 - m20) / s;
    z = (m10 - m01) / s;
  } else if (m00 > m11 && m00 > m22) {
    const s = Math.sqrt(Math.max(0, 1 + m00 - m11 - m22)) * 2; // s = 4x
    w = (m21 - m12) / s;
    x = 0.25 * s;
    y = (m01 + m10) / s;
    z = (m02 + m20) / s;
  } else if (m11 > m22) {
    const s = Math.sqrt(Math.max(0, 1 + m11 - m00 - m22)) * 2; // s = 4y
    w = (m02 - m20) / s;
    x = (m01 + m10) / s;
    y = 0.25 * s;
    z = (m12 + m21) / s;
  } else {
    const s = Math.sqrt(Math.max(0, 1 + m22 - m00 - m11)) * 2; // s = 4z
    w = (m10 - m01) / s;
    x = (m02 + m20) / s;
    y = (m12 + m21) / s;
    z = 0.25 * s;
  }
  const norm = Math.hypot(x, y, z, w);
  x /= norm;
  y /= norm;
  z /= norm;
  w /= norm;
  if (w < 0) {
    x = -x;
    y = -y;
    z = -z;
    w = -w;
  }
  return [x, y, z, w];
}

/**
 * 欧拉角 → 四元数 [x, y, z, w]（单位四元数，w ≥ 0）。
 * @param {number[]} rpy [roll, pitch, yaw] (rad)
 * @returns {number[]} [x, y, z, w]
 */
export function rpyToQuat(rpy) {
  const r = readFiniteArray(rpy, 3, 'rpyToQuat: rpy');
  return rotationToQuat(rpyToRotation(r));
}

/**
 * 四元数 → 欧拉角 [roll, pitch, yaw]（自动归一化；零四元数抛错）。
 * @param {number[]} quaternion [x, y, z, w]
 * @returns {number[]} [roll, pitch, yaw] (rad)
 */
export function quatToRpy(quaternion) {
  return rotationToRpy(quatToRotation(quaternion));
}

/* ================================================================== *
 * 4. URDF 运动学链（数值逐字取自 so101_new_calib_camera.urdf）
 * ================================================================== */

/** 5 个活动关节：URDF origin xyz/rpy（axis 均为 (0,0,1)）。 */
const ARM_CHAIN = [
  {
    joint: 'shoulder_pan',
    xyz: [0.0388353, -8.97657e-09, 0.0624],
    rpy: [3.14159, 4.18253e-17, -3.14159],
  },
  {
    joint: 'shoulder_lift',
    xyz: [-0.0303992, -0.0182778, -0.0542],
    rpy: [-1.5708, -1.5708, 0],
  },
  {
    joint: 'elbow_flex',
    xyz: [-0.11257, -0.028, 1.73763e-16],
    rpy: [-3.63608e-16, 8.74301e-16, 1.5708],
  },
  {
    joint: 'wrist_flex',
    xyz: [-0.1349, 0.0052, 3.62355e-17],
    rpy: [4.02456e-15, 8.67362e-16, -1.5708],
  },
  {
    joint: 'wrist_roll',
    xyz: [5.55112e-17, -0.0611, 0.0181],
    rpy: [1.5708, 0.0486795, 3.14159],
  },
];

/** gripper_link → gripper_frame_link 固定关节（tip）。 */
const TIP_FIXED = {
  xyz: [-0.0079, -0.000218121, -0.0981274],
  rpy: [0, 3.14159, 0],
};

// 预计算固定旋转矩阵，避免每次 FK 重复三角函数。
const ARM_LINKS = ARM_CHAIN.map((entry) => ({
  joint: entry.joint,
  xyz: Object.freeze(entry.xyz.slice()),
  rotation: Object.freeze(rpyToRotation(entry.rpy).map((row) => Object.freeze(row))),
}));
const TIP_XYZ = Object.freeze(TIP_FIXED.xyz.slice());
const TIP_ROTATION = Object.freeze(rpyToRotation(TIP_FIXED.rpy).map((row) => Object.freeze(row)));

/* ================================================================== *
 * 5. 正运动学（内部计算 + 导出 fk / fkPose）
 * ================================================================== */

/**
 * 计算 tip 位姿与 5 个关节在 base_link 下的原点/轴向（供 Jacobian 使用）。
 * @param {number[]} q 长度为 5 的臂关节角（rad，按 ARM_JOINT_NAMES 顺序）
 * @returns {{position:number[], rotation:number[][], origins:number[][], axes:number[][]}}
 */
function forwardKinematics(q) {
  let R = IDENTITY3;
  let px = 0;
  let py = 0;
  let pz = 0;
  const origins = new Array(5);
  const axes = new Array(5);
  for (let i = 0; i < ARM_LINKS.length; i++) {
    const link = ARM_LINKS[i];
    // 先应用固定 origin 平移与旋转（关节坐标系），再绕关节 z 轴旋转 q[i]。
    const ox = link.xyz[0];
    const oy = link.xyz[1];
    const oz = link.xyz[2];
    const nx = px + R[0][0] * ox + R[0][1] * oy + R[0][2] * oz;
    const ny = py + R[1][0] * ox + R[1][1] * oy + R[1][2] * oz;
    const nz = pz + R[2][0] * ox + R[2][1] * oy + R[2][2] * oz;
    px = nx;
    py = ny;
    pz = nz;
    R = mat3Mul(R, link.rotation);
    // KDL Jacobian 使用关节坐标系（旋转前）的 z 轴与原点。
    origins[i] = [px, py, pz];
    axes[i] = [R[0][2], R[1][2], R[2][2]];
    R = mat3MulRz(R, q[i]);
  }
  // gripper_link → gripper_frame_link 固定变换。
  const tx = TIP_XYZ[0];
  const ty = TIP_XYZ[1];
  const tz = TIP_XYZ[2];
  const fx = px + R[0][0] * tx + R[0][1] * ty + R[0][2] * tz;
  const fy = py + R[1][0] * tx + R[1][1] * ty + R[1][2] * tz;
  const fz = pz + R[2][0] * tx + R[2][1] * ty + R[2][2] * tz;
  R = mat3Mul(R, TIP_ROTATION);
  return {
    position: [fx, fy, fz],
    rotation: R,
    origins,
    axes,
  };
}

function poseFromFrame(frame) {
  return {
    position: [frame.position[0], frame.position[1], frame.position[2]],
    quaternion: rotationToQuat(frame.rotation),
    rpy: rotationToRpy(frame.rotation),
  };
}

/**
 * 正运动学：5 个臂关节角（rad）→ tip（gripper_frame_link）在 base_link 下的位姿。
 * 输入关节角不做限位裁剪（纯 FK）；非法输入（长度≠5、非有限值）抛错。
 * @param {number[]} joints5 5 个臂关节角，顺序 = ARM_JOINT_NAMES
 * @returns {{position:number[], quaternion:number[], rpy:number[]}}
 */
export function fk(joints5) {
  const q = readFiniteArray(joints5, 5, 'fk: joints5');
  return poseFromFrame(forwardKinematics(q));
}

/**
 * 正运动学（6 关节输入）：忽略 gripper（第 6 个值），等价于 fk(joints6.slice(0,5))。
 * @param {number[]} joints6 6 个关节角，顺序 = JOINT_NAMES
 * @returns {{position:number[], quaternion:number[], rpy:number[]}}
 */
export function fkPose(joints6) {
  const joints = readFiniteArray(joints6, 6, 'fkPose: joints6');
  return poseFromFrame(forwardKinematics(joints.slice(0, 5)));
}

/* ================================================================== *
 * 6. IK 内部工具：姿态误差、几何 Jacobian、加权 DLS 线性求解
 * ================================================================== */

/**
 * 姿态误差向量 = log(R_target * R_currentᵀ)，在 base_link 下。
 * 与 C++ `Eigen::AngleAxisd(target * current.transpose())` 的 angle * axis 等价：
 * 取 E 的规范四元数 [v, w]（w ≥ 0），则误差 = 2·atan2(|v|, w) · v/|v|，主值 angle ∈ [0, π]。
 * @param {number[][]} rotationCurrent 当前姿态 R_current
 * @param {number[][]} rotationTarget 目标姿态 R_target
 * @returns {number[]} [ex, ey, ez]
 */
function rotationErrorVector(rotationCurrent, rotationTarget) {
  const errorMatrix = mat3Mul(rotationTarget, mat3Transpose(rotationCurrent));
  const q = rotationToQuat(errorMatrix); // [x, y, z, w], w >= 0
  const x = q[0];
  const y = q[1];
  const z = q[2];
  const w = q[3];
  const sinHalf = Math.hypot(x, y, z);
  if (sinHalf < 1e-15) {
    return [0, 0, 0];
  }
  const angle = 2 * Math.atan2(sinHalf, w);
  const scale = angle / sinHalf;
  return [scale * x, scale * y, scale * z];
}

/**
 * tip 处几何 Jacobian（6x5，行：vx,vy,vz, wx,wy,wz；列按 ARM_JOINT_NAMES）。
 * 关节 i：J_v = z_i × (p_tip - p_i)，J_w = z_i（base_link 下，与 KDL 一致）。
 * @param {{position:number[], origins:number[][], axes:number[][]}} frame
 * @returns {number[][]} 6x5
 */
function geometricJacobian(frame) {
  const J = [
    [0, 0, 0, 0, 0],
    [0, 0, 0, 0, 0],
    [0, 0, 0, 0, 0],
    [0, 0, 0, 0, 0],
    [0, 0, 0, 0, 0],
    [0, 0, 0, 0, 0],
  ];
  const tx = frame.position[0];
  const ty = frame.position[1];
  const tz = frame.position[2];
  for (let i = 0; i < 5; i++) {
    const zx = frame.axes[i][0];
    const zy = frame.axes[i][1];
    const zz = frame.axes[i][2];
    const dx = tx - frame.origins[i][0];
    const dy = ty - frame.origins[i][1];
    const dz = tz - frame.origins[i][2];
    J[0][i] = zy * dz - zz * dy;
    J[1][i] = zz * dx - zx * dz;
    J[2][i] = zx * dy - zy * dx;
    J[3][i] = zx;
    J[4][i] = zy;
    J[5][i] = zz;
  }
  return J;
}

/** Cholesky 求解对称正定方程组 M x = b（3x3 或 6x6）；非正定返回 null。 */
function solveSymmetricPositiveDefinite(matrix, rhs) {
  const n = rhs.length;
  const L = new Array(n);
  for (let i = 0; i < n; i++) {
    L[i] = new Array(n).fill(0);
  }
  for (let i = 0; i < n; i++) {
    for (let j = 0; j <= i; j++) {
      let sum = matrix[i][j];
      for (let k = 0; k < j; k++) {
        sum -= L[i][k] * L[j][k];
      }
      if (i === j) {
        if (!(sum > 0) || !Number.isFinite(sum)) {
          return null;
        }
        L[i][i] = Math.sqrt(sum);
      } else {
        L[i][j] = sum / L[j][j];
      }
    }
  }
  // 前代：L y = b
  const y = new Array(n).fill(0);
  for (let i = 0; i < n; i++) {
    let sum = rhs[i];
    for (let k = 0; k < i; k++) {
      sum -= L[i][k] * y[k];
    }
    y[i] = sum / L[i][i];
  }
  // 回代：Lᵀ x = y
  const x = new Array(n).fill(0);
  for (let i = n - 1; i >= 0; i--) {
    let sum = y[i];
    for (let k = i + 1; k < n; k++) {
      sum -= L[k][i] * x[k];
    }
    x[i] = sum / L[i][i];
  }
  return x;
}

/* ================================================================== *
 * 7. IK 入口：solveIK
 * ================================================================== */

function formatNumber(value) {
  if (!Number.isFinite(value)) {
    return String(value);
  }
  if (value === 0) {
    return '0';
  }
  return value.toExponential(4);
}

function formatErrorPair(positionError, orientationError) {
  return `position_error=${formatNumber(positionError)} m, orientation_error=${formatNumber(orientationError)} rad`;
}

/** 失败结果：不带 joints 字段；校验类失败时残差为 NaN（未计算），求解失败时为最后迭代残差。 */
function failure(message, { iterations = 0, positionError = NaN, orientationError = NaN } = {}) {
  return {
    success: false,
    positionError,
    orientationError,
    iterations,
    message,
  };
}

/** 合并并校验 options（规则与 C++ IkSolver::initialize 一致）。 */
function resolveOptions(rawOptions) {
  const options = { ...DEFAULT_IK_OPTIONS };
  if (rawOptions !== undefined && rawOptions !== null) {
    if (typeof rawOptions !== 'object' || Array.isArray(rawOptions)) {
      return { error: 'options must be an object' };
    }
    for (const key of Object.keys(DEFAULT_IK_OPTIONS)) {
      const value = rawOptions[key];
      if (value !== undefined && value !== null) {
        options[key] = value;
      }
    }
  }
  const positive = (key) => {
    const v = options[key];
    return typeof v === 'number' && Number.isFinite(v) && v > 0
      ? null
      : `${key} must be a finite number > 0`;
  };
  const nonNegative = (key) => {
    const v = options[key];
    return typeof v === 'number' && Number.isFinite(v) && v >= 0
      ? null
      : `${key} must be a finite number >= 0`;
  };
  const errors = [
    positive('positionWeight'),
    nonNegative('orientationWeight'),
    positive('positionTolerance'),
    positive('orientationTolerance'),
    positive('damping'),
    positive('maxStep'),
    nonNegative('jointLimitMargin'),
  ];
  for (const error of errors) {
    if (error) {
      return { error };
    }
  }
  if (
    typeof options.maxIterations !== 'number' ||
    !Number.isInteger(options.maxIterations) ||
    options.maxIterations < 1 ||
    options.maxIterations > 10000
  ) {
    return { error: 'maxIterations must be an integer within [1, 10000]' };
  }
  for (const name of ARM_JOINT_NAMES) {
    const [lower, upper] = URDF_LIMITS[name];
    if (options.jointLimitMargin >= 0.5 * (upper - lower)) {
      return { error: `jointLimitMargin is too large for joint '${name}'` };
    }
  }
  return { options };
}

/** 按 ARM_JOINT_NAMES 顺序取 URDF 限位（含安全边距）。 */
function activeJointLimits(margin) {
  const lower = new Array(5);
  const upper = new Array(5);
  for (let i = 0; i < 5; i++) {
    const [lo, hi] = URDF_LIMITS[ARM_JOINT_NAMES[i]];
    lower[i] = lo + margin;
    upper[i] = hi - margin;
  }
  return { lower, upper };
}

/**
 * 逆运动学（加权阻尼最小二乘，算法与 C++ IkSolver::solve 逐行对应）。
 *
 * @param {object} request
 * @param {number[]} request.position 目标位置 [x,y,z]（base_link，m）
 * @param {number[]} [request.rpy] 目标姿态 [roll,pitch,yaw]（rad）；与 quaternion 二选一
 * @param {number[]} [request.quaternion] 目标姿态 [x,y,z,w]（会归一化；零四元数拒绝）；
 *        同时提供时优先使用 quaternion
 * @param {number[]} request.seed 5 个臂关节初值（rad，ARM_JOINT_NAMES 顺序；越界会被裁到安全限位内）
 * @param {'position'|'pose'} [request.mode='position'] position = 仅约束 XYZ；pose = 位置 + 姿态
 * @param {object} [request.options] 见 DEFAULT_IK_OPTIONS；缺省字段用默认值
 * @returns {{success:boolean, joints?:number[], positionError:number, orientationError:number,
 *            iterations:number, message:string}}
 *   - success=true 时含 joints（5 个数）；success=false 时不含 joints 字段。
 *   - 成功判定：positionError ≤ positionTolerance，且 pose 模式还要求 orientationError ≤ orientationTolerance。
 *   - 校验类失败（非法参数/初值/零四元数等）时 iterations=0、positionError/orientationError=NaN；
 *     迭代未收敛时为最后一步的残差与已执行步数。
 *   - 任何请求错误都通过返回值报告，不抛异常。
 */
export function solveIK(request) {
  if (request === null || typeof request !== 'object' || Array.isArray(request)) {
    return failure(
      'solveIK expects an object: { position:[x,y,z], rpy:[r,p,y] | quaternion:[x,y,z,w], seed:[5], mode, options }',
    );
  }

  const resolved = resolveOptions(request.options);
  if (resolved.error) {
    return failure(resolved.error);
  }
  const options = resolved.options;

  let mode = request.mode;
  if (mode === undefined || mode === null) {
    mode = 'position';
  }
  if (mode !== 'position' && mode !== 'pose') {
    return failure(`invalid mode '${String(mode)}' (expected 'position' or 'pose')`);
  }
  const poseMode = mode === 'pose';

  // ---- 目标位置 ----
  let targetPosition;
  try {
    targetPosition = readFiniteArray(request.position, 3, 'position');
  } catch (error) {
    return failure(error.message);
  }

  // ---- 目标姿态（两种模式都必须提供合法姿态；position 模式只计算/报告姿态残差，不参与成功判定） ----
  let targetRotation;
  if (request.quaternion !== undefined && request.quaternion !== null) {
    let q;
    try {
      q = readFiniteArray(request.quaternion, 4, 'quaternion');
    } catch (error) {
      return failure(`target orientation is not a valid quaternion: ${error.message}`);
    }
    const norm = Math.hypot(q[0], q[1], q[2], q[3]);
    if (!(norm >= 1e-9)) {
      return failure(
        `target orientation is not a valid quaternion (norm=${formatNumber(norm)}); zero quaternion is rejected`,
      );
    }
    targetRotation = quatToRotation([q[0] / norm, q[1] / norm, q[2] / norm, q[3] / norm]);
  } else if (request.rpy !== undefined && request.rpy !== null) {
    let rpy;
    try {
      rpy = readFiniteArray(request.rpy, 3, 'rpy');
    } catch (error) {
      return failure(`target orientation rpy is invalid: ${error.message}`);
    }
    targetRotation = rpyToRotation(rpy);
  } else {
    return failure(
      'target orientation is required: provide rpy:[roll,pitch,yaw] or quaternion:[x,y,z,w]',
    );
  }

  // ---- 初值 ----
  let seed;
  try {
    seed = readFiniteArray(request.seed, 5, 'seed');
  } catch (error) {
    return failure(`seed is invalid: ${error.message}`);
  }

  // ---- 活动限位（URDF 限位 ± jointLimitMargin）与初值裁剪 ----
  const { lower, upper } = activeJointLimits(options.jointLimitMargin);
  const q = new Array(5);
  for (let i = 0; i < 5; i++) {
    q[i] = clamp(seed[i], lower[i], upper[i]);
  }

  const weights = poseMode
    ? [
        options.positionWeight,
        options.positionWeight,
        options.positionWeight,
        options.orientationWeight,
        options.orientationWeight,
        options.orientationWeight,
      ]
    : [options.positionWeight, options.positionWeight, options.positionWeight];
  const taskRows = poseMode ? 6 : 3;
  const positionTolerance = options.positionTolerance;
  const orientationTolerance = options.orientationTolerance;
  const dampingSquared = options.damping * options.damping;

  let iterations = 0;
  let converged = false;

  for (let iteration = 0; iteration <= options.maxIterations; iteration++) {
    const frame = forwardKinematics(q);
    const positionErrorVector = [
      targetPosition[0] - frame.position[0],
      targetPosition[1] - frame.position[1],
      targetPosition[2] - frame.position[2],
    ];
    const orientationErrorVector = rotationErrorVector(frame.rotation, targetRotation);
    const positionError = Math.hypot(
      positionErrorVector[0],
      positionErrorVector[1],
      positionErrorVector[2],
    );
    const orientationError = Math.hypot(
      orientationErrorVector[0],
      orientationErrorVector[1],
      orientationErrorVector[2],
    );

    // 收敛判定（与 C++ 相同：先评估再判定；pose 模式要求位置与姿态同时达标）。
    if (
      positionError <= positionTolerance &&
      (!poseMode || orientationError <= orientationTolerance)
    ) {
      converged = true;
      break;
    }
    if (iteration === options.maxIterations) {
      break;
    }

    // 加权 DLS：A = W J, b = W e, Δq = Aᵀ(AAᵀ + λ²I)⁻¹b
    const jacobian = geometricJacobian(frame);
    const A = new Array(taskRows);
    const b = new Array(taskRows);
    for (let r = 0; r < taskRows; r++) {
      const weight = weights[r];
      const row = jacobian[r];
      A[r] = [
        weight * row[0],
        weight * row[1],
        weight * row[2],
        weight * row[3],
        weight * row[4],
      ];
      b[r] = weight * (r < 3 ? positionErrorVector[r] : orientationErrorVector[r - 3]);
    }
    // normal = A Aᵀ + λ² I
    const normal = new Array(taskRows);
    for (let r = 0; r < taskRows; r++) {
      normal[r] = new Array(taskRows).fill(0);
    }
    for (let r = 0; r < taskRows; r++) {
      for (let c = 0; c < taskRows; c++) {
        let sum = 0;
        for (let i = 0; i < 5; i++) {
          sum += A[r][i] * A[c][i];
        }
        normal[r][c] = sum + (r === c ? dampingSquared : 0);
      }
    }
    const y = solveSymmetricPositiveDefinite(normal, b);
    if (!y) {
      return failure(
        `IK linear solve failed: normal matrix is not positive definite (iterations=${iterations}, ${formatErrorPair(positionError, orientationError)})`,
        { iterations, positionError, orientationError },
      );
    }
    const delta = [0, 0, 0, 0, 0];
    for (let r = 0; r < taskRows; r++) {
      const yr = y[r];
      for (let i = 0; i < 5; i++) {
        delta[i] += A[r][i] * yr;
      }
    }
    let allFinite = true;
    let maxAbsDelta = 0;
    for (let i = 0; i < 5; i++) {
      if (!Number.isFinite(delta[i])) {
        allFinite = false;
        break;
      }
      const abs = Math.abs(delta[i]);
      if (abs > maxAbsDelta) {
        maxAbsDelta = abs;
      }
    }
    if (!allFinite) {
      return failure(
        `IK linear solve produced non-finite joint increments (iterations=${iterations}, ${formatErrorPair(positionError, orientationError)})`,
        { iterations, positionError, orientationError },
      );
    }
    // 每步 maxStep 限幅（所有关节按同一比例缩放），再裁剪到安全限位。
    const stepScale = maxAbsDelta > options.maxStep ? options.maxStep / maxAbsDelta : 1;
    for (let i = 0; i < 5; i++) {
      q[i] = clamp(q[i] + delta[i] * stepScale, lower[i], upper[i]);
    }
    iterations++;
  }

  // 最终评估（与 C++ 相同：循环结束后再 evaluate 一次，报告返回解/最后迭代的残差）。
  const finalFrame = forwardKinematics(q);
  const finalPositionError = Math.hypot(
    targetPosition[0] - finalFrame.position[0],
    targetPosition[1] - finalFrame.position[1],
    targetPosition[2] - finalFrame.position[2],
  );
  const finalOrientationErrorVector = rotationErrorVector(finalFrame.rotation, targetRotation);
  const finalOrientationError = Math.hypot(
    finalOrientationErrorVector[0],
    finalOrientationErrorVector[1],
    finalOrientationErrorVector[2],
  );

  if (!converged) {
    return failure(
      `IK did not converge within ${iterations} iterations (${formatErrorPair(finalPositionError, finalOrientationError)})`,
      { iterations, positionError: finalPositionError, orientationError: finalOrientationError },
    );
  }

  return {
    success: true,
    joints: [q[0], q[1], q[2], q[3], q[4]],
    positionError: finalPositionError,
    orientationError: finalOrientationError,
    iterations,
    message: `IK converged in ${iterations} iterations (${formatErrorPair(finalPositionError, finalOrientationError)})`,
  };
}

/** 默认导出（便于 `import kinematics from ...`）；命名导出才是主接口。 */
export default {
  ARM_JOINT_NAMES,
  JOINT_NAMES,
  URDF_LIMITS,
  DEFAULT_IK_OPTIONS,
  fk,
  fkPose,
  solveIK,
  rpyToRotation,
  rotationToRpy,
  rpyToQuat,
  quatToRpy,
  quatToRotation,
  rotationToQuat,
};
