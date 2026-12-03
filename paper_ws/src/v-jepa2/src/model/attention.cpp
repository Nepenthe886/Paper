#include "vjepa2/model/attention.h"

#include <vector>

namespace vjepa2 {

RoPEAttention::RoPEAttention(int dim, int num_heads, int grid_size, bool qkv_bias)
    : dim_(dim), num_heads_(num_heads), grid_size_(grid_size) {
  TORCH_CHECK(dim % num_heads == 0, "dim must be divisible by num_heads");
  head_dim_ = dim / num_heads;
  rope_ = rope_dims(head_dim_);
  (void)qkv_bias;
}

Tensor RoPEAttention::forward(const Tensor& x, const std::optional<Tensor>& mask_ids,
                              int T, int H, int W) const {
  const int64_t B = x.size(0);
  const int64_t N = x.size(1);
  const int64_t C = x.size(2);

  Tensor qkv = qkv_.forward(x)
                   .reshape({B, N, 3, num_heads_, head_dim_})
                   .permute({2, 0, 3, 1, 4});  // [3, B, heads, N, dim]
  Tensor q = qkv.select(0, 0);
  Tensor k = qkv.select(0, 1);
  Tensor v = qkv.select(0, 2);

  Tensor d_pos;
  Tensor h_pos;
  Tensor w_pos;
  if (mask_ids.has_value()) {
    Tensor ids = mask_ids->to(x.device()).to(torch::kLong);  // [B, K]
    auto pos = separate_positions_3d(ids, H, W, grid_size_, /*scale_hw=*/false);
    d_pos = pos.d.unsqueeze(1).repeat({1, num_heads_, 1});
    h_pos = pos.h.unsqueeze(1).repeat({1, num_heads_, 1});
    w_pos = pos.w.unsqueeze(1).repeat({1, num_heads_, 1});
  } else {
    Tensor ids = torch::arange(static_cast<int64_t>(T) * H * W,
                               torch::TensorOptions().dtype(torch::kLong).device(x.device()));
    auto pos = separate_positions_3d(ids, H, W, grid_size_, /*scale_hw=*/false);  // 1-D tensors
    d_pos = pos.d;
    h_pos = pos.h;
    w_pos = pos.w;
  }

  auto slice = [&](const Tensor& t, int s, int len) { return t.slice(-1, s, s + len); };
  auto rope = [&](const Tensor& t, const Tensor& p) {
    return rotate_queries_or_keys(t, p);
  };

  int s = 0;
  Tensor qd = rope(slice(q, s, rope_.d_dim), d_pos);
  Tensor kd = rope(slice(k, s, rope_.d_dim), d_pos);
  s += rope_.d_dim;
  Tensor qh = rope(slice(q, s, rope_.h_dim), h_pos);
  Tensor kh = rope(slice(k, s, rope_.h_dim), h_pos);
  s += rope_.h_dim;
  Tensor qw = rope(slice(q, s, rope_.w_dim), w_pos);
  Tensor kw = rope(slice(k, s, rope_.w_dim), w_pos);
  s += rope_.w_dim;

  if (s < head_dim_) {
    Tensor qr = slice(q, s, head_dim_ - s);
    Tensor kr = slice(k, s, head_dim_ - s);
    q = torch::cat({qd, qh, qw, qr}, -1);
    k = torch::cat({kd, kh, kw, kr}, -1);
  } else {
    q = torch::cat({qd, qh, qw}, -1);
    k = torch::cat({kd, kh, kw}, -1);
  }

  Tensor out = at::scaled_dot_product_attention(q, k, v, c10::nullopt, 0.0, false);
  out = out.transpose(1, 2).reshape({B, N, C});
  return proj_.forward(out);
}

void RoPEAttention::load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt) {
  qkv_.load(wl, key_join(prefix, "qkv"), rt);
  proj_.load(wl, key_join(prefix, "proj"), rt);
  TORCH_CHECK(qkv_.weight.size(0) == 3 * dim_, "unexpected qkv shape for ", prefix);
  TORCH_CHECK(proj_.weight.size(0) == dim_, "unexpected proj shape for ", prefix);
}

}  // namespace vjepa2
