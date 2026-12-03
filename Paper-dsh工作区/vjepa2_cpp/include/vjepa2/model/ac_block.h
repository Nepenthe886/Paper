#pragma once
// AC predictor block: pre-LN + action-conditioned RoPE attention + MLP.
#include "vjepa2/model/ac_attention.h"

namespace vjepa2 {

class ACBlock {
 public:
  ACBlock(int dim, int num_heads, double mlp_ratio, int grid_size,
          bool qkv_bias = true, double norm_eps = 1e-6);

  Tensor forward(const Tensor& x, const Tensor& attn_mask,
                 int T, int H, int W, int action_tokens) const;

  void load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt);

 private:
  LayerNorm norm1_;
  LayerNorm norm2_;
  Mlp mlp_;
  ACRoPEAttention attn_;
};

}  // namespace vjepa2
