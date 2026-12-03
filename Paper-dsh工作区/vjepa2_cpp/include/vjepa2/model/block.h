#pragma once
// Pre-LN transformer block (bidirectional, RoPE) used by encoder + predictor.
#include <optional>

#include "vjepa2/model/attention.h"

namespace vjepa2 {

class Block {
 public:
  Block(int dim, int num_heads, double mlp_ratio, int grid_size,
        bool qkv_bias = true, double norm_eps = 1e-6);

  Tensor forward(const Tensor& x, const std::optional<Tensor>& mask_ids,
                 int T, int H, int W) const;

  void load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt);

 private:
  LayerNorm norm1_;
  LayerNorm norm2_;
  Mlp mlp_;
  RoPEAttention attn_;
};

}  // namespace vjepa2
