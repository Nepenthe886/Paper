#include "vjepa2/model/patch_embed.h"

namespace vjepa2 {

PatchEmbed3D::PatchEmbed3D(int patch_size, int tubelet_size, int in_chans)
    : patch_size_(patch_size), tubelet_size_(tubelet_size), in_chans_(in_chans) {}

Tensor PatchEmbed3D::forward(const Tensor& x) const {
  TORCH_CHECK(x.dim() == 5, "PatchEmbed3D expects [B,C,T,H,W], got ", shape_str(x));
  return proj_.forward(x).flatten(2).transpose(1, 2);
}

void PatchEmbed3D::load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt) {
  proj_.load(wl, key_join(prefix, "proj"), rt,
             {static_cast<int64_t>(tubelet_size_), static_cast<int64_t>(patch_size_),
              static_cast<int64_t>(patch_size_)},
             {0, 0, 0});
  int64_t out_ch = proj_.weight.size(0);
  int64_t in_ch = proj_.weight.size(1);
  TORCH_CHECK(in_ch == in_chans_, "patch embed in_chans mismatch");
  (void)out_ch;
}

}  // namespace vjepa2
