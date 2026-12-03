#pragma once
// RoPE attention block used by the V-JEPA 2 encoder and pretraining predictor.
#include <optional>

#include "vjepa2/model/rope3d.h"
#include "vjepa2/nn.h"

namespace vjepa2 {

class RoPEAttention {
 public:
  RoPEAttention(int dim, int num_heads, int grid_size, bool qkv_bias = true);

  // x:      [B, N, C]
  // mask_ids: optional [B, N] int64 global token ids (masked-encoder path).
  //           When null, ids = arange(T*H*W) (single sequence, broadcast over B).
  Tensor forward(const Tensor& x, const std::optional<Tensor>& mask_ids,
                 int T, int H, int W) const;

  void load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt);

  int num_heads() const { return num_heads_; }
  int head_dim() const { return head_dim_; }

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
