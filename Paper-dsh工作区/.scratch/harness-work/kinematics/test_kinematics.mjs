#!/usr/bin/env node
/**
 * test_kinematics.mjs — harness_kinematics.mjs 自测脚本（纯 Node，无第三方依赖）
 *
 * 运行：node test_kinematics.mjs
 * 退出码：全部通过为 0；有 FAIL 为 1。
 *
 * 覆盖：
 *   A. 导出常量（关节名 / URDF 限位 / 默认 options）
 *   B. FK 基准（IK.md 的 9 位小数期望值、零位、四元数归一化、fkPose 忽略 gripper、非法输入抛错）
 *   C. rpy / quaternion / rotation 往返一致（含万向锁）
 *   D. IK pose 基准（零 seed、rpy 目标、负四元数、非单位四元数、四元数优先、默认 mode）
 *   E. IK position 模式（忽略姿态但报告姿态残差、仍要求合法姿态）
 *   F. 不可达目标 (2,0,0) 两种模式均失败且不返回 joints
 *   G. 非法请求（seed 长度/非有限值、位置、姿态、mode、options、零四元数等）
 *   H. 关节限位/安全边距与初值裁剪（含 C++ GTest 的 margin=0.05 用例）
 *   I. 随机 10 组 FK→IK 自洽（pose 模式零 seed），并给出 near-seed 可达性诊断与 5 批补充统计
 *
 * 开发期另做过 C++ 交叉验证（不在本脚本内，依赖预编译的 C++ libik_solver.a）：
 *   用真实 C++ IkSolver（KDL + Eigen）跑 74 个用例（基准、多初值、随机 FK 目标、任意 6D 姿态、
 *   不可达、精确 π 姿态、自定义 options、成功/失败路径），与 JS 版逐项对比：
 *   - 成功/失败标志与迭代次数 74/74 完全一致；
 *   - FK 最大差 position=2.8e-16 m / quaternion=4.4e-16；
 *   - IK 残差最大差 4.4e-15；成功解关节角最大差 1.2e-14 rad。
 */

import {
  ARM_JOINT_NAMES,
  JOINT_NAMES,
  URDF_LIMITS,
  DEFAULT_IK_OPTIONS,
  fk,
  fkPose,
  solveIK,
  rpyToQuat,
  quatToRpy,
  rpyToRotation,
  rotationToRpy,
  quatToRotation,
  rotationToQuat,
} from './harness_kinematics.mjs';

/* ------------------------------------------------------------------ *
 * 测试框架
 * ------------------------------------------------------------------ */
let passed = 0;
let failed = 0;
const failedNames = [];

function section(title) {
  console.log(`\n=== ${title} ===`);
}

function check(name, condition, detail = '') {
  if (condition) {
    passed += 1;
    console.log(`  PASS  ${name}${detail ? '  [' + detail + ']' : ''}`);
  } else {
    failed += 1;
    failedNames.push(name);
    console.log(`  FAIL  ${name}${detail ? '  [' + detail + ']' : ''}`);
  }
}

function info(message) {
  console.log(`  INFO  ${message}`);
}

function throws(fn) {
  try {
    fn();
    return { threw: false, error: null };
  } catch (error) {
    return { threw: true, error };
  }
}

/* ------------------------------------------------------------------ *
 * 数值工具
 * ------------------------------------------------------------------ */
const REF_Q = [0.35, 0.25, -0.45, 0.30, 0.20];
const ZERO_SEED = [0, 0, 0, 0, 0];
// IK.md / C++ 参考期望（9 位小数）
const REF_POSITION = [0.389817634, -0.129802769, 0.227006501];
const REF_QUATERNION = [0.073542516, 0.737905223, -0.166404467, 0.649920714];

function maxAbsDiff(a, b) {
  let m = 0;
  for (let i = 0; i < a.length; i++) {
    const d = Math.abs(a[i] - b[i]);
    if (d > m) m = d;
  }
  return m;
}

function quatSignAgnosticDiff(q, qRef) {
  const same = maxAbsDiff(q, qRef);
  const flipped = maxAbsDiff(q, qRef.map((v) => -v));
  return Math.min(same, flipped);
}

function quatNorm(q) {
  return Math.hypot(q[0], q[1], q[2], q[3]);
}

/** 两个单位四元数代表的旋转之间的夹角 [rad]（对四元数符号不敏感）。 */
function quatAngle(a, b) {
  const dot = Math.abs(a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3]);
  return 2 * Math.acos(Math.min(1, Math.max(-1, dot)));
}

function vecNorm(v) {
  return Math.hypot(v[0], v[1], v[2]);
}

function withinActiveLimits(joints, margin, eps = 1e-9) {
  return joints.every((value, i) => {
    const [lower, upper] = URDF_LIMITS[ARM_JOINT_NAMES[i]];
    return value >= lower + margin - eps && value <= upper - margin + eps;
  });
}

/** 校验一次成功的 IK 结果：字段、容差、限位、并用 FK 独立复算残差。 */
function validateSuccess(label, result, target, mode, options) {
  const margin = options?.jointLimitMargin ?? DEFAULT_IK_OPTIONS.jointLimitMargin;
  const posTol = options?.positionTolerance ?? DEFAULT_IK_OPTIONS.positionTolerance;
  const oriTol = options?.orientationTolerance ?? DEFAULT_IK_OPTIONS.orientationTolerance;
  const targetQuat = target.quaternion ?? rpyToQuat(target.rpy);
  const problems = [];
  if (result.success !== true) problems.push('success!=true');
  if (!Array.isArray(result.joints) || result.joints.length !== 5) problems.push('joints 不是 5 元数组');
  if (typeof result.message !== 'string' || result.message.length === 0) problems.push('message 为空');
  if (!Number.isFinite(result.positionError) || result.positionError > posTol) problems.push('positionError 超容差');
  if (!Number.isFinite(result.orientationError)) problems.push('orientationError 非有限');
  if (mode === 'pose' && result.orientationError > oriTol) problems.push('orientationError 超容差');
  if (Array.isArray(result.joints) && result.joints.length === 5) {
    if (!result.joints.every(Number.isFinite)) problems.push('joints 含非有限值');
    if (!withinActiveLimits(result.joints, margin)) problems.push('joints 超出限位 ± margin');
    const recomputed = fk(result.joints);
    if (maxAbsDiff(recomputed.position, target.position) > posTol) problems.push('FK 复算位置残差超容差');
    if (mode === 'pose' && quatAngle(recomputed.quaternion, targetQuat) > oriTol) {
      problems.push('FK 复算姿态残差超容差');
    }
  }
  check(label, problems.length === 0, problems.length ? problems.join('; ') : 'success/残差/限位/FK 复算全部通过');
}

