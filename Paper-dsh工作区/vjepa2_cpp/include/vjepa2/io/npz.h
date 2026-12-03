#pragma once
// Minimal .npz reader (zlib inflate + .npy header parsing).
#include <map>
#include <string>
#include <vector>

#include "vjepa2/common.h"

namespace vjepa2 {

struct NpzData {
  std::map<std::string, Tensor> arrays;  // CPU tensors, original dtypes
  bool has(const std::string& key) const { return arrays.count(key) > 0; }
  const Tensor& at(const std::string& key) const;
};

// Reads all arrays of a .npz archive (C-order, Fortran-order rejected).
NpzData load_npz(const std::string& path);

}  // namespace vjepa2
