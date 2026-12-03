#pragma once
// V-JEPA 2-AC predictor: 24 layers / 1024-d / 16 heads, frame-causal,
// action + state (+ optional extrinsics) conditioning tokens.
#include <optional>
#include <string>
#include <vector>

#include "vjepa2/golden.h"
#include "vjepa2/model/ac_block.h"

namespace vjepa2 {

struct ACPredictorConfig {
  int img_size = 256;
  int patch_size = 16;
  int num_frames = 64;  // grid depth used to pre-build the causal mask template
  int tubelet_size = 2;
  int embed_dim = 1408;
  int predictor_embed_dim = 1024;
  int depth = 24;
  int num_heads = 16;
  double mlp_ratio = 4.0;
  bool qkv_bias = true;
  bool use_rope = true;
  bool is_frame_causal = true;
  int action_dim = 7;
  bool use_extrinsics = false;
  double norm_eps = 1e-6;

  static ACPredictorConfig from_json(const Json& j);
  Json to_json() const;
  int grid_size() const { return img_size / patch_size; }
};

class ACPredictor {
 public:
  explicit ACPredictor(const ACPredictorConfig& cfg);

  // z:          [B, T*H*W, embed_dim]           encoder features per frame
  // actions:    [B, T, action_dim]
  // states:     [B, T, action_dim]
  // extrinsics: optional [B, T, action_dim-1]
  // returns     [B, T*H*W, embed_dim]           predicted next-frame latents
  // Activation sink names: "ac.predictor_embed", "ac.block.NN", "ac.norm", "ac.proj".
  Tensor forward(const Tensor& z, const Tensor& actions, const Tensor& states,
                 const std::optional<Tensor>& extrinsics = std::nullopt,
                 const TensorCallback& cb = nullptr) const;

  void load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt);

  const Tensor& attn_mask() const { return attn_mask_; }
  const ACPredictorConfig& config() const { return cfg_; }

 private:
  ACPredictorConfig cfg_;
  Linear predictor_embed_;
  Linear action_encoder_;
  Linear state_encoder_;
  Linear extrinsics_encoder_;
  std::vector<ACBlock> blocks_;
  LayerNorm predictor_norm_;
  Linear predictor_proj_;
  Tensor attn_mask_;  // bool [Nmax, Nmax] built from cfg_.num_frames
};

}  // namespace vjepa2