/** 校验一次失败结果：不抛异常、success=false、无 joints、message 非空。 */
function expectFailure(label, request, { validation = false } = {}) {
  let result;
  let error = null;
  try {
    result = solveIK(request);
  } catch (caught) {
    error = caught;
  }
  const problems = [];
  if (error) {
    problems.push(`抛异常: ${error.message}`);
  } else {
    if (!result || typeof result !== 'object') {
      problems.push('返回值不是对象');
    } else {
      if (result.success !== false) problems.push('success 不是 false');
      if (Object.prototype.hasOwnProperty.call(result, 'joints')) problems.push('失败结果仍带 joints 字段');
      if (typeof result.message !== 'string' || result.message.length === 0) problems.push('message 为空');
      if (!Number.isFinite(result.iterations) || result.iterations < 0) problems.push('iterations 非法');
      if (validation) {
        if (result.iterations !== 0) problems.push('校验失败 iterations 应为 0');
        if (!Number.isNaN(result.positionError) || !Number.isNaN(result.orientationError)) {
          problems.push('校验失败残差应为 NaN');
        }
      } else if (!Number.isFinite(result.positionError) || !Number.isFinite(result.orientationError)) {
        problems.push('求解失败残差应为有限数');
      }
    }
  }
  check(label, problems.length === 0, problems.length ? problems.join('; ') : result?.message ?? '');
  return result;
}

/* ------------------------------------------------------------------ *
 * A. 导出常量
 * ------------------------------------------------------------------ */
section('A. 导出常量');

check(
  'ARM_JOINT_NAMES 顺序严格一致',
  JSON.stringify(ARM_JOINT_NAMES) ===
    JSON.stringify(['shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll']),
  JSON.stringify(ARM_JOINT_NAMES),
);
check(
  'JOINT_NAMES = 5 臂关节 + gripper',
  JSON.stringify(JOINT_NAMES) === JSON.stringify([...ARM_JOINT_NAMES, 'gripper']),
  JSON.stringify(JOINT_NAMES),
);
const EXPECTED_LIMITS = {
  shoulder_pan: [-1.91986, 1.91986],
  shoulder_lift: [-1.74533, 1.74533],
  elbow_flex: [-1.69, 1.69],
  wrist_flex: [-1.65806, 1.65806],
  wrist_roll: [-2.74385, 2.84121],
  gripper: [-0.174533, 1.74533],
};
const limitsOk =
  Object.keys(URDF_LIMITS).length === 6 &&
  JOINT_NAMES.every(
    (name) =>
      Array.isArray(URDF_LIMITS[name]) &&
      URDF_LIMITS[name].length === 2 &&
      URDF_LIMITS[name][0] === EXPECTED_LIMITS[name][0] &&
      URDF_LIMITS[name][1] === EXPECTED_LIMITS[name][1],
  );
check('URDF_LIMITS 6 个关节限位与 URDF 逐位一致', limitsOk, JSON.stringify(URDF_LIMITS));
const expectedDefaults = {
  positionTolerance: 1e-4,
  orientationTolerance: 1e-3,
  damping: 0.05,
  maxStep: 0.2,
  jointLimitMargin: 0.01,
  maxIterations: 100,
  positionWeight: 1,
  orientationWeight: 1,
};
check(
  'DEFAULT_IK_OPTIONS 与规范默认值一致',
  Object.keys(expectedDefaults).every((key) => DEFAULT_IK_OPTIONS[key] === expectedDefaults[key]),
  JSON.stringify(DEFAULT_IK_OPTIONS),
);
check(
  '函数导出完整',
  ['fk', 'fkPose', 'solveIK', 'rpyToQuat', 'quatToRpy', 'rotationToRpy'].every(
    (name) => typeof { fk, fkPose, solveIK, rpyToQuat, quatToRpy, rotationToRpy }[name] === 'function',
  ),
);

/* ------------------------------------------------------------------ *
 * B. FK
 * ------------------------------------------------------------------ */
section('B. FK 基准');

const fkRef = fk(REF_Q);
const fkPosErr = maxAbsDiff(fkRef.position, REF_POSITION);
const fkQuatErr = quatSignAgnosticDiff(fkRef.quaternion, REF_QUATERNION);
check(
  'FK q=[0.35,0.25,-0.45,0.30,0.20] 位置误差 < 1e-6',
  fkPosErr < 1e-6,
  `max|Δpos|=${fkPosErr.toExponential(3)} m; position=[${fkRef.position.map((v) => v.toFixed(9)).join(', ')}]`,
);
check(
  'FK 四元数误差 < 1e-6（符号等价）',
  fkQuatErr < 1e-6,
  `min-sign max|Δquat|=${fkQuatErr.toExponential(3)}; quaternion=[${fkRef.quaternion.map((v) => v.toFixed(9)).join(', ')}]`,
);
check(
  'FK 输出 quaternion 为单位四元数且 w ≥ 0',
  Math.abs(quatNorm(fkRef.quaternion) - 1) < 1e-12 && fkRef.quaternion[3] >= 0,
  `|q|=${quatNorm(fkRef.quaternion).toFixed(15)}, w=${fkRef.quaternion[3].toFixed(9)}`,
);
check(
  'FK 的 rpy 与 quaternion 表示同一旋转',
  maxAbsDiff(rpyToRotation(fkRef.rpy), quatToRotation(fkRef.quaternion)) < 1e-12 &&
    maxAbsDiff(quatToRpy(fkRef.quaternion), fkRef.rpy) < 1e-9,
  `rpy=[${fkRef.rpy.map((v) => v.toFixed(9)).join(', ')}]`,
);
info(
  `C++ 参考记录（IK.md）：position=(0.389817634, -0.129802769, 0.227006501)，quaternion=(0.073542516, 0.737905223, -0.166404467, 0.649920714)`,
);

