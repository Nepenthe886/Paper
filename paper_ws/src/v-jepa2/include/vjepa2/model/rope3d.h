#pragma once
// 3D rotary position embedding (RoPE) for V-JEPA 2, including the upstream
// "duplicated frequency" quirk that must NOT be fixed (see docs/SPEC.md §6).
#include "vjepa2/common.h"

namespace vjepa2 {

struct RopeDims {
  int d_dim = 0;
  int h_dim = 0;
  int w_dim = 0;
};

// head_dim=64 -> {20, 20, 20}; 20 == int(2 * ((head_dim // 3) // 2)).
RopeDims rope_dims(int head_dim);

// Applies the *block* rotation used by the reference implementation.
//   x   [..., N, D]  (D must be even, e.g. 20, 40, 64)
//   pos broadcastable to [..., N] (int64 or float tensor); converted to x.dtype
// The sin/cos vector is built as `sin(freq).squeeze(-1).repeat(..., 2)`, i.e.
// frequencies are duplicated across the whole vector: [f0..f9, f0..f9].
Tensor rotate_queries_or_keys(const Tensor& x, const Tensor& pos);

// 3D token positions, split into depth/height/width coordinates.
// dtype stays int64 when no fractional scaling is applied (matches torch.einsum
// promotion with bf16 in rotate_queries_or_keys), float32 otherwise.
//   ids: [N] or [B, N] int64 token ids in [0, T*H*W)
//   H, W: token grid size; grid_size: model image grid (img_size / patch_size)
// h and w are scaled by grid_size/H and grid_size/W (upstream behaviour).
struct RopePositions3D {
  Tensor d;  // [N] or [B, N]
  Tensor h;
  Tensor w;
};
RopePositions3D separate_positions_3d(const Tensor& ids, int H, int W, int grid_size,
                                      bool scale_hw);

}  // namespace vjepa2
