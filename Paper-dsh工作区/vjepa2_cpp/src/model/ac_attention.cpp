#include "vjepa2/model/ac_attention.h"

#include <vector>

namespace vjepa2 {

Tensor build_action_block_causal_attention_mask(int T, int H, int W, int add_tokens) {
  const int64_t n_t = static_cast<int64_t>(add_tokens) + static_cast<int64_t>(H) * W;
  const int64_t N = static_cast<int64_t>(T) * n_t;
  Tensor mask = torch::zeros({N, N}, torch::TensorOptions().dtype(torch::kBool));
  for (int t1 = 0; t1 < T; ++t1) {
    for (int t2 = 0; t2 < t1 + 1; ++t2) {
      mask.slice(0, t1 * n_t, (t1 + 1) * n_t)
          .slice(1, t2 * n_t, (t2 + 1) * n_t)
          .fill_(true);
    }
  }
  return mask;
}

ACRoPEAttention::ACRoPEAttention(int dim, int num_heads, int grid_size, bool qkv_bias)
    : dim_(dim), num_heads_(num_heads), grid_size_(grid_size) {
  TORCH_CHECK(dim % num_heads == 0, "dim must be divisible by num_heads");
  head_dim_ = dim / num_heads;
  rope_ = rope_dims(head_dim_);
  (void)qkv_bias;
}

Tensor ACRoPEAttention::forward(const Tensor& x, const Tensor& attn_mask, int T, int H, int W,
                                int action_tokens) const {
  const int64_t B = x.size(0);
  const int64_t N = x.size(1);
  const int64_t C = x.size(2);
  TORCH_CHECK(N == static_cast<int64_t>(T) * (action_tokens + static_cast<int64_t>(H) * W),
              "ACRoPEAttention: unexpected sequence length");

  Tensor ids = torch::arange(static_cast<int64_t>(T) * H * W,
                             torch::TensorOptions().dtype(torch::kLong).device(x.device()));
  auto fpos = separate_positions_3d(ids, H, W, grid_size_, /*scale_hw=*/true);

  auto rotate_dims = [&](const Tensor& q_in, const Tensor& k_in) {
    std::vector<Tensor> q_parts;
    std::vector<Tensor> k_parts;
    int s = 0;
    q_parts.push_back(rotate_queries_or_keys(q_in.slice(-1, s, s + rope_.d_dim), fpos.d));
    k_parts.push_back(rotate_queries_or_keys(k_in.slice(-1, s, s + rope_.d_dim), fpos.d));
    s += rope_.d_dim;
    q_parts.push_back(rotate_queries_or_keys(q_in.slice(-1, s, s + rope_.h_dim), fpos.h));
    k_parts.push_back(rotate_queries_or_keys(k_in.slice(-1, s, s + rope_.h_dim), fpos.h));
    s += rope_.h_dim;
    q_parts.push_back(rotate_queries_or_keys(q_in.slice(-1, s, s + rope_.w_dim), fpos.w));
    k_parts.push_back(rotate_queries_or_keys(k_in.slice(-1, s, s + rope_.w_dim), fpos.w));
    s += rope_.w_dim;
    if (s < head_dim_) {
      q_parts.push_back(q_in.slice(-1, s, head_dim_));
      k_parts.push_back(k_in.slice(-1, s, head_dim_));
    }
    return std::make_pair(torch::cat(q_parts, -1), torch::cat(k_parts, -1));
  };

  Tensor x_frame = x;
  Tensor action_q, action_k, action_v;
  if (action_tokens > 0) {
    Tensor xv = x.reshape({B, -1, action_tokens + static_cast<int64_t>(H) * W, C});
    std::vector<Tensor> aq, ak, av;
    Tensor tpos = torch::arange(T, torch::TensorOptions().dtype(torch::kLong).device(x.device()));
    for (int i = 0; i < action_tokens; ++i) {
      Tensor a = xv.slice(2, i, i + 1).flatten(1, 2);  // [B, T, C]
      Tensor qkv = qkv_.forward(a)
                       .unflatten(-1, {3, num_heads_, -1})
                       .permute({2, 0, 3, 1, 4});  // [3, B, heads, T, dim]
      Tensor q = qkv.select(0, 0);
      Tensor k = qkv.select(0, 1);
      Tensor v = qkv.select(0, 2);
      Tensor qd = rotate_queries_or_keys(q.slice(-1, 0, rope_.d_dim), tpos);
      Tensor kd = rotate_queries_or_keys(k.slice(-1, 0, rope_.d_dim), tpos);
      Tensor qr = q.slice(-1, rope_.d_dim, head_dim_);
      Tensor kr = k.slice(-1, rope_.d_dim, head_dim_);
      aq.push_back(torch::cat({qd, qr}, -1).view({B, num_heads_, T, 1, -1}));
      ak.push_back(torch::cat({kd, kr}, -1).view({B, num_heads_, T, 1, -1}));
      av.push_back(v.view({B, num_heads_, T, 1, -1}));
    }
    action_q = torch::cat(aq, 3).flatten(2, 3);  // [B, heads, T*A, dim]
    action_k = torch::cat(ak, 3).flatten(2, 3);
    action_v = torch::cat(av, 3).flatten(2, 3);
    x_frame = xv.slice(2, action_tokens, action_tokens + static_cast<int64_t>(H) * W)
                  .flatten(1, 2);  // [B, T*HW, C]
  }

  Tensor qkv = qkv_.forward(x_frame)
                   .reshape({B, static_cast<int64_t>(T) * H * W, 3, num_heads_, head_dim_})
                   .permute({2, 0, 3, 1, 4});
  Tensor q = qkv.select(0, 0);
  Tensor k = qkv.select(0, 1);
  Tensor v = qkv.select(0, 2);
  auto rotated = rotate_dims(q, k);
  q = rotated.first;
  k = rotated.second;

  if (action_tokens > 0) {
    auto merge = [&](const Tensor& tf, const Tensor& ta) {
      Tensor tx = tf.reshape({B, num_heads_, T, static_cast<int64_t>(H) * W, -1});
      Tensor tap = ta.reshape({B, num_heads_, T, action_tokens, -1});
      return torch::cat({tap, tx}, 3).flatten(2, 3);
    };
    q = merge(q, action_q);
    k = merge(k, action_k);
    v = merge(v, action_v);
  }

  Tensor out = at::scaled_dot_product_attention(q, k, v, attn_mask, 0.0, false);
  out = out.transpose(1, 2).reshape({B, N, C});
  return proj_.forward(out);
}

void ACRoPEAttention::load(const WeightLoader& wl, const std::string& prefix,
                           const Runtime& rt) {
  qkv_.load(wl, key_join(prefix, "qkv"), rt);
  proj_.load(wl, key_join(prefix, "proj"), rt);
  TORCH_CHECK(qkv_.weight.size(0) == 3 * dim_, "unexpected qkv shape for ", prefix);
}

}  // namespace vjepa2