// 零位（与 C++ GTest ZeroPoseForwardKinematics 交叉验证）
const fkZero = fk(ZERO_SEED);
check(
  '零位 FK 与 C++ GTest 期望一致',
  Math.abs(fkZero.position[0] - 0.391361) < 1e-4 &&
    Math.abs(fkZero.position[1] - -0.000009) < 1e-4 &&
    Math.abs(fkZero.position[2] - 0.226470) < 1e-4 &&
    Math.abs(Math.abs(fkZero.quaternion[3]) - 0.706900) < 1e-3 &&
    Math.abs(quatNorm(fkZero.quaternion) - 1) < 1e-12,
  `position=[${fkZero.position.map((v) => v.toFixed(9)).join(', ')}], q=[${fkZero.quaternion.map((v) => v.toFixed(9)).join(', ')}]`,
);

// fkPose 忽略 gripper
const fkPoseA = fkPose([...REF_Q, 0.0]);
const fkPoseB = fkPose([...REF_Q, 1.234]);
check(
  'fkPose(joints6) 忽略 gripper 第 6 个关节',
  maxAbsDiff(fkPoseA.position, fkRef.position) < 1e-15 &&
    maxAbsDiff(fkPoseA.quaternion, fkRef.quaternion) < 1e-15 &&
    maxAbsDiff(fkPoseB.position, fkRef.position) < 1e-15 &&
    maxAbsDiff(fkPoseB.quaternion, fkRef.quaternion) < 1e-15,
  '不同 gripper 值得到相同位姿',
);

// 输入不被修改
const inputCopy = REF_Q.slice();
const input6 = [...REF_Q, 0.5];
fk(inputCopy);
fkPose(input6);
check(
  'fk / fkPose 不修改输入数组',
  JSON.stringify(inputCopy) === JSON.stringify(REF_Q) && input6[5] === 0.5,
);

// 非法输入抛错
const badFkCases = [
  ['fk 长度 4', () => fk([0, 0, 0, 0])],
  ['fk 长度 6', () => fk([0, 0, 0, 0, 0, 0])],
  ['fk 含 NaN', () => fk([0, 0, 0, 0, NaN])],
  ['fk 含 Infinity', () => fk([0, 0, 0, 0, Infinity])],
  ['fk 非数组', () => fk('0,0,0,0,0')],
  ['fkPose 长度 5', () => fkPose([0, 0, 0, 0, 0])],
  ['fkPose 含 NaN', () => fkPose([0, 0, 0, 0, 0, NaN])],
];
const badFkResults = badFkCases.map(([label, fn]) => ({ label, ...throws(fn) }));
check(
  'fk / fkPose 对非法输入抛错',
  badFkResults.every((r) => r.threw && r.error instanceof Error && r.error.message.length > 0),
  badFkResults.map((r) => `${r.label}:${r.threw ? 'throw' : 'NO-THROW'}`).join(', '),
);

/* ------------------------------------------------------------------ *
 * C. rpy / quaternion / rotation 往返一致
 * ------------------------------------------------------------------ */
section('C. 旋转表示往返一致');

const rpyCases = [
  ['零', [0, 0, 0]],
  ['一般 1', [0.3, -0.6, 1.2]],
  ['一般 2', [-2.0, 1.0, 0.5]],
  ['一般 3', [2.5, 0.4, -2.8]],
  ['FK 基准姿态', fkRef.rpy],
  ['万向锁 pitch=+π/2', [0.7, Math.PI / 2, -1.1]],
  ['万向锁 pitch=-π/2', [-0.4, -Math.PI / 2, 2.0]],
  ['yaw 接近 ±π', [3.1, 0.1, -3.0]],
];
let roundTripOk = true;
const roundTripDetails = [];
for (const [label, rpy] of rpyCases) {
  const R = rpyToRotation(rpy);
  const q = rpyToQuat(rpy);
  const qFromR = rotationToQuat(R);
  const RFromQ = quatToRotation(q);
  const rpyFromQ = quatToRpy(q);
  const rpyFromR = rotationToRpy(R);
  const RFromRpy2 = rpyToRotation(rpyFromQ);
  const gimbal = Math.abs(Math.abs(rpy[1]) - Math.PI / 2) < 1e-9;
  const nonGimbalInRange = !gimbal && Math.abs(rpy[0]) <= Math.PI && Math.abs(rpy[2]) <= Math.PI;
  const ok =
    Math.abs(quatNorm(q) - 1) < 1e-12 &&
    q[3] >= 0 &&
    quatSignAgnosticDiff(q, qFromR) < 1e-12 &&
    maxAbsDiff(RFromQ, R) < 1e-12 &&
    maxAbsDiff(RFromRpy2, R) < 1e-12 &&
    maxAbsDiff(rpyFromQ, rpyFromR) < 1e-12 &&
    (!nonGimbalInRange || maxAbsDiff(rpyFromQ, rpy) < 1e-12) &&
    (!gimbal ||
      (Math.abs(rpyFromQ[0]) < 1e-12 && Math.abs(Math.abs(rpyFromQ[1]) - Math.PI / 2) < 1e-12));
  if (!ok) {
    roundTripOk = false;
    roundTripDetails.push(label);
  }
}
check(
  `rpy → quat/rotation → rpy 往返一致（${rpyCases.length} 组，含万向锁）`,
  roundTripOk,
  roundTripOk ? '全部误差 < 1e-12' : `失败: ${roundTripDetails.join(', ')}`,
);

// 四元数取负表示同一旋转
const qRef = rpyToQuat([0.4, -0.7, 1.3]);
check(
  '四元数取负得到相同 rpy / 旋转矩阵',
  maxAbsDiff(quatToRpy(qRef.map((v) => -v)), quatToRpy(qRef)) < 1e-12 &&
    maxAbsDiff(quatToRotation(qRef.map((v) => -v)), quatToRotation(qRef)) < 1e-12,
);

