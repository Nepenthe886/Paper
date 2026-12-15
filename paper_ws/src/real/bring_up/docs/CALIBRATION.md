# Follower calibration and target mapping (CALIBRATION)

Applies to the `real_bring_up` package: `follower_bridge`,
`config/follower_calibration.yaml` and
`test/fixtures/follower_expected_targets.yaml`.

Calibration date: **2026-12-15** (endpoint calibration applied to the follower
EEPROM at 05:50:39 UTC).

> **2026-12-15 22:18 — physical direction correction.** A real-arm direction
> check showed that **M2 (shoulder_lift) and M3 (elbow_flex) moved opposite to
> RViz** with the endpoint-derived signs `-1`. Both signs were corrected to
> **+1**; all six `signs` are now `+1` (matching the upstream SO-101 default
> map). `counts_per_radian`, `reference_*`, `expected_position_corrections`
> and the EEPROM limits are unchanged. The endpoint sign inference used the
> old hand-pose reference data and was wrong for M2/M3 — **never take
> direction from the endpoint JSON; use the physical check in §4.**

**Architecture.** The physical follower mirrors the *simulated* follower shown
in Gazebo/RViz2: `follower_bridge` subscribes to the simulation's
`/joint_states`, maps URDF joint angles to STS3215 target positions, clamps
them to the follower's EEPROM limits and writes RAM targets.  This note
describes that inverse mapping.

> 摘要：物理从臂跟随仿真从臂。`follower_bridge` 把仿真 URDF 关节角换算为
> STS3215 目标位置计数，并夹紧到舵机 EEPROM 软限位。标定数据来自 2026-12-15
> 对从臂执行的端点标定（`endpoint-follower-2026-12-15T05-50-39.318Z.json`）；
> **M2/M3 方向于 2026-12-15 22:18 根据实机观察修正为 +1**（端点推导的 -1 是错误的）。

---

## TL;DR / 速查

Mapping (joint order: `shoulder_pan`, `shoulder_lift`, `elbow_flex`,
`wrist_flex`, `wrist_roll`, `gripper`):

```text
raw_target_i       = reference_counts[i] + signs[i] * (angle_i - reference_angles[i]) * counts_per_radian[i]
target_count_i     = clamp( llround(raw_target_i), minAngleLimit_i, maxAngleLimit_i )   # limits read from servo EEPROM
```

| Parameter | Value (joint order 1..6) |
| --- | --- |
| `joint_names` | shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper |
| `signs` | `[1.0, 1.0, 1.0, 1.0, 1.0, 1.0]` (M2/M3 physically corrected 2026-12-15 22:18) |
| `counts_per_radian` | `[708.384986405, 677.522302373, 655.621301775, 693.581655670, 689.518107236, 772.971821427]` |
| `reference_counts` | `[2048.0, 2048.0, 2048.0, 2048.0, 2048.0, 2048.0]` |
| `reference_angles` | `[0.0, 0.0, 0.0, 0.0, 0.0, 0.0]` |
| `expected_position_corrections` | `[-1563, -1285, 943, -1965, -434, -2027]` |

EEPROM limit ranges written by the 2026-12-15 apply (the bridge **reads the
live registers** and clamps to those, it does not hard-code these numbers):

| Servo ID | Joint | EEPROM `minAngleLimit` | EEPROM `maxAngleLimit` |
| --- | --- | --- | --- |
| 1 | shoulder_pan | 698 | 3398 |
| 2 | shoulder_lift | 875 | 3220 |
| 3 | elbow_flex | 950 | 3146 |
| 4 | wrist_flex | 908 | 3188 |
| 5 | wrist_roll | 166 | 3997 |
| 6 | gripper | 1923 | 3387 |

---

## 1. Source data and provenance

| Item | Path / value |
| --- | --- |
| Endpoint JSON | `paper_ws/src/so-arm101-control/calibrations/endpoint-follower-2026-12-15T05-50-39.318Z.json` (rows stored in order **6,5,4,3,2,1**) |
| Soft limits | `paper_ws/src/so-arm101-control/calibrations/limits-follower.json` |
| UI computation | `paper_ws/src/robonine-local-ui/server/index.mjs`: `endpointComputeRow()`, `URDF_LIMITS.follower`, `REF_ANGLES.follower`, `endpointApply()` |
| Apply log | `paper_ws/src/robonine-local-ui/logs/ui-2026-12-15.log` lines 155–166 |
| Simulation URDF | `paper_ws/src/simulation/robot/so101_new_calib.urdf` (also `so101_new_calib_camera.urdf`; same joint limits) |

Endpoint calibration procedure on 2026-12-15 (follower): torque was released,
each joint was swept by hand to both mechanical stops while the UI sampled
`presentPosition`, then `endpointApply()` wrote each servo's
`positionCorrection` and `minAngleLimit`/`maxAngleLimit` with readback
verification (`settings.save(..., {verify:true})` + explicit read-back check).
The apply completed at 05:50:39.330 UTC
(`[端点] follower 端点标定写入完成`).

**Important details when reading the endpoint JSON**

* Rows are listed in order **6,5,4,3,2,1**.  All arrays in this package are in
  joint order **1..6** (servo ID = joint index + 1).
