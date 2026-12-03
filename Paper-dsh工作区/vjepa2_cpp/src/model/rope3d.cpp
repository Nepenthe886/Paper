#include "vjepa2/model/rope3d.h"

#include <cmath>

namespace vjepa2 {

RopeDims rope_dims(int head_dim) {
  int v = int(2 * ((head_dim / 3) / 2));
  return {v, v, v};
}

Tensor rotate_queries_or_keys(const Tensor& x, const Tensor& pos) {
  TORCH_CHECK(x.dim() >= 2, "rotate_queries_or_keys expects [..., N, D]");
  const int64_t D = x.size(-1);
  TORCH_CHECK(D % 2 == 0, "rotate dim must be even");
  const int64_t half = D / 2;

  auto opts = torch::TensorOptions().dtype(x.scalar_type()).device(x.device());
  Tensor omega = torch::arange(half, opts) / (static_cast<double>(half));
  // omega = 1 / 10000**omega
  omega = 1.0 / torch::pow(torch::scalar_tensor(10000.0, opts), omega);

  // Integer position ids get promoted exactly like torch.einsum(pos, omega) does.
  Tensor p = pos;
  if (!p.is_floating_point()) p = p.to(x.scalar_type());
  p = p.to(x.device());

  Tensor freq = p.unsqueeze(-1) * omega;  // [..., N, D/2]
  Tensor emb_sin = freq.sin();
  Tensor emb_cos = freq.cos();

  // Upstream quirk: sin(freq).squeeze(-1).repeat(1, 1, 1, 2) duplicates the whole
  // frequency vector instead of interleaving it. Must be preserved.
  emb_sin = emb_sin.squeeze(-1).repeat({1, 1, 1, 2});
  emb_cos = emb_cos.squeeze(-1).repeat({1, 1, 1, 2});

  Tensor y = x.unflatten(-1, {-1, 2});
  Tensor y1 = y.select(-1, 0);
  Tensor y2 = y.select(-1, 1);
  y = torch::stack({-y2, y1}, -1).flatten(-2);
  return (x * emb_cos) + (y * emb_sin);
}

RopePositions3D separate_positions_3d(const Tensor& ids_in, int H, int W, int grid_size,
                                      bool scale_hw) {
  TORCH_CHECK(H > 0 && W > 0, "separate_positions_3d: invalid grid");
  Tensor ids = ids_in.to(torch::kLong);
  const int64_t tokens_per_frame = static_cast<int64_t>(H) * W;

  Tensor frame = ids.div(tokens_per_frame, "floor");
  Tensor rem = ids - frame * tokens_per_frame;
  Tensor h = rem.div(W, "floor");
  Tensor w = rem - h * W;

  // The encoder path uses raw integer patch coordinates (upstream RoPEAttention
  // does not rescale), while ACRoPEAttention multiplies h/w by grid_size/H/W.
  // Keep integer dtype unless the scale is fractional, so that bf16 promotion
  // inside rotate_queries_or_keys matches torch.einsum(int_pos, bf16 omega).
  auto apply_scale = [](const Tensor& v, double scale) -> Tensor {
    if (scale == 1.0) return v;
    const double rounded = std::floor(scale);
    if (rounded == scale) return v * static_cast<int64_t>(scale);
    return v.to(torch::kFloat32) * scale;
  };

  RopePositions3D out;
  out.d = frame;
  if (!scale_hw) {
    out.h = h;
    out.w = w;
  } else {
    out.h = apply_scale(h, static_cast<double>(grid_size) / H);
    out.w = apply_scale(w, static_cast<double>(grid_size) / W);
  }
  return out;
}

}  // namespace vjepa2