// 非单位四元数自动归一化
check(
  '非单位四元数自动归一化',
  maxAbsDiff(quatToRotation([2, 0, 0, 2]), quatToRotation([Math.SQRT1_2, 0, 0, Math.SQRT1_2])) < 1e-12,
);

// 辅助函数对非法输入抛错
const badHelperCases = [
  ['quatToRpy 零四元数', () => quatToRpy([0, 0, 0, 0])],
  ['quatToRotation 零四元数', () => quatToRotation([0, 0, 0, 0])],
  ['rpyToQuat 长度 2', () => rpyToQuat([0.1, 0.2])],
  ['rpyToRotation 含 NaN', () => rpyToRotation([0, NaN, 0])],
  ['rotationToRpy 维度错误', () => rotationToRpy([[1, 0], [0, 1]])],
  ['rotationToQuat 含 Infinity', () => rotationToQuat([[1, 0, 0], [0, 1, 0], [0, 0, Infinity]])],
  ['quatToRpy 非数组', () => quatToRpy('0,0,0,1')],
];
const badHelperResults = badHelperCases.map(([label, fn]) => ({ label, ...throws(fn) }));
check(
  '旋转辅助函数对非法输入抛错',
  badHelperResults.every((r) => r.threw && r.error instanceof Error),
  badHelperResults.map((r) => `${r.label}:${r.threw ? 'throw' : 'NO-THROW'}`).join(', '),
);

/* ------------------------------------------------------------------ *
 * D. IK pose 基准
 * ------------------------------------------------------------------ */
section('D. IK pose 模式基准（零 seed、目标取 IK.md 常量）');

const poseTarget = { position: REF_POSITION, quaternion: REF_QUATERNION };
const poseRes = solveIK({
  position: REF_POSITION,
  quaternion: REF_QUATERNION,
  seed: ZERO_SEED,
  mode: 'pose',
});
info(`pose 结果: ${JSON.stringify(poseRes)}`);
info(
  'C++ 参考记录（IK.md 第 6 节）：11 次迭代, position_error=8.65e-05 m, orientation_error=1.08e-05 rad, ' +
    '解 ≈ [0.35, 0.24906, -0.44827, 0.2992, 0.2]',
);
validateSuccess('pose 零 seed 成功且残差/限位/FK 复算达标', poseRes, poseTarget, 'pose');
check(
  'pose 解接近 [0.35, 0.25, -0.45, 0.30, 0.20]',
  Array.isArray(poseRes.joints) && maxAbsDiff(poseRes.joints, REF_Q) < 0.01,
  poseRes.joints
    ? `解=[${poseRes.joints.map((v) => v.toFixed(6)).join(', ')}], max|Δq|=${maxAbsDiff(poseRes.joints, REF_Q).toExponential(2)}`
    : '无解',
);
check(
  'pose 迭代次数=11、残差与 C++ 参考一致（8.65e-5 m / 1.08e-5 rad）',
  poseRes.iterations === 11 &&
    Math.abs(poseRes.positionError - 8.65e-5) < 1e-6 &&
    Math.abs(poseRes.orientationError - 1.08e-5) < 1e-6,
  `iterations=${poseRes.iterations}, positionError=${poseRes.positionError.toExponential(5)}, orientationError=${poseRes.orientationError.toExponential(5)}`,
);
check(
  '成功 message 含迭代次数与残差',
  /converged in 11 iterations/.test(poseRes.message) &&
    /position_error=/.test(poseRes.message) &&
    /orientation_error=/.test(poseRes.message),
  poseRes.message,
);

// rpy 目标（应得到相同结果）
const poseRpyRes = solveIK({
  position: REF_POSITION,
  rpy: fkRef.rpy,
  seed: ZERO_SEED,
  mode: 'pose',
});
validateSuccess('pose 模式使用 rpy 目标（rpy 与 quaternion 等价）', poseRpyRes, poseTarget, 'pose');
check(
  'rpy 目标与 quaternion 目标迭代次数一致（11）',
  poseRpyRes.iterations === 11,
  `iterations=${poseRpyRes.iterations}, positionError=${poseRpyRes.positionError.toExponential(5)}, orientationError=${poseRpyRes.orientationError.toExponential(5)}`,
);

// 负四元数
const poseNegRes = solveIK({
  position: REF_POSITION,
  quaternion: REF_QUATERNION.map((v) => -v),
  seed: ZERO_SEED,
  mode: 'pose',
});
validateSuccess('pose 模式接受负四元数表示', poseNegRes, poseTarget, 'pose');

// 非单位四元数（自动归一化）
const poseScaledRes = solveIK({
  position: REF_POSITION,
  quaternion: REF_QUATERNION.map((v) => v * 3.7),
  seed: ZERO_SEED,
  mode: 'pose',
});
validateSuccess('pose 模式自动归一化非单位四元数', poseScaledRes, poseTarget, 'pose');

// 同时提供 quaternion 与 rpy 时以 quaternion 为准
const poseBothRes = solveIK({
  position: REF_POSITION,
  quaternion: REF_QUATERNION,
  rpy: [0, 0, 0],
  seed: ZERO_SEED,
  mode: 'pose',
});
check(
  '同时给出 quaternion 与 rpy 时优先 quaternion（文档化行为）',
  poseBothRes.success === true &&
    poseBothRes.orientationError <= 1e-3 &&
    Array.isArray(poseBothRes.joints) &&
    maxAbsDiff(poseBothRes.joints, REF_Q) < 0.01,
  `orientationError=${poseBothRes.orientationError?.toExponential(3)}, iterations=${poseBothRes.iterations}`,
);

