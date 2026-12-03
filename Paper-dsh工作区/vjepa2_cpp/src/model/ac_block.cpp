#include "vjepa2/model/ac_block.h"

namespace vjepa2 {

ACBlock::ACBlock(int dim, int num_heads, double mlp_ratio, int grid_size, bool qkv_bias,
                 double norm_eps)
    : attn_(dim, num_heads, grid_size, qkv_bias) {
  norm1_.eps = norm_eps;
  norm2_.eps = norm_eps;
  int hidden = static_cast<int>(dim * mlp_ratio);
  mlp_.fc1.weight = torch::empty({hidden, dim});
  mlp_.fc2.weight = torch::empty({dim, hidden});
}

Tensor ACBlock::forward(const Tensor& x, const Tensor& attn_mask, int T, int H, int W,
                        int action_tokens) const {
  Tensor y = attn_.forward(norm1_.forward(x), attn_mask, T, H, W, action_tokens);
  Tensor out = x + y;
  out = out + mlp_.forward(norm2_.forward(out));
  return out;
}

void ACBlock::load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt) {
  norm1_.load(wl, key_join(prefix, "norm1"), rt);
  norm2_.load(wl, key_join(prefix, "norm2"), rt);
  attn_.load(wl, key_join(prefix, "attn"), rt);
  mlp_.load(wl, key_join(prefix, "mlp"), rt);
}

}  // namespace vjepa2
