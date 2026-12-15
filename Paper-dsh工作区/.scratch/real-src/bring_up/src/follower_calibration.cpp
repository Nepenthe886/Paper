// Copyright 2026 SO-ARM101 real-follower bring-up.
//
// Implementation of the simulation-angle <-> follower-count mapping.  See the
// header and docs/CALIBRATION.md for provenance and verification notes.

#include "real_bring_up/follower_calibration.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <sstream>

namespace real_bring_up
{
namespace
{
constexpr int kMinReportedCount = 0;
constexpr int kMaxReportedCount = 4095;

bool CheckSize(const char * name, std::size_t size, std::string & error)
{
  if (size != FollowerCalibration::kJointCount) {
    std::ostringstream stream;
    stream << name << " must have exactly " << FollowerCalibration::kJointCount
           << " entries (got " << size << ")";
    error = stream.str();
    return false;
  }
  return true;
}
}  // namespace

bool FollowerCalibration::configure(
  const std::vector<std::string> & joint_names,
  const std::vector<double> & signs,
  const std::vector<double> & counts_per_radian,
  const std::vector<double> & reference_counts,
  const std::vector<double> & reference_angles,
  std::string & error)
{
  this->configured_ = false;
  error.clear();

  if (!CheckSize("joint_names", joint_names.size(), error) ||
    !CheckSize("signs", signs.size(), error) ||
    !CheckSize("counts_per_radian", counts_per_radian.size(), error) ||
    !CheckSize("reference_counts", reference_counts.size(), error) ||
    !CheckSize("reference_angles", reference_angles.size(), error))
  {
    return false;
  }

  for (std::size_t i = 0; i < kJointCount; ++i) {
    if (joint_names[i].empty()) {
      error = "joint_names contains an empty name";
      return false;
    }
    if (!std::isfinite(signs[i]) || std::fabs(std::fabs(signs[i]) - 1.0) > 1e-9) {
      std::ostringstream stream;
      stream << "signs[" << i << "] must be +1.0 or -1.0 (got " << signs[i] << ")";
      error = stream.str();
      return false;
    }
    if (!std::isfinite(counts_per_radian[i]) || counts_per_radian[i] <= 0.0) {
      std::ostringstream stream;
      stream << "counts_per_radian[" << i
             << "] must be a finite positive number (got " << counts_per_radian[i] << ")";
      error = stream.str();
      return false;
    }
    if (!std::isfinite(reference_counts[i])) {
      std::ostringstream stream;
      stream << "reference_counts[" << i << "] must be finite";
      error = stream.str();
      return false;
    }
    if (!std::isfinite(reference_angles[i])) {
      std::ostringstream stream;
      stream << "reference_angles[" << i << "] must be finite";
      error = stream.str();
      return false;
    }
  }

  this->joint_names_ = joint_names;
  this->signs_ = signs;
  this->counts_per_radian_ = counts_per_radian;
  this->reference_counts_ = reference_counts;
  this->reference_angles_ = reference_angles;
  this->configured_ = true;
  return true;
}

bool FollowerCalibration::angles_to_counts(
  const std::vector<double> & angles,
  const std::vector<int> & min_counts,
  const std::vector<int> & max_counts,
  std::vector<int> & counts,
  bool & clipped,
  std::string & error) const
{
  clipped = false;
  error.clear();
  if (!this->configured_) {
    error = "calibration is not configured";
    return false;
  }
  if (!CheckSize("angles", angles.size(), error) ||
    !CheckSize("min_counts", min_counts.size(), error) ||
    !CheckSize("max_counts", max_counts.size(), error))
  {
    return false;
  }

  std::vector<int> result(kJointCount, 0);
  for (std::size_t i = 0; i < kJointCount; ++i) {
    if (!std::isfinite(angles[i])) {
      std::ostringstream stream;
      stream << "angle for joint '" << this->joint_names_[i] << "' is not finite";
      error = stream.str();
      return false;
    }
    if (min_counts[i] < kMinReportedCount || max_counts[i] > kMaxReportedCount ||
      min_counts[i] > max_counts[i])
    {
      std::ostringstream stream;
      stream << "invalid target count limits for joint '" << this->joint_names_[i]
             << "': [" << min_counts[i] << ", " << max_counts[i] << "]";
      error = stream.str();
      return false;
    }

    const double raw = this->reference_counts_[i] +
      this->signs_[i] * (angles[i] - this->reference_angles_[i]) * this->counts_per_radian_[i];
    if (!std::isfinite(raw)) {
      error = "calibration produced a non-finite target count";
      return false;
    }
    const long long rounded = static_cast<long long>(std::llround(raw));
    int target = 0;
    if (rounded < static_cast<long long>(min_counts[i])) {
      target = min_counts[i];
      clipped = true;
    } else if (rounded > static_cast<long long>(max_counts[i])) {
      target = max_counts[i];
      clipped = true;
    } else {
      target = static_cast<int>(rounded);
    }
    result[i] = target;
  }

  counts = std::move(result);
  return true;
}

bool FollowerCalibration::counts_to_angles(
  const std::vector<int> & counts,
  std::vector<double> & angles,
  std::string & error) const
{
  error.clear();
  if (!this->configured_) {
    error = "calibration is not configured";
    return false;
  }
  if (!CheckSize("counts", counts.size(), error)) {
    return false;
  }

  std::vector<double> result(kJointCount, 0.0);
  for (std::size_t i = 0; i < kJointCount; ++i) {
    if (counts[i] < kMinReportedCount || counts[i] > kMaxReportedCount) {
      std::ostringstream stream;
      stream << "reported count for joint '" << this->joint_names_[i] << "' is " << counts[i]
             << ", outside the valid STS3215 range [" << kMinReportedCount << ", "
             << kMaxReportedCount << "]";
      error = stream.str();
      return false;
    }
    result[i] = this->reference_angles_[i] +
      this->signs_[i] * (static_cast<double>(counts[i]) - this->reference_counts_[i]) /
      this->counts_per_radian_[i];
    if (!std::isfinite(result[i])) {
      error = "calibration produced a non-finite joint angle";
      return false;
    }
  }

  angles = std::move(result);
  return true;
}

}  // namespace real_bring_up
