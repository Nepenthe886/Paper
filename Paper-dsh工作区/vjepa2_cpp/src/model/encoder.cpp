#include "vjepa2/model/encoder.h"

#include <cstdio>

namespace vjepa2 {

EncoderConfig EncoderConfig::from_json(const Json& j) {
  EncoderConfig c;
  auto num = [&](const char* k, double d) -> double { return j.has(k) ? j.at(k).as_number() : d; };
  auto in = [&](const char* k, int64_t d) -> int { return j.has(k) ? static_cast<int>(j.at(k).as_int()) : static_cast<int>(d); };
  c.img_size = in("img_size", c.img_size);
  c.patch_size = in("patch_size", c.patch_size);
  c.num_frames = in("num_frames", c.num_frames);
  c.tubelet_size = in("tubelet_size", c.tubelet_size);
  c.in_chans = in("in_chans", c.in_chans);
  c.embed_dim = in("embed_dim", c.embed_dim);
  c.depth = in("depth", c.depth);
  c.num_heads = in("num_heads", c.num_heads);
  c.mlp_ratio = num("mlp_ratio", c.mlp_ratio);
  c.qkv_bias = j.has("qkv_bias") ? j.at("qkv_bias").as_bool() : c.qkv_bias;
  c.use_rope = j.has("use_rope") ? j.at("use_rope").as_bool() : c.use_rope;
  c.norm_eps = num("norm_eps", c.norm_eps);
  if (!c.use_rope) die("encoder: use_rope=false is not supported by this port");
  if (c.in_chans != 3) die("encoder: only 3 input channels are supported");
  return c;
}

Json EncoderConfig::to_json() const {
  Json j;
  j.set("img_size", Json(static_cast<int64_t>(img_size)));
  j.set("patch_size", Json(static_cast<int64_t>(patch_size)));
  j.set("num_frames", Json(static_cast<int64_t>(num_frames)));
  j.set("tubelet_size", Json(static_cast<int64_t>(tubelet_size)));
  j.set("in_chans", Json(static_cast<int64_t>(in_chans)));
  j.set("embed_dim", Json(static_cast<int64_t>(embed_dim)));
  j.set("depth", Json(static_cast<int64_t>(depth)));
  j.set("num_heads", Json(static_cast<int64_t>(num_heads)));
  j.set("mlp_ratio", Json(mlp_ratio));
  j.set("qkv_bias", Json(qkv_bias));
  j.set("use_rope", Json(use_rope));
  j.set("norm_eps", Json(norm_eps));
  return j;
}

Encoder::Encoder(const EncoderConfig& cfg)
    : cfg_(cfg),
      patch_embed_(cfg.patch_size, cfg.tubelet_size, cfg.in_chans) {
  norm_.eps = cfg.norm_eps;
  blocks_.reserve(static_cast<size_t>(cfg.depth));
  for (int i = 0; i < cfg.depth; ++i) {
    blocks_.emplace_back(cfg.embed_dim, cfg.num_heads, cfg.mlp_ratio, cfg.grid_size(),
                         cfg.qkv_bias, cfg.norm_eps);
  }
}

Tensor Encoder::forward(const Tensor& clip, const std::optional<Tensor>& mask_ids,
                        const TensorCallback& cb, const std::string& tag) const {
  TORCH_CHECK(clip.dim() == 5, "Encoder expects clip [B,C,T,H,W], got ", shape_str(clip));
  const int64_t T = clip.size(2) / cfg_.tubelet_size;
  const int64_t H = clip.size(3) / cfg_.patch_size;
  const int64_t W = clip.size(4) / cfg_.patch_size;

  Tensor x = patch_embed_.forward(clip);
  if (mask_ids.has_value()) {
    x = gather_tokens(x, *mask_ids);
  }
  if (cb) cb(tag + ".patch_embed", x);

  int idx = 0;
  for (const Block& blk : blocks_) {
    x = blk.forward(x, mask_ids, static_cast<int>(T), static_cast<int>(H), static_cast<int>(W));
    if (cb) {
      char name[64];
      std::snprintf(name, sizeof(name), "%s.block.%02d", tag.c_str(), idx);
      cb(std::string(name), x);
    }
    ++idx;
  }
  x = norm_.forward(x);
  if (cb) cb(tag + ".norm", x);
  return x;
}

void Encoder::load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt) {
  patch_embed_.load(wl, key_join(prefix, "patch_embed"), rt);
  for (int i = 0; i < cfg_.depth; ++i) {
    blocks_[static_cast<size_t>(i)].load(
        wl, key_join(prefix, "blocks." + std::to_string(i)), rt);
  }
  norm_.load(wl, key_join(prefix, "norm"), rt);
  if (wl.has(key_join(prefix, "pos_embed"))) {
    std::fprintf(stderr, "[vjepa2] note: ignoring %s (RoPE model)\n",
                 key_join(prefix, "pos_embed").c_str());
  }
}

}  // namespace vjepa2