* `measuredMin`/`measuredMax` are **unwrapped continuous reported counts**
  recorded with the *old* correction active (the sampler accumulates
  `wrap4096` steps, so M3 has `-154`).  Raw counts are
  `raw = measured + oldCorr`; do not treat the measured values as 0..4095.
* `newCorr` and the EEPROM limits in the JSON/`limits-follower.json` are the
  values the UI actually wrote; `counts_per_radian` below are the
  **unrounded** slopes `(measuredMax - measuredMin)/(upper - lower)` that
  `endpointComputeRow()` used internally before rounding `row.scale` to 2
  decimals.
* `referenceAngle` in the JSON (0, 1.3, -1.25, -0.05, 0, -0.174533) is the old
  hand-set "arm horizontal / gripper closed" pose, used only to choose the
  sign.  After this endpoint apply the reported count **2048** is URDF angle
  **0** for every joint, so `reference_counts = 2048` and
  `reference_angles = 0` — do **not** copy the JSON `referenceAngle` into the
  YAML.
* `limits-follower.json` is a mirror of the endpoint EEPROM limits
  (`eepromMin`/`eepromMax`); `measuredMin`/`measuredMax` in that file are the
  EEPROM limits, **not** the raw sweep endpoints.

---

## 2. Derivation

The endpoint method assumes the two measured mechanical stops correspond to
the URDF joint limits `[lower, upper]`.  For each joint the UI computes:

```text
span_counts = rawMax - rawMin                  # raw = measured + oldCorr
counts_per_radian = span_counts / (upper - lower)
raw_at(angle, sign) = sign > 0 ? rawMin + (angle - lower) * scale
                                : rawMax - (angle - lower) * scale
raw_zero = raw_at(0, sign)
newCorr  = normalize_to_[-2048,2047](raw_zero - 2048)      # JS Math.round
repMin/Max = wrap4096(rawMin - newCorr), wrap4096(rawMax - newCorr)
eepromMin  = max(0, round(repMin) + 10)
eepromMax  = min(4095, round(repMax) - 10)
```

Writing `positionCorrection = newCorr` makes the servo report
`reported = wrap4096(raw - newCorr)`, so `reported = 2048` at joint angle 0.
Between the two stops this is linear, hence the inverse mapping used by the
bridge:

```text
raw_target = 2048 + sign * angle * counts_per_radian
target     = clamp(llround(raw_target), minAngleLimit, maxAngleLimit)
```

JS `Math.round` vs C++ rounding — **M2 subtlety**: for shoulder_lift,
`rawZero = 4858.5`, so `rawZero - 2048 = 2810.5` and after wrapping
`newCorr = -1285.5`.  JavaScript `Math.round(-1285.5)` rounds toward +∞ and
gives **-1285**, so the applied correction and EEPROM limits are
`-1285` / `[875, 3220]`.  `std::llround(-1285.5)` would give `-1286`; do not
recompute the EEPROM record from endpoint counts in C++ with `llround`.
The values in `expected_position_corrections` and the EEPROM limit table above
are the recorded/applied ones.  (The *target* rounding in
`FollowerCalibration::angles_to_counts` uses `std::llround`, half away from
zero, which is the intended behaviour for position targets.)

**Independent check (2026-12-15, scratch `model-calib/verify_follower.py`):**
re-implementing `endpointComputeRow()` from the endpoint JSON reproduces for
all six rows: sign, weakDirection, span, rounded scale, `newCorr`, `repMin/Max`,
`eepromMin/Max`, old-pose residual (within 0.01°), and `limits-follower.json`
matches the endpoint EEPROM limits.  The full-precision slopes match the YAML
to < 1e-9 counts/rad.

---

## 3. Endpoint data and signed angle ranges

Endpoint sweep data (rows re-ordered to joint order 1..6; `oldCorr` is the
correction that was active during the sweep):

| Joint (ID) | `oldCorr` | measuredMin..Max (old-reported, unwrapped) | rawMin..Max | endpoint sign* | span [counts] | `counts_per_radian` = span/(upper−lower) | weakDirection | old-pose residual |
| --- | ---: | ---: | ---: | :---: | ---: | ---: | :---: | ---: |
| shoulder_pan (1) | -1561 | 686 .. 3406 | -875 .. 1845 | + | 2720 | 708.384986405 (2720/3.83972) | true | -0.16° |
| shoulder_lift (2) | 1817 | 1859 .. 4224 | 3676 .. 6041 | − | 2365 | 677.522302373 (2365/3.49066) | false | 9.53° |
| elbow_flex (3) | 2037 | -154 .. 2062 | 1883 .. 4099 | − | 2216 | 655.621301775 (2216/3.38) | false | -23.99° |
| wrist_flex (4) | 1110 | 1919 .. 4219 | 3029 .. 5329 | + | 2300 | 693.581655670 (2300/3.31612) | true | 81.48° |
| wrist_roll (5) | -420 | 142 .. 3993 | -278 .. 3573 | + | 3851 | 689.518107236 (3851/5.58506) | true | -1.17° |
| gripper (6) | 1944 | 2038 .. 3522 | 3982 .. 5466 | + | 1484 | 772.971821427 (1484/1.919863) | false | -0.74° |