// 省略 mode 默认 position（姿态不可达也应成功）
const defaultModeRes = solveIK({ position: REF_POSITION, rpy: [0, 0, 0], seed: ZERO_SEED });
check(
  '省略 mode 时默认 position（姿态不约束）',
  defaultModeRes.success === true &&
    defaultModeRes.positionError <= 1e-4 &&
    defaultModeRes.orientationError > 1e-3 &&
    defaultModeRes.iterations === 7,
  `success=${defaultModeRes.success}, iterations=${defaultModeRes.iterations}, ` +
    `positionError=${defaultModeRes.positionError.toExponential(4)}, orientationError=${defaultModeRes.orientationError.toExponential(4)}`,
);

// 多初值（C++ GTest 的 4 组初值）
const seedCases = [
  ['零 seed', [0, 0, 0, 0, 0]],
  ['seed (-0.4,0.5,-0.3,0.2,-0.3)', [-0.4, 0.5, -0.3, 0.2, -0.3]],
  ['seed (0.1,0.1,-0.1,0.1,0.1)', [0.1, 0.1, -0.1, 0.1, 0.1]],
  ['越界 seed (10,-10,10,-10,10) 被裁剪', [10, -10, 10, -10, 10]],
];
let poseSeedAllOk = true;
const poseSeedDetails = [];
for (const [label, seed] of seedCases) {
  const res = solveIK({ position: REF_POSITION, quaternion: REF_QUATERNION, seed, mode: 'pose' });
  const ok =
    res.success === true &&
    res.positionError <= 1e-4 &&
    res.orientationError <= 1e-3 &&
    Array.isArray(res.joints) &&
    res.joints.length === 5 &&
    withinActiveLimits(res.joints, DEFAULT_IK_OPTIONS.jointLimitMargin) &&
    maxAbsDiff(res.joints, REF_Q) < 0.01;
  if (!ok) poseSeedAllOk = false;
  poseSeedDetails.push(`${label}: ${res.success ? 'ok' : 'FAIL'}(it=${res.iterations})`);
}
check('pose 模式多初值均收敛到同一解（含越界 seed 裁剪）', poseSeedAllOk, poseSeedDetails.join('; '));

/* ------------------------------------------------------------------ *
 * E. IK position 模式
 * ------------------------------------------------------------------ */
section('E. IK position 模式基准');

const posRes = solveIK({
  position: REF_POSITION,
  rpy: [0, 0, 0],
  seed: ZERO_SEED,
  mode: 'position',
});
info(`position 结果: ${JSON.stringify(posRes)}`);
info('C++ 参考记录（IK.md 第 6 节）：7 次迭代, position_error=3.54e-05 m（零四元数、仅位置）；position 模式姿态不受约束');
validateSuccess('position 零 seed 成功且残差/限位/FK 复算达标', posRes, poseTarget, 'position');
check(
  'position 迭代次数=7、位置残差与 C++ 参考一致（3.54e-5 m）',
  posRes.iterations === 7 && Math.abs(posRes.positionError - 3.54e-5) < 1e-7,
  `iterations=${posRes.iterations}, positionError=${posRes.positionError.toExponential(5)}`,
);
check(
  'position 模式忽略姿态但报告姿态残差（> 1e-3 rad）',
  posRes.orientationError > 1e-3 && posRes.orientationError < Math.PI,
  `orientationError=${posRes.orientationError.toFixed(6)} rad, positionError=${posRes.positionError.toExponential(3)} m`,
);
const posFk = fk(posRes.joints);
check(
  'position 解经 FK 复算位置与目标一致（独立残差 ≤ 1e-4 m）',
  vecNorm([
    posFk.position[0] - REF_POSITION[0],
    posFk.position[1] - REF_POSITION[1],
    posFk.position[2] - REF_POSITION[2],
  ]) <= 1e-4,
  `|Δpos|=${vecNorm([
    posFk.position[0] - REF_POSITION[0],
    posFk.position[1] - REF_POSITION[1],
    posFk.position[2] - REF_POSITION[2],
  ]).toExponential(3)} m`,
);

// position 模式用单位四元数也应成功
const posQuatRes = solveIK({
  position: REF_POSITION,
  quaternion: [0, 0, 0, 1],
  seed: ZERO_SEED,
  mode: 'position',
});
check(
  'position 模式接受单位四元数姿态输入',
  posQuatRes.success === true && posQuatRes.positionError <= 1e-4 && posQuatRes.iterations === 7,
  `iterations=${posQuatRes.iterations}, positionError=${posQuatRes.positionError.toExponential(4)}`,
);

// position 模式仍要求合法姿态输入
expectFailure(
  'position 模式缺少姿态输入 → 失败',
  { position: REF_POSITION, seed: ZERO_SEED, mode: 'position' },
  { validation: true },
);
expectFailure(
  'position 模式零四元数 → 失败',
  { position: REF_POSITION, quaternion: [0, 0, 0, 0], seed: ZERO_SEED, mode: 'position' },
  { validation: true },
);

/* ------------------------------------------------------------------ *
 * F. 不可达目标
 * ------------------------------------------------------------------ */
section('F. 不可达目标 (2, 0, 0)');

for (const mode of ['position', 'pose']) {
  const res = expectFailure(`不可达目标 mode=${mode} → success=false 且无 joints`, {
    position: [2, 0, 0],
    rpy: [0, 0, 0],
    seed: ZERO_SEED,
    mode,
  });
  check(
    `不可达目标 mode=${mode} 残差超容差、message 含残差/迭代`,
    res.positionError > 1e-4 &&
      res.iterations === DEFAULT_IK_OPTIONS.maxIterations &&
      /did not converge within 100 iterations/.test(res.message) &&
      /position_error=/.test(res.message) &&
      /orientation_error=/.test(res.message),
    res.message,
  );
}

/* ------------------------------------------------------------------ *
 * G. 非法请求
 * ------------------------------------------------------------------ */
section('G. 非法请求（返回失败对象，不抛异常）');

