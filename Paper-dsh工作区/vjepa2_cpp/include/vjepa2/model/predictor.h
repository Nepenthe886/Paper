#pragma once
// Pretraining predictor: 12 layers / 384-d / 12 heads, learnable mask tokens.
#include <vector>

#include "vjepa2/golden.h"
#include "vjepa2/model/block.h"

namespace vjepa2 {

struct PredictorConfig {
  int img_size = 256;
  int patch_size = 16;
  int num_frames = 64;
  int tubelet_size = 2;
  int embed_dim = 1408;
  int predictor_embed_dim = 384;
  int out_embed_dim = 1408;
  int depth = 12;
  int num_heads = 12;
  double mlp_ratio = 4.0;
  bool qkv_bias = true;
  bool use_rope = true;
  int num_mask_tokens = 10;
  double norm_eps = 1e-6;

  static PredictorConfig from_json(const Json& j);
  Json to_json() const;
  int grid_size() const { return img_size / patch_size; }
};

class Predictor {
 public:
  explicit Predictor(const PredictorConfig& cfg);

  // x_ctx:    [B, N_ctx, embed_dim]  context-token encoder features
  // mask_ctx: [B, N_ctx] int64       global ids of context tokens (must match x_ctx order)
  // mask_tgt: [B, N_tgt] int64       global ids of tokens to predict
  // returns  [B, N_tgt, out_embed_dim] predictions in mask_tgt order.
  // Activation sink names: "pred.predictor_embed", "pred.block.NN", "pred.norm", "pred.proj".
  Tensor forward(const Tensor& x_ctx, const Tensor& mask_ctx, const Tensor& mask_tgt,
                 int64_t mask_index, const TensorCallback& cb = nullptr) const;

  void load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt);
  const PredictorConfig& config() const { return cfg_; }

 private:
  PredictorConfig cfg_;
  Linear predictor_embed_;
  std::vector<Tensor> mask_tokens_;  // num_mask_tokens x [1,1,predictor_embed_dim]
  std::vector<Block> blocks_;
  LayerNorm predictor_norm_;
  Linear predictor_proj_;
};

}  // namespace vjepa2