*\* **Endpoint sign is historical only and is NOT the live direction.** The
  live `signs` are all `+1`; see §4. The endpoint sign for M2/M3 was wrong
  (confirmed on hardware). Zero and scale in the table below did not depend on
  that sign choice.

Limits and mapping table:

| Joint (ID) | `newCorr` (EEPROM) | `repMin..repMax` | EEPROM limits [min,max] | URDF limits [lower,upper] | angle at repMin..repMax (sorted) | angle at EEPROM limits (sorted) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| shoulder_pan (1) | -1563 | 688 .. 3408 | 698 .. 3398 | -1.91986 .. 1.91986 | -1.919860 .. 1.919860 | -1.905743 .. 1.905743 |
| shoulder_lift (2) | -1285 | 865 .. 3230 | 875 .. 3220 | -1.74533 .. 1.74533 | -1.744592 .. 1.746068 | -1.729832 .. 1.731308 |
| elbow_flex (3) | 943 | 940 .. 3156 | 950 .. 3146 | -1.69000 .. 1.69000 | -1.690000 .. 1.690000 | -1.674747 .. 1.674747 |
| wrist_flex (4) | -1965 | 898 .. 3198 | 908 .. 3188 | -1.65806 .. 1.65806 | -1.658060 .. 1.658060 | -1.643642 .. 1.643642 |
| wrist_roll (5) | -434 | 156 .. 4007 | 166 .. 3997 | -2.74385 .. 2.84121 | -2.743945 .. 2.841115 | -2.729442 .. 2.826612 |
| gripper (6) | -2027 | 1913 .. 3397 | 1923 .. 3387 | -0.174533 .. 1.745330 | -0.174651 .. 1.745212 | -0.161714 .. 1.732275 |

Notes:

* `repMin`/`repMax` are the reported-count values at the measured mechanical
  stops.  `eepromMin/Max` = `repMin/Max` shrunk by the 10-count safety margin.
* At the stops the mapped angle deviates from the URDF limit by **≤ 0.00074 rad
  (0.042°)** because the measured stops are integer counts: M1/M3/M4 match
  exactly; M2's range is shifted up by 0.000738 rad (upper end slightly past
  the limit), M5 down by 0.000095 rad and M6 down by 0.000118 rad (lower end
  slightly past the limit).  All EEPROM-limit angles are inside the URDF
  limits.
* Soft-limit clamp: the bridge clamps to the EEPROM limits, which are already
  10 counts inside the physical stops; at exact travel ends the real arm can
  therefore be **up to ~0.9° short of the simulation/RViz pose** (the
  EEPROM-limit angles above, max ~0.016 rad short at the extreme).  This is
  intentional safety margin and is what the fixture's clamp rows encode.
* All six live `signs` are `+1`, so a **larger** sim angle gives a **larger**
  target count for every joint.  `wrist_roll` is asymmetric
  (`-2.74385 .. +2.84121`), so its target range is not centred on 2048
  (EEPROM counts 166..3997).

---

## 4. Sign choices and hardware direction verification

`signs = [+1, +1, +1, +1, +1, +1]` (all joints move in the same direction as
the simulation angle).

* **M2 shoulder_lift and M3 elbow_flex: +1 (physically corrected).** The
  endpoint calibration inferred `-1` from the old hand-pose reference data.
  On the real arm (2026-12-15 22:18) the physical M2 and M3 moved **opposite**
  to RViz with `-1`; flipping both to `+1` made them follow RViz. This also
  matches the upstream default map (`so101-encoder-map.json`: positive counts
  increase each URDF joint angle) and the upstream “positive counts increase
  angle” convention. The old-pose residual table (`M2 −9.53°` with −,
  `M3 −23.99°` with −) was based on a reference pose captured with gravity
  acting on free joints and is **not** a reliable direction oracle.