const baseReq = { position: REF_POSITION, quaternion: REF_QUATERNION, seed: ZERO_SEED, mode: 'pose' };
const invalidRequests = [
  ['无参数', undefined],
  ['null', null],
  ['数组', []],
  ['字符串', 'pose'],
  ['position 缺失', { ...baseReq, position: undefined }],
  ['position 长度 2', { ...baseReq, position: [0.1, 0.2] }],
  ['position 含 NaN', { ...baseReq, position: [NaN, 0, 0] }],
  ['position 含 Infinity', { ...baseReq, position: [0.1, Infinity, 0.2] }],
  ['position 含字符串', { ...baseReq, position: ['0.1', 0, 0] }],
  ['姿态缺失', { position: REF_POSITION, seed: ZERO_SEED, mode: 'pose' }],
  ['rpy 长度 2', { ...baseReq, quaternion: undefined, rpy: [0, 0] }],
  ['rpy 含 NaN', { ...baseReq, quaternion: undefined, rpy: [0, NaN, 0] }],
  ['quaternion 长度 3', { ...baseReq, quaternion: [0, 0, 0] }],
  ['零四元数（pose）', { ...baseReq, quaternion: [0, 0, 0, 0] }],
  ['极小四元数（norm<1e-9）', { ...baseReq, quaternion: [0, 0, 0, 1e-12] }],
  ['quaternion 含 NaN', { ...baseReq, quaternion: [0, 0, NaN, 1] }],
  ['quaternion 含 Infinity', { ...baseReq, quaternion: [0, 0, 0, Infinity] }],
  ['seed 缺失', { position: REF_POSITION, quaternion: REF_QUATERNION, mode: 'pose' }],
  ['seed 长度 4', { ...baseReq, seed: [0, 0, 0, 0] }],
  ['seed 长度 6', { ...baseReq, seed: [0, 0, 0, 0, 0, 0] }],
  ['seed 含 NaN', { ...baseReq, seed: [0, 0, 0, 0, NaN] }],
  ['seed 含 Infinity', { ...baseReq, seed: [0, 0, 0, 0, Infinity] }],
  ['seed 为字符串', { ...baseReq, seed: '0,0,0,0,0' }],
  ['mode 非法 velocity', { ...baseReq, mode: 'velocity' }],
  ['mode 非法数字', { ...baseReq, mode: 42 }],
  ['options 为数组', { ...baseReq, options: [] }],
  ['options 为数字', { ...baseReq, options: 5 }],
  ['damping=0', { ...baseReq, options: { damping: 0 } }],
  ['damping<0', { ...baseReq, options: { damping: -0.1 } }],
  ['positionTolerance=0', { ...baseReq, options: { positionTolerance: 0 } }],
  ['orientationTolerance<0', { ...baseReq, options: { orientationTolerance: -1 } }],
  ['maxStep=0', { ...baseReq, options: { maxStep: 0 } }],
  ['maxIterations=0', { ...baseReq, options: { maxIterations: 0 } }],
  ['maxIterations=10001', { ...baseReq, options: { maxIterations: 10001 } }],
  ['maxIterations=1.5', { ...baseReq, options: { maxIterations: 1.5 } }],
  ['jointLimitMargin<0', { ...baseReq, options: { jointLimitMargin: -0.01 } }],
  ['jointLimitMargin 过大', { ...baseReq, options: { jointLimitMargin: 2 } }],
  ['positionWeight=0', { ...baseReq, options: { positionWeight: 0 } }],
  ['orientationWeight<0', { ...baseReq, options: { orientationWeight: -1 } }],
];
let invalidOk = 0;
for (const [label, request] of invalidRequests) {
  let ok = false;
  try {
    const res = solveIK(request);
    ok =
      res &&
      res.success === false &&
      !Object.prototype.hasOwnProperty.call(res, 'joints') &&
      typeof res.message === 'string' &&
      res.message.length > 0 &&
      res.iterations === 0 &&
      Number.isNaN(res.positionError) &&
      Number.isNaN(res.orientationError);
  } catch {
    ok = false;
  }
  if (ok) invalidOk += 1;
  else console.log(`    （未通过：${label}）`);
}
check(
  `全部 ${invalidRequests.length} 类非法请求均返回失败对象（不抛异常、无 joints、残差 NaN、iterations 0）`,
  invalidOk === invalidRequests.length,
  `${invalidOk}/${invalidRequests.length} 通过`,
);

/* ------------------------------------------------------------------ *
 * H. 限位、安全边距、初值裁剪
 * ------------------------------------------------------------------ */
section('H. 关节限位 / 安全边距 / 初值裁剪');

for (const mode of ['pose', 'position']) {
  const res = solveIK({
    position: REF_POSITION,
    quaternion: REF_QUATERNION,
    seed: [10, -10, 10, -10, 10],
    mode,
  });
  check(
    `mode=${mode} 越界 seed 被裁剪到安全限位内且求解成功`,
    res.success === true &&
      res.positionError <= 1e-4 &&
      withinActiveLimits(res.joints, DEFAULT_IK_OPTIONS.jointLimitMargin) &&
      res.joints[0] <= URDF_LIMITS.shoulder_pan[1] - 0.01 &&
      res.joints[1] >= URDF_LIMITS.shoulder_lift[0] + 0.01,
    res.joints
      ? `joints=[${res.joints.map((v) => v.toFixed(4)).join(', ')}], it=${res.iterations}`
      : res.message,
  );
}

// C++ GTest ReturnedPositionsRespectLimitsAndMargin 用例：goal=[1.8,-1.5,1.4,1.4,2.5], margin=0.05
const marginGoal = [1.8, -1.5, 1.4, 1.4, 2.5];
const marginTarget = fk(marginGoal);
const marginRes = solveIK({
  position: marginTarget.position,
  quaternion: marginTarget.quaternion,
  seed: ZERO_SEED,
  mode: 'position',
  options: { jointLimitMargin: 0.05 },
});
check(
  'jointLimitMargin=0.05 时解严格位于 [lower+0.05, upper-0.05] 且位置收敛',
  marginRes.success === true &&
    marginRes.positionError <= 1e-4 &&
    withinActiveLimits(marginRes.joints, 0.05, 1e-9),
  marginRes.joints
    ? `joints=[${marginRes.joints.map((v) => v.toFixed(4)).join(', ')}], it=${marginRes.iterations}, posErr=${marginRes.positionError.toExponential(3)}`
    : marginRes.message,
);

