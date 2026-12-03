#pragma once
// Action-conditioned RoPE attention (V-JEPA 2-AC predictor blocks).
#include "vjepa2/model/rope3d.h"
#include "vjepa2/nn.h"

namespace vjepa2 {

// Bool block-causal mask, True = visible.
// N_T = add_tokens + H*W, N = T*N_T; frame t attends to frames [0..t] (all tokens).
Tensor build_action_block_causal_attention_mask(int T, int H, int W, int add_tokens);

class ACRoPEAttention {
 public:
  ACRoPEAttention(int dim, int num_heads, int grid_size, bool qkv_bias = true);

  // x:          [B, T*(action_tokens + H*W), C]
  // attn_mask:  [x.size(1), x.size(1)] bool, True = visible
  Tensor forward(const Tensor& x, const Tensor& attn_mask,
                 int T, int H, int W, int action_tokens) const;

  void load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt);

 private:
  int dim_ = 0;
  int num_heads_ = 0;
  int head_dim_ = 0;
  int grid_size_ = 16;
  RopeDims rope_;
  Linear qkv_;
  Linear proj_;
};

}  // namespace vjepa2