* **M1 shoulder_pan, M4 wrist_flex, M5 wrist_roll: +1 default.** The endpoint
  calibration could not determine these directions from the old pose
  (M4's old-pose residual is 81.48°, unusable); they remain the default `+1`.
  They happen to agree with the physical check so far (only M2/M3 were observed
  reversed) and with the upstream default map, but a quick single-joint check
  is still recommended.
* **M6 gripper: +1.** Smaller target count = smaller/closed angle
  (`lower = -0.174533` rad at count 1913, `upper = 1.74533` rad at count 3397).
* **Important remaining caveat (zero/scale):** the endpoint method still
  derives zero from the midpoint of the mechanical stops and scale from
  `span / URDF range`; this is not a direct measurement of URDF angles. If,
  after the direction fix, the real arm is still offset at all-zero or
  over/under-travels, re-zero at the standard SO-101 reference pose and use the
  nominal `4096/(2π) = 651.898646904 counts/rad` (or an independently measured
  value) — see §6 and the user-facing notes.

### Direction check on the real arm / 实机方向检查

1. Confirm the EEPROM state first (preflight or manual read): every servo's
   `positionCorrection` must equal `expected_position_corrections`
   `[-1563, -1285, 943, -1965, -434, -2027]` (IDs 1..6).  With
   `verify_calibration:=true` (default) the bridge performs this preflight at
   startup and refuses to drive the servos if any correction differs.  If the
   corrections differ, the 2026-12-15 endpoint apply is not present and this
   mapping does not apply.
2. Clear the workspace around the physical follower (arm can move up to its
   full range).  Keep the power switch/emergency stop within reach.
   **Startup behaviour:** on connect the bridge seeds each servo's target with
   its current `presentPosition` and enables/keeps torque, so the arm holds
   its current pose first; tracking then moves it toward the simulation pose
   under the speed/acceleration limits.  On exit it holds the last target and
   torque stays enabled (power off to release the arm).
3. From the all-zero simulation pose (follower at 0 rad; the real follower
   should target 2048 on all servos), command **small** offsets one joint at a
   time, e.g. ±0.10 rad, and compare the real arm's motion with the simulated
   model in RViz2:
   * `shoulder_pan`: +0.10 → target 2119; check the base rotates the same way
     as the simulated follower.
   * `shoulder_lift`: +0.10 → target 2116; count goes **up** with the sim angle.
   * `elbow_flex`: +0.10 → target 2114; count goes **up** with the sim angle.
   * `wrist_flex`: +0.10 → target 2117.
   * `wrist_roll`: +0.10 → target 2117.
   * `gripper`: +0.10 → target 2125 (more open direction; the URDF lower limit
     -0.174533 rad is the closed end and maps to target 1913, the upper limit
     1.74533 rad maps to 3397 — see §6 for the gripper range caveat).
4. If a joint moves **opposite** to the simulated model, flip **only** that
   joint's entry in `signs` (e.g. `1.0` ↔ `-1.0`) in
   `config/follower_calibration.yaml`, restart the bridge, and repeat the
   check.  Do not change `counts_per_radian` for a direction problem.
5. If a joint moves in the right direction but does not reach the same
   fraction of travel as the simulation, the scale is wrong or the physical
   stops/URDF limits differ; redo the endpoint calibration (§5).
6. If the real arm's zero is not at the all-zero pose (reported counts not
   2048 at the calibrated zero), the EEPROM correction was not applied; redo
   the endpoint calibration — flipping signs cannot fix a zero error.
7. Repeat at a second pose (e.g. the fixture's `pose1`/`pose2` targets) to
   confirm signs, zero and scale together.  Keep the first moves small: a
   wrong sign is clamped to the EEPROM limits, but the arm would still move
   toward the wrong side and may collide with the table or itself.

Expected targets for quick reference (all within limits, no clamping):

| Sim angles [rad] | target counts [ID 1..6] |
| --- | --- |
| `[0, 0, 0, 0, 0, 0]` | `[2048, 2048, 2048, 2048, 2048, 2048]` |
| `[0.35, 0.25, -0.45, 0.30, 0.20, 0.50]` | `[2296, 2217, 1753, 2256, 2186, 2434]` |
| `[0.30, 0.40, -0.20, 0.10, 0.00, 0.50]` | `[2261, 2319, 1917, 2117, 2048, 2434]` |

The authoritative machine-readable list is
`test/fixtures/follower_expected_targets.yaml`; see §5 for its schema and use.

### Bridge preflight and runtime contract (`src/follower_bridge.cpp`)

* **What preflight reads** (STS3215 factory 3.x register map): firmware version
  `0x00..0x01`, `responseStatusLevel` `0x08`, settings block `0x09..0x21`
  (`minAngleLimit` `0x09`, `maxAngleLimit` `0x0B`, `configurationFlags` `0x12`,
  `positionScalingDivisor` `0x1E`, `positionCorrection` `0x1F`,
  `operationMode` `0x21`), control block `0x28..0x42` (`torqueEnable` `0x28`,
  `targetPosition` `0x2A`, `lock` `0x37`, `presentPosition` `0x38`,
  `asyncWritePending` `0x40`, `servoStatus` `0x41`), motion settings
  `0x52..0x55`.
* **Hard preflight checks (any failure aborts the connection attempt):**
  firmware **major == 3** (the arm reported 3.10); `responseStatusLevel == 1`;
  `operationMode == 0` (absolute position mode); scaling divisor 0 or 1 (unit
  resolution); `servoStatus == 0` (no protection alarm); `torqueEnable` 0 or 1;
  saved limits valid (`0 <= min < max <= 4095`); `presentPosition` 0..4095;
  `maximumVelocity != 0`.  `lock != 1` and `asyncWritePending != 0` only warn.
* **`positionCorrection` (0x1F) uses the factory position-offset encoding, not
  two's complement.**  The endpoint JSON `newCorr` and the YAML
  `expected_position_corrections` are *logical* signed offsets; the 16-bit
  EEPROM register stores them in the firmware's factory encoding.  The bridge
  reads the raw 0x1F word and decodes it with the same piecewise rule as
  `STS32XX-Firmware/firmware/core/registers/registers.c`
  (`register_decode_position_offset()`) and
  `host/servo-driver/registers/RegisterCodec.js` (`readPositionOffset()`) before
  comparing it with `expected_position_corrections`:

  ```text
  raw < 0x0800            -> raw
  raw == 0x0800           -> 0
  0x0800 < raw < 0x1000   -> 0x0800 - raw
  0x1000 <= raw < 0x1800  -> raw - 0x0800
  0x1800 <= raw < 0x2000  -> 0x1000 - raw
  otherwise               -> 0
  ```

  For a manual readback, the expected raw little-endian 0x1F values are:
  ID1 -1563 → `0x0E1B` (3611); ID2 -1285 → `0x0D05` (3333); ID3 943 →
  `0x03AF` (943); ID4 -1965 → `0x0FAD` (4013); ID5 -434 → `0x09B2` (2482);
  ID6 -2027 → `0x0FEB` (4075).  Do **not** interpret the raw bytes as
  two's-complement `int16` (that would give wrong values, e.g. ID2 `0x0D05`
  as 3333 instead of -1285); use the decode rule above.