// 单独的 maxIterations / maxStep / tolerance 选项应生效
const tightIterRes = solveIK({
  position: REF_POSITION,
  quaternion: REF_QUATERNION,
  seed: ZERO_SEED,
  mode: 'pose',
  options: { maxIterations: 3 },
});
check(
  'maxIterations=3 时提前耗尽迭代并失败（不返回 joints）',
  tightIterRes.success === false &&
    tightIterRes.iterations === 3 &&
    !Object.prototype.hasOwnProperty.call(tightIterRes, 'joints') &&
    tightIterRes.positionError > 1e-4 &&
    /did not converge within 3 iterations/.test(tightIterRes.message),
  tightIterRes.message,
);

const looseTolRes = solveIK({
  position: REF_POSITION,
  quaternion: REF_QUATERNION,
  seed: ZERO_SEED,
  mode: 'pose',
  options: { positionTolerance: 0.5, orientationTolerance: 0.5, maxIterations: 1 },
});
check(
  '自定义容差生效（宽松容差下零 seed 即判定成功，iterations=0）',
  looseTolRes.success === true &&
    looseTolRes.iterations === 0 &&
    looseTolRes.positionError <= 0.5 &&
    looseTolRes.orientationError <= 0.5,
  `success=${looseTolRes.success}, iterations=${looseTolRes.iterations}, ` +
    `positionError=${looseTolRes.positionError.toExponential(3)}, orientationError=${looseTolRes.orientationError.toExponential(3)}`,
);

// orientationWeight=0 在 pose 模式下合法，但姿态行权重为 0 → 只把位置驱动到 0，姿态不收敛，
// 因此 pose 模式仍判失败（与 C++ 行为一致：orientation_weight 允许为 0，但 pose 成功要求姿态达标）。
const zeroOriWeightRes = solveIK({
  position: REF_POSITION,
  quaternion: REF_QUATERNION,
  seed: ZERO_SEED,
  mode: 'pose',
  options: { orientationWeight: 0 },
});
check(
  'orientationWeight=0 合法但 pose 模式因姿态未收敛而失败',
  zeroOriWeightRes.success === false &&
    zeroOriWeightRes.iterations === 100 &&
    zeroOriWeightRes.positionError <= 1e-4 &&
    zeroOriWeightRes.orientationError > 1e-3 &&
    !Object.prototype.hasOwnProperty.call(zeroOriWeightRes, 'joints'),
  zeroOriWeightRes.message,
);

// maxStep 限幅：maxStep 很小时迭代次数应更多 / 或不收敛，但不产生 NaN
const tinyStepRes = solveIK({
  position: REF_POSITION,
  quaternion: REF_QUATERNION,
  seed: ZERO_SEED,
  mode: 'pose',
  options: { maxStep: 0.01 },
});
check(
  'maxStep=0.01 生效（迭代次数明显增加，残差数值正常）',
  tinyStepRes.iterations > 11 &&
    Number.isFinite(tinyStepRes.positionError) &&
    Number.isFinite(tinyStepRes.orientationError) &&
    (tinyStepRes.success
      ? tinyStepRes.positionError <= 1e-4 && tinyStepRes.orientationError <= 1e-3
      : tinyStepRes.positionError > 1e-4 || tinyStepRes.orientationError > 1e-3),
  `success=${tinyStepRes.success}, iterations=${tinyStepRes.iterations}, ` +
    `positionError=${tinyStepRes.positionError.toExponential(3)}, orientationError=${tinyStepRes.orientationError.toExponential(3)}`,
);

/* ------------------------------------------------------------------ *
 * I. 随机 10 组 FK→IK 自洽（pose 模式，零 seed）
 * ------------------------------------------------------------------ */
section('I. 随机 10 组 FK→IK 自洽测试（pose 模式，零 seed）');

