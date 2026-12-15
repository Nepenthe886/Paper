# Follower expected-targets fixture

`follower_expected_targets.yaml` is an **independent oracle** for the
simulation-angle → real-follower target-count mapping implemented by
`follower_bridge` (`FollowerCalibration::angles_to_counts`).  It is test
fixture data only; no production code is generated from it.

It was derived independently from the 2026-12-15 follower endpoint calibration
(`endpoint-follower-2026-12-15T05-50-39.318Z.json`, `limits-follower.json`,
`so101_new_calib.urdf` limits) and cross-checked against
`config/follower_calibration.yaml`; it was **not** obtained by querying the
bridge, ROS topics or the hardware.  **Sign correction:** on 2026-12-15 22:18
the physical arm showed M2/M3 moving opposite to RViz with the endpoint-derived
`-1` signs; the live/fixture signs are all `+1`.  See `docs/CALIBRATION.md` for
the derivation, recovery notes and residual risks.

## Oracle definition

For each joint `i` in joint order
`[shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper]`
(servo IDs 1..6):

```text
raw_target_i     = 2048.0 + signs[i] * joints[i] * counts_per_radian[i]
rounded_target_i = llround(raw_target_i)          # C++ std::llround: halves away from zero
target_count_i   = clamp(rounded_target_i, eeprom_min_counts[i], eeprom_max_counts[i])
clipped_joint_i  = (target_count_i != rounded_target_i)
```

The bridge clamps to the **live EEPROM** `minAngleLimit`/`maxAngleLimit` values
read at preflight.  The fixture's `eeprom_min_counts`/`eeprom_max_counts` are
the values written by the 2026-12-15 apply (also in `limits-follower.json` and
the `limits=[min,max]` preflight log lines).  If the live limits/corrections
differ, the fixture is stale.

## File layout

Top-level keys:

| Key | Meaning |
| --- | --- |
| `format` / `version` | `follower-expected-targets` / `1` |
| `generated` | calibration date (`2026-12-15`) |
| `description` | short purpose |
| `provenance` | source files, scratch generator name, method, cross-checks |
| `conventions` | joint order, units, field definitions, limit basis |
| `calibration` | snapshot of the mapping assumed by this fixture (`signs`, `counts_per_radian`, `reference_counts`, `reference_angles`, `expected_position_corrections`, EEPROM limits) |
| `poses` | list of test configurations (see below) |