* **Calibration check (`verify_calibration`, launch arg
  `follower_verify_calibration`, default true):** each servo's EEPROM
  `positionCorrection` is read, decoded from the factory position-offset
  encoding, and compared with `expected_position_corrections`.  A mismatch
  **fails preflight** (the bridge retries the connection and does not drive the
  servos; the error names the expected and decoded EEPROM values, e.g.
  `[ID 2 expected -1285, EEPROM ...]`).  `verify_calibration:=false` downgrades
  it to a warning and continues — only for diagnostics when you are certain.
* **Clamping:** the live EEPROM limits read at preflight are stored and used
  as the clamp bounds for every target.  They are logged as `limits=[min,max]`
  in the preflight lines.  Preflight does not require them to equal the
  2026-12-15 values, but this note and the fixture assume them; if they differ,
  the endpoint apply is incomplete/changed and the fixture clamp rows are
  stale.
* **Runtime:** target = calibration formula + clamp; the bridge writes only RAM
  motion registers via `SYNC_WRITE` at `0x29..0x2F` (acceleration,
  `targetPosition`, `goalPWM=0`, `goalVelocity`) and never writes EEPROM.
  If `/joint_states` is older than `command_timeout_s` (0.5 s), the last
  target is held.  On exit the last target is held and torque stays enabled;
  power off to release the arm.
* **Current bridge / launch timing defaults:** loop `rate_hz` **50 Hz** (wall
  time), `max_speed_counts_per_s` **2000 counts/s** (node default; the launch
  arg `follower_max_speed` defaults to 1800 counts/s and overrides it),
  `acceleration_counts_per_s2` **2000 counts/s²** (launch arg
  `follower_acceleration` 2000), telemetry `telemetry_rate_hz` **10 Hz**
  (launch arg `follower_telemetry_rate_hz` 10), `response_timeout_ms` **80 ms**,
  `discovery_timeout_ms` **250 ms**, `flush_delay_ms` 3 ms,
  `reconnect_interval_s` 1.0 s, `command_timeout_s` 0.5 s.  The bridge uses
  wall time and publishes no TF; its telemetry/readback timestamp is the node's
  wall clock (`/joint_states` from the simulation is in sim time, but only its
  joint positions are used, not its stamp).
* **Telemetry (readback, never fed back into `/joint_states`):**
  `/real_follower/target_counts` (`std_msgs/Int32MultiArray`, exact clamped
  targets written), `/real_follower/servo_counts` (`presentPosition` counts)
  and `/real_follower/joint_states` (readback angles via the inverse mapping).
  Verification can compare `/real_follower/target_counts` (or the
  `targetPosition` words seen by a PTY emulator) directly against the fixture.

---

## 5. Target counts, clamping and the expected-targets fixture

`FollowerCalibration::angles_to_counts()` computes, for each joint:

1. `raw = 2048.0 + sign * angle * counts_per_radian`
2. `rounded = llround(raw)` (nearest integer, halves away from zero)
3. clamp `rounded` into `[minAngleLimit, maxAngleLimit]` **read from the servo
   EEPROM at preflight**, and set `clipped = true` if any joint was clamped.

The simulation's URDF joint limits and the UI's follower limit table are the
same (`so101_new_calib.urdf` / `so101_new_calib_camera.urdf`):
`[-1.91986, 1.91986]`, `[-1.74533, 1.74533]`, `[-1.69, 1.69]`,
`[-1.65806, 1.65806]`, `[-2.74385, 2.84121]`, `[-0.174533, 1.74533]`.
Because the EEPROM limits are 10 counts inside the measured stops, commands
at or beyond the URDF limits are clamped:

| Fixture pose | Sim configuration (joints, rad) | Raw targets before clamp | `target_counts` [ID 1..6] | `clipped` |
| --- | --- | --- | --- | :---: |
| `all_zeros` | all 0 | 2048 each | `[2048, 2048, 2048, 2048, 2048, 2048]` | false |
| `mock_pose` | `[0.35, 0.25, -0.45, 0.30, 0.20, 0.50]` | 2295.934745, 2217.380576, 1752.970414, 2256.074497, 2185.903621, 2434.485911 | `[2296, 2217, 1753, 2256, 2186, 2434]` | false |
| `pose_2` | `[0.30, 0.40, -0.20, 0.10, 0.00, 0.50]` | 2260.515496, 2319.008921, 1916.875740, 2117.358166, 2048.000000, 2434.485911 | `[2261, 2319, 1917, 2117, 2048, 2434]` | false |
| `near_travel_extremes` | `[1.837983618, -1.670793708, 1.644241877, -1.597504765, -2.607618250, 1.490351871]` | 3350, 916, 3126, 940, 250, 3200 (count-exact) | `[3350, 916, 3126, 940, 250, 3200]` | false |
| `urdf_lower_limits` | exact URDF lower limits | 688, 865.5, 940, 898, 156.066, 1913.091 | `[698, 875, 950, 908, 166, 1923]` | true (all) |
| `urdf_upper_limits` | exact URDF upper limits | 3408, 3230.5, 3156, 3198, 4007.066, 3397.091 | `[3398, 3220, 3146, 3188, 3997, 3387]` | true (all) |
| `past_upper_limits` | `[3, 3, 3, 3, 3, 3]` | 4173.155, 4080.567, 4014.864, 4128.745, 4116.554, 4366.915 | same as `urdf_upper_limits` | true (all) |
| `past_lower_limits` | `[-3, -3, -3, -3, -3, -3]` | -77.155, 15.433, 81.136, -32.745, -20.554, -270.915 | same as `urdf_lower_limits` | true (all) |

(All signs are `+1`: the *upper* URDF angle maps to the *higher* count end
(e.g. M2 upper → 3220) and the *lower* angle to 875/698/etc.; the table is in
servo-ID order.  The `urdf_*` and `past_*` rows intentionally give the same
clamped targets: they show saturation at the EEPROM soft limits.  The near-extremes
joints are the exact calibration inverse of the integer counts, so that row is
count-exact and not subject to target rounding.)

**Quantisation.** Rounding the target to an integer count is lossless for the
servo but the resulting angle differs from the commanded sim angle by up to
`0.5 / counts_per_radian`: 0.00071, 0.00074, 0.00076, 0.00072, 0.00073,
0.00065 rad for M1..M6.  For the two example poses the worst round-trip angle
errors are 0.00063 rad (M6 in `pose1`) and 0.00068 rad (M1 in `pose2`).
Combined with the endpoint rounding at the stops (≤ 0.00074 rad), the physical
arm can differ from the sim model by up to ~0.0015 rad (0.086°) worst case
(not including mechanical backlash, servo deadband/tracking error and the
speed/acceleration limiting of the bridge).

### Fixture schema and how to use it

`test/fixtures/follower_expected_targets.yaml` is the machine-readable oracle
for the inverse mapping (sim URDF angle → target reported counts, clamped to
the EEPROM limits).  It is test fixture data only; no production code is
generated from it.  The full schema and usage notes live in
`test/fixtures/README.md`; the essentials:

* Top-level keys: `format` (`follower-expected-targets`), `version` (1),
  `generated` (`2026-12-15`), `description`, `provenance`, `conventions`,
  `calibration` (snapshot of the arrays and EEPROM limits the oracle assumes),
  and `poses`.