/** 确定性 PRNG（mulberry32），保证测试可复现。 */
function mulberry32(seed) {
  let a = seed >>> 0;
  return function next() {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const RANDOM_BATCH_SEED = 20261220;
const SAMPLE_SHRINK = 0.05; // 在 [lower+0.05, upper-0.05] 内均匀采样关节角
const PERTURBATION = [0.04, -0.04, 0.04, -0.03, 0.03]; // 与 C++ GTest 相同的近邻扰动

function sampleJoints(rng) {
  return ARM_JOINT_NAMES.map((name) => {
    const [lower, upper] = URDF_LIMITS[name];
    return lower + SAMPLE_SHRINK + (upper - lower - 2 * SAMPLE_SHRINK) * rng();
  });
}

function nearSeedFor(q) {
  return q.map((value, i) => {
    const [lower, upper] = URDF_LIMITS[ARM_JOINT_NAMES[i]];
    return Math.max(lower + 0.02, Math.min(upper - 0.02, value + PERTURBATION[i]));
  });
}

const rng = mulberry32(RANDOM_BATCH_SEED);
const randomRows = [];
let randomSuccess = 0;
let randomNearSuccess = 0;
let randomRecoveredByMoreIterations = 0;
let randomAllResultsValid = true;

for (let k = 0; k < 10; k++) {
  const q = sampleJoints(rng);
  const target = fk(q);
  const result = solveIK({
    position: target.position,
    quaternion: target.quaternion,
    seed: ZERO_SEED,
    mode: 'pose',
  });
  const nearResult = solveIK({
    position: target.position,
    quaternion: target.quaternion,
    seed: nearSeedFor(q),
    mode: 'pose',
  });
  if (nearResult.success) randomNearSuccess += 1;

  let rowValid = true;
  if (result.success) {
    randomSuccess += 1;
    const recomputed = fk(result.joints);
    const posOk = result.positionError <= 1e-4 && maxAbsDiff(recomputed.position, target.position) <= 1e-4;
    const oriOk = result.orientationError <= 1e-3 && quatAngle(recomputed.quaternion, target.quaternion) <= 1e-3;
    const limOk = withinActiveLimits(result.joints, DEFAULT_IK_OPTIONS.jointLimitMargin);
    rowValid = posOk && oriOk && limOk && result.iterations <= 100;
    if (!rowValid) randomAllResultsValid = false;
    console.log(
      `  #${k} q=[${q.map((v) => v.toFixed(3)).join(', ')}] → success  it=${String(result.iterations).padStart(3)}  ` +
        `posErr=${result.positionError.toExponential(3)} m  oriErr=${result.orientationError.toExponential(3)} rad  ` +
        `max|Δq|=${maxAbsDiff(result.joints, q).toFixed(4)}`,
    );
  } else {
    // 失败诊断：near-seed 与增大 maxIterations 重试（仅诊断，不改变正式统计口径）
    const retry = solveIK({
      position: target.position,
      quaternion: target.quaternion,
      seed: ZERO_SEED,
      mode: 'pose',
      options: { maxIterations: 300 },
    });
    if (retry.success) randomRecoveredByMoreIterations += 1;
    rowValid =
      !Object.prototype.hasOwnProperty.call(result, 'joints') &&
      result.iterations === 100 &&
      /did not converge within 100 iterations/.test(result.message) &&
      (result.positionError > 1e-4 || result.orientationError > 1e-3);
    if (!rowValid) randomAllResultsValid = false;
    console.log(
      `  #${k} q=[${q.map((v) => v.toFixed(3)).join(', ')}] → FAIL     it=${result.iterations}  ` +
        `posErr=${result.positionError.toExponential(3)} m  oriErr=${result.orientationError.toExponential(3)} rad  ` +
        `| near-seed=${nearResult.success ? 'ok(it=' + nearResult.iterations + ')' : 'FAIL'}  ` +
        `| 300-it=${retry.success ? 'ok(it=' + retry.iterations + ')' : 'still-fail'}`,
    );
  }
  randomRows.push({ q, result, nearResult });
}

info(`随机采样：PRNG seed=${RANDOM_BATCH_SEED}，关节角在 URDF 限位内收缩 ${SAMPLE_SHRINK} rad 后均匀采样`);
check(
  '随机 10 组中成功结果的残差/限位/FK 复算全部达标；失败结果格式正确',
  randomAllResultsValid,
  '逐组校验通过',
);
check(
  '随机 10 组 pose 零 seed 成功率达到基线（≥ 6/10）',
  randomSuccess >= 6,
  `成功率 ${randomSuccess}/10；所有 10 个目标均由合法关节角 FK 生成，必然可达`,
);
check(
  'near-seed（C++ GTest 同款 ±0.03~0.04 扰动）可解出全部 10 个目标 → 失败来自零 seed 收敛性而非不可达',
  randomNearSuccess === 10,
  `near-seed 成功率 ${randomNearSuccess}/10`,
);
info(
  `随机 10 组零 seed 失败 ${10 - randomSuccess} 组中：near-seed 可解 ${randomNearSuccess - randomSuccess} 组；` +
    `增大 maxIterations 至 300 后可解 ${randomRecoveredByMoreIterations} 组`,
);

// 补充统计：5 批 × 10 组（固定 PRNG，独立于上面的正式 10 组），用于估计成功率量级
let statTotal = 0;
let statPoseZero = 0;
let statPoseNear = 0;
let statPositionZero = 0;
for (let batch = 0; batch < 5; batch++) {
  const batchRng = mulberry32(1000 + batch * 7919);
  for (let k = 0; k < 10; k++) {
    const q = sampleJoints(batchRng);
    const target = fk(q);
    statTotal += 1;
    const rPose = solveIK({
      position: target.position,
      quaternion: target.quaternion,
      seed: ZERO_SEED,
      mode: 'pose',
    });
    if (rPose.success) statPoseZero += 1;
    const rNear = solveIK({
      position: target.position,
      quaternion: target.quaternion,
      seed: nearSeedFor(q),
      mode: 'pose',
    });
    if (rNear.success) statPoseNear += 1;
    const rPos = solveIK({
      position: target.position,
      rpy: target.rpy,
      seed: ZERO_SEED,
      mode: 'position',
    });
    if (rPos.success) statPositionZero += 1;
  }
}
info(
  `补充统计（5 批 × 10 组 = ${statTotal} 个随机目标，关节角全限位均匀采样）：` +
    `pose 零 seed ${statPoseZero}/${statTotal} (${((statPoseZero / statTotal) * 100).toFixed(0)}%)，` +
    `pose near-seed ${statPoseNear}/${statTotal} (${((statPoseNear / statTotal) * 100).toFixed(0)}%)，` +
    `position 零 seed ${statPositionZero}/${statTotal} (${((statPositionZero / statTotal) * 100).toFixed(0)}%)`,
);

/* ------------------------------------------------------------------ *
 * 关键指标汇总
 * ------------------------------------------------------------------ */
console.log('\n=== 关键指标汇总 ===');
console.log(
  `FK 基准误差（q=[0.35,0.25,-0.45,0.30,0.20]）：max|Δposition|=${fkPosErr.toExponential(3)} m，min-sign max|Δquaternion|=${fkQuatErr.toExponential(3)}`,
);
console.log(
  `IK pose（零 seed，IK.md 常量目标）：success=${poseRes.success}，iterations=${poseRes.iterations}，` +
    `positionError=${poseRes.positionError.toExponential(5)} m，orientationError=${poseRes.orientationError.toExponential(5)} rad，` +
    `解=[${poseRes.joints.map((v) => v.toFixed(6)).join(', ')}]`,
);
console.log(
  `IK position（零 seed，rpy=[0,0,0]）：success=${posRes.success}，iterations=${posRes.iterations}，` +
    `positionError=${posRes.positionError.toExponential(5)} m，orientationError=${posRes.orientationError.toExponential(5)} rad`,
);
console.log(`随机 10 组 pose 零 seed：${randomSuccess}/10 成功；near-seed：${randomNearSuccess}/10 成功`);

console.log(`\n=== 测试汇总：${passed} 通过，${failed} 失败（共 ${passed + failed} 项）===`);
if (failed > 0) {
  console.log(`失败项：${failedNames.join(' | ')}`);
  process.exitCode = 1;
} else {
  console.log('全部测试通过 ✅');
  process.exitCode = 0;
}
