#pragma once
// Reads the frozen weight format: data/weights/<name>.bin + <name>.json
// (see docs/SPEC.md §2). Tensors are loaded lazily from disk.
#include <map>
#include <set>
#include <string>
#include <vector>

#include "vjepa2/common.h"
#include "vjepa2/json.h"

namespace vjepa2 {

struct TensorSpec {
  std::vector<int64_t> shape;
  int64_t offset = 0;
  int64_t numel = 0;
  std::string dtype;
};

class WeightLoader {
 public:
  static WeightLoader load(const std::string& bin_path, const std::string& json_path);

  bool has(const std::string& key) const;
  std::vector<std::string> keys() const;

  // Load one tensor, cast to runtime dtype/device. Marks the key as used.
  Tensor get(const std::string& key, const Runtime& rt) const;
  // Load one tensor with an explicit shape check (throws on mismatch).
  Tensor get_checked(const std::string& key, const std::vector<int64_t>& shape, const Runtime& rt) const;
  // Raw CPU float32 tensor (used by tests).
  Tensor get_f32(const std::string& key) const;

  std::vector<int64_t> shape_of(const std::string& key) const;
  const std::string& bin_path() const { return bin_path_; }
  const Json& manifest() const { return manifest_; }
  const Json& meta() const;
  std::string kind() const;  // meta.kind ("pretrain" | "ac"), empty if absent
  // Returns meta["encoder"] / meta["predictor"]; throws if absent.
  Json config_section(const std::string& name) const;

  // Warn (stderr) about tensors with the given prefix that were never requested.
  void report_unused(const std::string& prefix, bool strict = false) const;

 private:
  std::string bin_path_;
  Json manifest_;
  std::map<std::string, TensorSpec> specs_;
  mutable std::set<std::string> used_;
};

}  // namespace vjepa2
