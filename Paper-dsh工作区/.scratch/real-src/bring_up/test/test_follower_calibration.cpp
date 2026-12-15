// Copyright 2026 SO-ARM101 real-follower bring-up.
//
// Unit tests for sim URDF angle <-> real follower reported-count mapping.
// Endpoint counts and EEPROM limits come from the follower endpoint
// calibration applied on 2026-12-15
// (so-arm101-control/calibrations/endpoint-follower-2026-12-15T05-50-39.318Z.json).

#include "real_bring_up/follower_calibration.hpp"

#include <gtest/gtest.h>

#include <cmath>
#include <limits>
#include <string>
#include <vector>

namespace
{
using real_bring_up::FollowerCalibration;

const std::vector<std::string> kJointNames = {
  "shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"};
// Physical direction check 2026-12-15: M2/M3 move same direction as RViz;
// the endpoint-derived negative signs were wrong.  All six signs are +1.
const std::vector<double> kSigns = {1.0, 1.0, 1.0, 1.0, 1.0, 1.0};
const std::vector<double> kCountsPerRadian = {
  708.384986405, 677.522302373, 655.621301775, 693.581655670, 689.518107236, 772.971821427};
const std::vector<double> kReferenceCounts = {2048.0, 2048.0, 2048.0, 2048.0, 2048.0, 2048.0};
const std::vector<double> kReferenceAngles = {0.0, 0.0, 0.0, 0.0, 0.0, 0.0};

// EEPROM minAngleLimit / maxAngleLimit written by the endpoint calibration
// (measured endpoint +/- 10 counts margin).
const std::vector<int> kEepromMin = {698, 875, 950, 908, 166, 1923};
const std::vector<int> kEepromMax = {3398, 3220, 3146, 3188, 3997, 3387};
// Reported-count endpoints before the 10-count margin.
const std::vector<int> kRepMin = {688, 865, 940, 898, 156, 1913};
const std::vector<int> kRepMax = {3408, 3230, 3156, 3198, 4007, 3397};
const std::vector<double> kLower = {
  -1.91986, -1.74533, -1.69, -1.65806, -2.74385, -0.174533};
const std::vector<double> kUpper = {
  1.91986, 1.74533, 1.69, 1.65806, 2.84121, 1.74533};

FollowerCalibration MakeCalibration()
{
  FollowerCalibration calibration;
  std::string error;
  EXPECT_TRUE(
    calibration.configure(
      kJointNames, kSigns, kCountsPerRadian, kReferenceCounts, kReferenceAngles, error))
    << error;
  EXPECT_TRUE(calibration.configured());
  return calibration;
}

TEST(FollowerCalibration, ZeroPoseMapsToCount2048)
{
  auto calibration = MakeCalibration();
  std::vector<int> counts;
  bool clipped = true;
  std::string error;
  ASSERT_TRUE(
    calibration.angles_to_counts(
      {0.0, 0.0, 0.0, 0.0, 0.0, 0.0}, kEepromMin, kEepromMax, counts, clipped, error))
    << error;
  EXPECT_FALSE(clipped);
  EXPECT_EQ(counts, (std::vector<int>{2048, 2048, 2048, 2048, 2048, 2048}));
}

TEST(FollowerCalibration, KnownSimPosesMapToKnownTargets)
{
  auto calibration = MakeCalibration();
  std::vector<int> counts;
  bool clipped = false;
  std::string error;
  ASSERT_TRUE(
    calibration.angles_to_counts(
      {0.35, 0.25, -0.45, 0.30, 0.20, 0.50}, kEepromMin, kEepromMax, counts, clipped, error))
    << error;
  EXPECT_FALSE(clipped);
  EXPECT_EQ(counts, (std::vector<int>{2296, 2217, 1753, 2256, 2186, 2434}));

  ASSERT_TRUE(
    calibration.angles_to_counts(
      {0.3, 0.4, -0.2, 0.1, 0.0, 0.5}, kEepromMin, kEepromMax, counts, clipped, error))
    << error;
  EXPECT_FALSE(clipped);
  EXPECT_EQ(counts, (std::vector<int>{2261, 2319, 1917, 2117, 2048, 2434}));
}

TEST(FollowerCalibration, ReportedEndpointsMatchUrdfLimits)
{
  auto calibration = MakeCalibration();
  std::vector<double> atMin, atMax;
  std::string error;
  ASSERT_TRUE(calibration.counts_to_angles(kRepMin, atMin, error)) << error;
  ASSERT_TRUE(calibration.counts_to_angles(kRepMax, atMax, error)) << error;
  for (std::size_t i = 0; i < 6; ++i) {
    const double expected_at_min = kSigns[i] > 0.0 ? kLower[i] : kUpper[i];
    const double expected_at_max = kSigns[i] > 0.0 ? kUpper[i] : kLower[i];
    EXPECT_NEAR(atMin[i], expected_at_min, 1e-3) << "joint " << kJointNames[i];
    EXPECT_NEAR(atMax[i], expected_at_max, 1e-3) << "joint " << kJointNames[i];
  }
}

TEST(FollowerCalibration, UrdfLimitsAreClampedToEepromLimits)
{
  auto calibration = MakeCalibration();
  std::vector<int> counts;
  bool clipped = false;
  std::string error;
  // Exact URDF extremes map to measured endpoints, which are 10 counts outside
  // the EEPROM limits (safety margin), so they must be clamped.
  ASSERT_TRUE(
    calibration.angles_to_counts(kLower, kEepromMin, kEepromMax, counts, clipped, error))
    << error;
  EXPECT_TRUE(clipped);
  for (std::size_t i = 0; i < 6; ++i) {
    const int expected = kSigns[i] > 0.0 ? kEepromMin[i] : kEepromMax[i];
    EXPECT_EQ(counts[i], expected) << "joint " << kJointNames[i];
  }

  // 95% of travel stays inside the EEPROM limits and is not clamped.
  std::vector<double> inside(6);
  for (std::size_t i = 0; i < 6; ++i) {
    inside[i] = 0.95 * (kSigns[i] > 0.0 ? kUpper[i] : kLower[i]);
  }
  ASSERT_TRUE(
    calibration.angles_to_counts(inside, kEepromMin, kEepromMax, counts, clipped, error))
    << error;
  EXPECT_FALSE(clipped);
  for (std::size_t i = 0; i < 6; ++i) {
    EXPECT_GE(counts[i], kEepromMin[i]);
    EXPECT_LE(counts[i], kEepromMax[i]);
  }
}

TEST(FollowerCalibration, ExplicitClampSetsFlagAndDoesNotMutateOnError)
{
  auto calibration = MakeCalibration();
  std::vector<int> counts = {1, 2, 3, 4, 5, 6};
  bool clipped = false;
  std::string error;
  ASSERT_TRUE(
    calibration.angles_to_counts(
      {0.0, 0.0, 0.0, 0.0, 0.0, 0.0},
      {700, 900, 1000, 1000, 500, 2100},
      {1000, 1100, 1200, 1200, 700, 2300},
      counts, clipped, error))
    << error;
  EXPECT_TRUE(clipped);
  EXPECT_EQ(counts, (std::vector<int>{1000, 1100, 1200, 1200, 700, 2100}));

  counts = {7, 7, 7, 7, 7, 7};
  clipped = true;
  EXPECT_FALSE(
    calibration.angles_to_counts(
      {0.0, 0.0, 0.0, 0.0, 0.0, std::nan("")}, kEepromMin, kEepromMax, counts, clipped, error));
  EXPECT_FALSE(error.empty());
  EXPECT_EQ(counts, (std::vector<int>{7, 7, 7, 7, 7, 7}));
}

TEST(FollowerCalibration, ReadbackRoundTripsWithinHalfCount)
{
  auto calibration = MakeCalibration();
  const std::vector<double> angles = {0.35, 0.25, -0.45, 0.30, 0.20, 0.50};
  std::vector<int> counts;
  bool clipped = false;
  std::string error;
  ASSERT_TRUE(
    calibration.angles_to_counts(angles, kEepromMin, kEepromMax, counts, clipped, error))
    << error;
  std::vector<double> readback;
  ASSERT_TRUE(calibration.counts_to_angles(counts, readback, error)) << error;
  for (std::size_t i = 0; i < 6; ++i) {
    EXPECT_NEAR(readback[i], angles[i], 0.5 / kCountsPerRadian[i] + 1e-12);
  }
}

TEST(FollowerCalibration, RejectsInvalidInputs)
{
  auto calibration = MakeCalibration();
  std::vector<int> counts;
  bool clipped = false;
  std::string error;
  EXPECT_FALSE(
    calibration.angles_to_counts(
      {0.0, 0.0, 0.0, 0.0, 0.0}, kEepromMin, kEepromMax, counts, clipped, error));
  EXPECT_FALSE(
    calibration.angles_to_counts(
      {0.0, 0.0, 0.0, 0.0, 0.0, 0.0}, {700, 700, 700, 700, 700},
      kEepromMax, counts, clipped, error));
  // min > max for one joint
  EXPECT_FALSE(
    calibration.angles_to_counts(
      {0.0, 0.0, 0.0, 0.0, 0.0, 0.0},
      {2000, 900, 1000, 1000, 500, 2100},
      {1000, 1100, 1200, 1200, 700, 2300}, counts, clipped, error));
  // max > 4095
  EXPECT_FALSE(
    calibration.angles_to_counts(
      {0.0, 0.0, 0.0, 0.0, 0.0, 0.0},
      kEepromMin, {4096, 3220, 3146, 3188, 3997, 3387}, counts, clipped, error));

  std::vector<double> angles;
  EXPECT_FALSE(
    calibration.counts_to_angles({2048, 2048, 2048, 2048, 2048, 5000}, angles, error));
  EXPECT_FALSE(
    calibration.counts_to_angles({2048, 2048, 2048, 2048, 2048, -1}, angles, error));
  EXPECT_FALSE(
    calibration.counts_to_angles({2048, 2048, 2048, 2048, 2048}, angles, error));
}

TEST(FollowerCalibration, ConfigureRejectsInvalidArrays)
{
  FollowerCalibration calibration;
  std::string error;
  auto bad_signs = kSigns;
  bad_signs[1] = 2.0;
  EXPECT_FALSE(
    calibration.configure(
      kJointNames, bad_signs, kCountsPerRadian, kReferenceCounts, kReferenceAngles, error));
  auto bad_scale = kCountsPerRadian;
  bad_scale[5] = 0.0;
  EXPECT_FALSE(
    calibration.configure(
      kJointNames, kSigns, bad_scale, kReferenceCounts, kReferenceAngles, error));
  auto bad_names = kJointNames;
  bad_names[0].clear();
  EXPECT_FALSE(
    calibration.configure(
      bad_names, kSigns, kCountsPerRadian, kReferenceCounts, kReferenceAngles, error));
  EXPECT_FALSE(calibration.configured());

  FollowerCalibration unconfigured;
  std::vector<double> angles;
  EXPECT_FALSE(unconfigured.counts_to_angles({2048, 2048, 2048, 2048, 2048, 2048}, angles, error));
}
}  // namespace
