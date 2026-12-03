#pragma once
// Tiny inference-only nn building blocks (eval mode: no dropout / drop_path).
#include <optional>
#include <string>
#include <vector>

#include "vjepa2/common.h"
#include "vjepa2/weight_loader.h"

namespace vjepa2 {

struct Linear {
  Tensor weight;   // [out, in]
  Tensor bias;     // [out] or undefined
  bool has_bias = false;

  Tensor forward(const Tensor& x) const;
  void load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt);
};

struct LayerNorm {
  Tensor weight;   // [D]
  Tensor bias;     // [D]
  double eps = 1e-6;

  Tensor forward(const Tensor& x) const;
  void load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt);
};

struct Conv3d {
  Tensor weight;   // [out, in, kt, kh, kw]
  Tensor bias;     // [out] or undefined
  bool has_bias = false;
  std::vector<int64_t> stride;
  std::vector<int64_t> padding;

  Tensor forward(const Tensor& x) const;
  void load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt,
            const std::vector<int64_t>& stride, const std::vector<int64_t>& padding = {0, 0, 0});
};

// Transformer MLP used by V-JEPA 2: Linear -> exact GELU -> Linear.
struct Mlp {
  Linear fc1;
  Linear fc2;

  Tensor forward(const Tensor& x) const;
  void load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt);
};

// Exact (erf based) GELU, matching torch.nn.GELU() default.
Tensor gelu_exact(const Tensor& x);

}  // namespace vjepa2
