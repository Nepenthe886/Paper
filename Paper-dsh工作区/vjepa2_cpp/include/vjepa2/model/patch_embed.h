#pragma once
// Conv3d patch embedding (kernel == stride == (tubelet, patch, patch)).
#include "vjepa2/nn.h"

namespace vjepa2 {

class PatchEmbed3D {
 public:
  PatchEmbed3D(int patch_size, int tubelet_size, int in_chans);

  // x [B, C, T, H, W] -> tokens [B, (T/tubelet)*(H/patch)*(W/patch), embed_dim]
  Tensor forward(const Tensor& x) const;

  void load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt);

 private:
  int patch_size_ = 16;
  int tubelet_size_ = 2;
  int in_chans_ = 3;
  Conv3d proj_;
};

}  // namespace vjepa2