Each entry in `poses`:

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | pose identifier (unique) |
| `description` | string | what the pose covers |
| `joints` | float[6] | simulation URDF joint angles [rad], joint order 1..6 — **the test input** |
| `raw_targets` | float[6] | continuous target before rounding/clamping (debug aid) |
| `rounded_targets` | int[6] | `llround(raw_targets)` before clamp |
| `target_counts` | int[6] | final clamped integer targets — **the authoritative expected output** |
| `clipped` | bool | true if any joint was clamped (the bridge's overall `clipped` flag) |
| `clipped_joints` | bool[6] | per-joint clamp flags |

## Poses included

| Name | Purpose | `joints` [rad] | `target_counts` [ID 1..6] | `clipped` |
| --- | --- | --- | --- | :---: |
| `all_zeros` | bridge start pose | `[0,0,0,0,0,0]` | `[2048, 2048, 2048, 2048, 2048, 2048]` | false |
| `mock_pose` | demo/teleop pose, both directions | `[0.35, 0.25, -0.45, 0.30, 0.20, 0.50]` | `[2296, 2217, 1753, 2256, 2186, 2434]` | false |
| `pose_2` | second interior pose (`wrist_roll` = 0) | `[0.30, 0.40, -0.20, 0.10, 0.00, 0.50]` | `[2261, 2319, 1917, 2117, 2048, 2434]` | false |
| `near_travel_extremes` | near both ends, inside soft limits, count-exact | `[1.837983618, -1.670793708, 1.644241877, -1.597504765, -2.607618250, 1.490351871]` | `[3350, 916, 3126, 940, 250, 3200]` | false |
| `urdf_lower_limits` | exact sim URDF lower limits | `[-1.91986, -1.74533, -1.69, -1.65806, -2.74385, -0.174533]` | `[698, 875, 950, 908, 166, 1923]` | true |
| `urdf_upper_limits` | exact sim URDF upper limits | `[1.91986, 1.74533, 1.69, 1.65806, 2.84121, 1.74533]` | `[3398, 3220, 3146, 3188, 3997, 3387]` | true |
| `past_upper_limits` | far beyond upper limits (+3 rad) | `[3, 3, 3, 3, 3, 3]` | `[3398, 3220, 3146, 3188, 3997, 3387]` | true |
| `past_lower_limits` | far beyond lower limits (−3 rad) | `[-3, -3, -3, -3, -3, -3]` | `[698, 875, 950, 908, 166, 1923]` | true |

`urdf_lower_limits` / `urdf_upper_limits` and `past_lower_limits` /
`past_upper_limits` deliberately produce the same clamped targets: they show
that any command at or beyond the URDF travel ends saturates at the EEPROM
soft limits and sets the clip flags.  **All six signs are `+1`** (M2/M3 were
physically corrected on 2026-12-15 22:18); the *upper* URDF angle maps to the
*high-count* end (M2 upper → 3220; M2 lower → 875).

The near-extremes joints are the exact calibration inverse of the integer
counts `[3350, 916, 3126, 940, 250, 3200]`, so they are count-exact (no
rounding ambiguity); the printed 9-decimal angles give `raw_targets` within
~3e-7 count of integers.

## How the verifier / tests should use it

1. **Mock/angle-driven tests** (e.g. running the launch stack with a simulated
   follower at a pose): capture the bridge's clamped targets from
   `/real_follower/target_counts` (`std_msgs/Int32MultiArray`, joint order 1..6)
   and compare them **exactly** with `target_counts` of the matching pose.
   Alternatively, a PTY STS3215 emulator can decode the `targetPosition` words
   from the `0x29..0x2F` SYNC_WRITE block and compare those.
2. **Clamp validation:** for the `urdf_*`/`past_*` poses, confirm the targets
   equal the EEPROM limit vectors above and that the bridge logs the
   "targets were clamped to the follower EEPROM limits" warning (rate-limited).
3. **Do not compare readback angles tighter than quantisation.**
   `/real_follower/joint_states` is the present counts mapped back through the
   inverse calibration.  One count is `1/counts_per_radian` rad (≤0.000763 rad
   here); target rounding contributes up to 0.5 count, and real hardware adds
   tracking/backlash.  Compare target counts exactly; compare angles only with
   a tolerance of at least ~1e-3 rad.
4. **Independent recalculation:** a test can recompute
   `target_counts` from `joints` + the `calibration` block of the fixture (or
   from `config/follower_calibration.yaml` + EEPROM limits) using the oracle
   formula above; in particular `llround` must round halves away from zero
   (e.g. `pose_2` M2 raw = 2319.009 → 2319; `urdf_upper_limits` M2 raw =
   3230.5 → 3231 → clamped to 3220).
5. **Preconditions:** the fixture assumes the 2026-12-15 calibration:
   `positionCorrection` `[-1563, -1285, 943, -1965, -434, -2027]` and EEPROM
   limits `[698,3398]`, `[875,3220]`, `[950,3146]`, `[908,3188]`, `[166,3997]`,
   `[1923,3387]`.  The bridge preflight verifies the corrections; check the
   logged limits.  If the arm is recalibrated, regenerate/update this fixture
   (see `docs/CALIBRATION.md` §6).

## Regenerating / updating

The fixture was produced by the test-only scratch script
`.scratch/model-calib/gen_expected_targets.py`, which re-derives the mapping
from the endpoint JSON, checks `config/follower_calibration.yaml` against it,
and verifies the oracle round-trip after writing.  It is intentionally not
installed into the package.  After a new endpoint calibration, update
`config/follower_calibration.yaml` and the EEPROM-limit snapshot in the
fixture, adjust the clamp cases if the limits changed, and re-run the script
(or recompute the affected `target_counts` by hand with the formula above).

## Related documentation

* `docs/CALIBRATION.md` — derivation, endpoint tables, sign rationale,
  hardware direction check, EEPROM/preflight contract, residual risks.
* `config/follower_calibration.yaml` — ROS 2 parameter file for
  `follower_bridge` (authoritative calibration arrays).
