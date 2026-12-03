#pragma once
// V-JEPA 2 vision transformer encoder (ViT-L / ViT-H / ViT-g, RoPE, no cls token).
#include <optional>
#include <string>
#include <vector>

#include "vjepa2/golden.h"
#include "vjepa2/model/block.h"
#include "vjepa2/model/patch_embed.h"

namespace vjepa2 {

struct EncoderConfig {
  int img_size = 256;
  int patch_size = 16;
  int num_frames = 64;
  int tubelet_size = 2;
  int in_chans = 3;
  int embed_dim = 1024;
  int depth = 24;
  int num_heads = 16;
  double mlp_ratio = 4.0;
  bool qkv_bias = true;
  bool use_rope = true;
  double norm_eps = 1e-6;

  static EncoderConfig from_json(const Json& j);
  Json to_json() const;
  int grid_size() const { return img_size / patch_size; }
  int num_patches() const { return (num_frames / tubelet_size) * grid_size() * grid_size(); }
};

class Encoder {
 public:
  explicit Encoder(const EncoderConfig& cfg);

  // clip: [B, 3, T, H, W] (T multiple of tubelet_size, H/W multiple of patch_size)
  // mask_ids: optional [B, K] int64 global token ids -> gather tokens before the
  //           transformer stack; RoPE positions use the *global* ids.
  // cb: optional activation sink; names "tr.patch_embed", "tr.block.NN", "tr.norm".
  Tensor forward(const Tensor& clip,
                 const std::optional<Tensor>& mask_ids = std::nullopt,
                 const TensorCallback& cb = nullptr,
                 const std::string& tag = "tr") const;

  void load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt);
  const EncoderConfig& config() const { return cfg_; }

 private:
  EncoderConfig cfg_;
  PatchEmbed3D patch_embed_;
  std::vector<Block> blocks_;
  LayerNorm norm_;
};

}  // namespace vjepa2