* Each `poses` entry:
  * `name` — pose identifier;
  * `joints` — float[6], simulation URDF joint angles [rad] in joint order 1..6
    (the test input);
  * `raw_targets` — float[6], continuous target before rounding/clamping (debug
    aid; equals the formula output to ~1e-7 because `joints` is 9-decimal);
  * `rounded_targets` — int[6], `llround(raw_targets)` before clamping;
  * `target_counts` — int[6], final clamped integer targets (the **authoritative
    expected output**);
  * `clipped` — bool, true if any joint was clamped (same meaning as the
    bridge's `clipped` flag);
  * `clipped_joints` — bool[6], per-joint clamp flags.
* Poses: `all_zeros`, `mock_pose`, `pose_2`, `near_travel_extremes`,
  `urdf_lower_limits`, `urdf_upper_limits`, `past_upper_limits`,
  `past_lower_limits` (values in the table above).
* The fixture assumes the 2026-12-15 calibration (`positionCorrection` values
  and the EEPROM limits in the tables above).  If the live EEPROM limits or
  corrections differ, the fixture is stale (the `urdf_*`/`past_*` rows in
  particular).

How tests/verifiers should use it:

* **Target count check (exact):** the bridge publishes the exact clamped
  targets written to the servos on `/real_follower/target_counts`
  (`std_msgs/Int32MultiArray`, joint order 1..6); a PTY STS3215 emulator can
  also decode the `targetPosition` words in the `0x29..0x2F` SYNC_WRITE block.
  Compare those **exactly** with `target_counts` for the matching simulated
  pose.  Drive the simulated follower to each pose (e.g. via `/joint_commands`)
  and allow the bridge to settle before sampling.
* **Clamp validation:** for `urdf_lower_limits`, `urdf_upper_limits`,
  `past_lower_limits`, `past_upper_limits`, expect the clamped target vectors
  shown above and the rate-limited bridge warning
  `one or more targets were clamped to the follower EEPROM limits`.
* **Angle check (loose):** `/real_follower/joint_states` is the present counts
  mapped back through the inverse calibration, so do not compare it tighter
  than the quantisation (one count ≤ 0.000763 rad) plus real servo
  tracking/backlash.  Compare target counts exactly; compare angles only with a
  tolerance of at least ~1e-3 rad.
* **Independent recomputation:** a test can recompute `target_counts` from
  `joints` and the fixture's `calibration` block with the oracle formula
  (`llround` halves away from zero, then clamp).  For example, `pose_2` M2 raw
  = 2319.009 → 2319, and `urdf_upper_limits` M2 raw = 3230.5 → 3231 → clamped
  to 3220.

---

## 6. Updating after a future endpoint calibration

1. **Run the endpoint calibration** in the local UI on the follower (torque
   off, sweep every joint to both mechanical stops; apply with `APPLY`).  This
   writes `positionCorrection`, `minAngleLimit`, `maxAngleLimit` and produces
   `endpoint-follower-<timestamp>.json` + `limits-follower.json`.  Check the
   UI log for `follower 端点标定写入完成` and the per-joint
   `偏移 old → new，限位 [min,max]，比例=..., 方向=...` lines.
2. **Recompute the YAML arrays** from the new endpoint JSON (rows stored
   6,5,4,3,2,1; write arrays in joint order 1..6):
   * `signs[i]`: **do not copy `row.sign` from the endpoint JSON** (it was
     wrong for M2/M3). Start with the physical directions verified on hardware
     (§4); for a new arm, test each joint with small commands and use the
     measured sign.
   * `counts_per_radian[i] = (row.measuredMax - row.measuredMin) / (upper_i - lower_i)`
     with `upper/lower` from `URDF_LIMITS.follower` (table in §1/§5);
     use the unrounded value (the JSON `row.scale` is rounded to 2 dp).
   * `reference_counts = [2048.0]*6`, `reference_angles = [0.0]*6`.
   * `expected_position_corrections[i] = row.newCorr` (IDs 1..6).
   * `expected` EEPROM limits = `row.eepromMin`, `row.eepromMax` (the bridge
     reads the actual registers; `limits-follower.json` mirrors them).
3. **Update `config/follower_calibration.yaml`**, restart the bridge, confirm
   the preflight reports the new corrections/limits, and repeat the hardware
   direction check (§4).
4. **Update the fixture** (`test/fixtures/follower_expected_targets.yaml`)
   if its expected targets depend on the changed calibration/limits: recompute
   the target counts with the new arrays and clamp to the new EEPROM limits.
   The current fixture is valid for the 2026-12-15 calibration only.
5. Cross-check with an independent script (as done for this calibration):
   re-derive `newCorr`, `repMin/Max`, `eepromMin/Max` from the endpoint rows
   and assert they match the JSON/limits files; verify that the fixture's
   targets equal `clamp(llround(2048 + sign*angle*scale))`.

---

## 7. Verification status, residual risks, unverified items

### Verified from files/software (no hardware in this session)

* All six follower endpoint rows re-derived independently from
  `endpointComputeRow()`: endpoint sign, weakDirection, span, rounded scale,
  `newCorr`, `repMin/Max`, `eepromMin/Max`, old-pose residual all match the
  endpoint JSON; `limits-follower.json` matches the endpoint EEPROM limits.
  The live `signs` are **not** the endpoint signs: M2/M3 were physically
  corrected to `+1` (all six `+1`), and the fixture/oracle use the physical
  signs.  The harness still cross-checks the endpoint JSON row signs as
  historical data.
* Full-precision slopes match `[708.384986405, 677.522302373, 655.621301775,
  693.581655670, 689.518107236, 772.971821427]` to < 1e-9.
* `expected_position_corrections` matches `newCorr` for IDs 1..6.  (The M2
  value is -1285 because of JS `Math.round(-1285.5)`; see §2.)
* The inverse targets for the example poses and the clamp behaviour at the
  URDF/EEPROM limits were recomputed independently and match the values in
  this note and the fixture.
* The staged `config/follower_calibration.yaml` was parsed and checked
  key-by-key against the independent derivation: `joint_names`, `signs`,
  `counts_per_radian` (to < 1e-9), `reference_counts`, `reference_angles` and
  `expected_position_corrections` all match; the live `signs` equal the
  physical direction check `[1,1,1,1,1,1]` rather than the endpoint rows (M2/M3
  corrected); all double arrays contain YAML
  floats and the corrections are integers, matching the node's declared
  parameter types.  It was also loaded through the real ROS 2 Humble parameter
  parser (`rclpy` node named `follower_bridge` started with
  `--params-file`): all six parameters came through as the declared types
  (`STRING_ARRAY`, four `DOUBLE_ARRAY`s, `INTEGER_ARRAY`) with the expected
  values — no flow-style/type problem.  (`follower_bridge.cpp` defaults mirror
  the same values.)
* `test/fixtures/follower_expected_targets.yaml` was generated from the
  independent oracle and re-parsed; every pose re-evaluates to its
  `target_counts`/`clipped` values (8 poses), and the clamp rows were checked
  against the 2026-12-15 EEPROM limits.
* The preflight/compare/clamp/telemetry behaviour described in §4 was read
  from the current `src/follower_bridge.cpp` (including the factory
  position-offset decode of 0x1F and the `verify_calibration` gating).
* Endpoint apply logs show the write completed at 05:50:39 UTC; the UI apply
  path writes corrections/limits with read-back verification and only writes
  the JSON on success.  Corroborating evidence from the UI log at 05:56:59:
  the follower baseline `[1059, 886, 2345, 2017, 3979, 1942]` is reported in
  the **new** count frame — under the pre-apply corrections M2 would have
  reported 1880 (not 886), M3 1251 (not 2345, which is outside the old range
  max 2062) and M6 2067 (not 1942, below the old range min 2038); and the
  teleop log lists the new soft limits `[[698,3398],...]` and clamped
  targets on M2,3,4.  All six baseline counts lie inside the new `repMin..Max`
  ranges.  This is strong indirect evidence that the apply reached the
  follower EEPROM and survived reconnects, but it is not a substitute for
  reading the registers on the real bus.

### Residual risks / unverified (require the physical follower)

1. **Directions:** M2/M3 were physically observed reversed with `-1` on
   2026-12-15 22:18 and are now `+1`; all six `signs` are `+1`.  M1/M4/M5
   remain the UI default +1 and have not been individually re-verified (M4's
   old-pose data is unusable); confirm them with the single-joint check in §4.
   In addition, the endpoint-derived zero (stop midpoint) and scale
   (`span/URDF range`) have not been physically validated: the `counts_per_radian`
   values differ from the nominal `4096/(2π)=651.899` by 0.6%–18.6%.  If the
   zero or amplitude is still wrong after the direction fix, recalibrate using
   the standard SO-101 reference pose and nominal 4096 counts/rev.
2. **EEPROM state must match** `expected_position_corrections` and the EEPROM
   limits.  The endpoint apply reported success and the 05:56:59 log baseline
   corroborates it, but no direct register readback was possible in this
   environment (no `/dev`).  The bridge preflight reads 0x1F, decodes it with
   the factory **position-offset encoding** (not two's complement — see §4) and
   compares the decoded value with `expected_position_corrections`; it fails
   the connection if they differ when `verify_calibration:=true` (default).
   Run it on the real arm.  For a manual readback the raw 0x1F values are
   `0x0E1B, 0x0D05, 0x03AF, 0x0FAD, 0x09B2, 0x0FEB` for IDs 1..6; decode them
   with the rule in §4.  The bridge clamps to the live EEPROM limits without
   requiring them to equal the 2026-12-15 table, so check the `limits=[min,max]`
   preflight lines match the table in this note; if the limits or corrections
   differ, the fixture's clamp rows are stale and the calibration should be
   redone.  If the servos were replaced or re-flashed/re-calibrated since
   2026-12-15, this YAML is invalid.
3. **Firmware must be the factory 3.10 build** (as discovered on 2026-12-15).
   The register layout/semantics of `positionCorrection`, angle limits, the
   sign-15 position encoding and RAM target writes are assumed for STS3215
   factory 3.10; another firmware may change register maps or centring
   behaviour.  The bridge hard-requires firmware **major 3** (factory 3.x
   legacy position commands); it does not pin the minor version, so a
   different 3.x build would pass preflight but is not verified by this
   calibration.
4. **Gripper range/scale (M6).**  The follower URDF models the gripper as
   -0.174533..1.74533 rad (110°), while the measured mechanical sweep was
   1484 counts ≈ 130.4° of servo rotation; the endpoint method maps that full
   travel onto the 110° URDF range (`counts_per_radian = 772.97` vs nominal
   4096/(2π) = 651.9, +18.6%).  Closed/open stops line up with the model, but
   intermediate jaw angles are a linear rescaling and the physical jaw travel
   may not match the simulated jaw visually in mid-range if the real gripper
   linkage/limits differ from the URDF.  The follower URDF's gripper limits
   are derived from CAD/LeRobot conventions, not measured on this arm; if they
   are corrected, M6's scale must be recomputed.
5. **Scales vs nominal 4096/(2π) = 651.9 counts/rad**: 708.38 (+8.7%),
   677.52 (+3.9%), 655.62 (+0.6%), 693.58 (+6.4%), 689.52 (+5.8%),
   772.97 (+18.6%).  These reflect measured stop-to-stop travels that differ
   from the URDF nominal ranges; the mapping matches the stops and zero, but
   means the real arm's angular excursion at mid-range differs from the URDF
   nominal by the same ratio (worst for M6, then M1).  This is inherent to the
   endpoint method; re-check visually at mid-range poses.
6. **Endpoint/target rounding and clamping.**  Stops map to URDF limits within
   0.00074 rad; target count rounding adds up to 0.5 count (≤0.00076 rad).
   At commands within ~10 counts of the travel ends the bridge clamps to the
   EEPROM soft limits, so the real arm may sit up to ~0.9° short of the sim
   model at the extreme.  The bridge also rate-limits speed/acceleration;
   transient lag and servo tracking error are not modelled here.
7. **Mechanical/electrical assumptions**: servo IDs 1..6 map to the six URDF
   joints in the order above and the serial bus returns/receives positions in
   the same calibrated frame; no hardware timing, backlash, power or thermal
   effects are verified by this calibration.
