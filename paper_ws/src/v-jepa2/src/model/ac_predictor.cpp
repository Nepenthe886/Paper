// V-JEPA 2-AC action-conditioned predictor.
// Mirrors vjepa2/src/models/ac_predictor.py::VisionTransformerPredictorAC.
#include "vjepa2/model/ac_predictor.h"

#include <cstdio>
#include <vector>

#include "vjepa2/nn.h"
#include "vjepa2/weight_loader.h"

namespace vjepa2 {

namespace {

double jnum(const Json& j, const char* key, double fallback) {
  if (!j.has(key)) return fallback;
  return j.at(key).as_number();
}

int jint(const Json& j, const char* key, int fallback) {
  if (!j.has(key)) return fallback;
  return static_cast<int>(j.at(key).as_int());
}

bool jbool(const Json& j, const char* key, bool fallback) {
  if (!j.has(key)) return fallback;
  return j.at(key).as_bool();
}

}  // namespace

ACPredictorConfig ACPredictorConfig::from_json(const Json& j) {
  ACPredictorConfig c;
  c.img_size = jint(j, "img_size", c.img_size);
  c.patch_size = jint(j, "patch_size", c.patch_size);
  c.num_frames = jint(j, "num_frames", c.num_frames);
  c.tubelet_size = jint(j, "tubelet_size", c.tubelet_size);
  c.embed_dim = jint(j, "embed_dim", c.embed_dim);
  c.predictor_embed_dim = jint(j, "predictor_embed_dim", c.predictor_embed_dim);
  c.depth = jint(j, "depth", c.depth);
  c.num_heads = jint(j, "num_heads", c.num_heads);
  c.mlp_ratio = jnum(j, "mlp_ratio", c.mlp_ratio);
  c.qkv_bias = jbool(j, "qkv_bias", c.qkv_bias);
  c.use_rope = jbool(j, "use_rope", c.use_rope);
  c.is_frame_causal = jbool(j, "is_frame_causal", c.is_frame_causal);
  // SPEC section 2.2 calls it action_dim; section 9 calls it action_embed_dim.
  if (j.has("action_dim")) {
    c.action_dim = static_cast<int>(j.at("action_dim").as_int());
  } else if (j.has("action_embed_dim")) {
    c.action_dim = static_cast<int>(j.at("action_embed_dim").as_int());
  }
  c.use_extrinsics = jbool(j, "use_extrinsics", c.use_extrinsics);
  c.norm_eps = jnum(j, "norm_eps", c.norm_eps);

  if (!c.use_rope) die("ac predictor: use_rope=false is not supported by this port");
  if (!c.is_frame_causal) {
    die("ac predictor: is_frame_causal=false is not supported by this port "
        "(the causal mask template is part of the exported contract)");
  }
  if (c.img_size % c.patch_size != 0) die("ac predictor: img_size must be a multiple of patch_size");
  if (c.num_frames % c.tubelet_size != 0) {
    die("ac predictor: num_frames must be a multiple of tubelet_size");
  }
  if (c.predictor_embed_dim % c.num_heads != 0) {
    die("ac predictor: predictor_embed_dim must be divisible by num_heads");
  }
  return c;
}

Json ACPredictorConfig::to_json() const {
  Json j;
  j.set("img_size", Json(static_cast<int64_t>(img_size)));
  j.set("patch_size", Json(static_cast<int64_t>(patch_size)));
  j.set("num_frames", Json(static_cast<int64_t>(num_frames)));
  j.set("tubelet_size", Json(static_cast<int64_t>(tubelet_size)));
  j.set("embed_dim", Json(static_cast<int64_t>(embed_dim)));
  j.set("predictor_embed_dim", Json(static_cast<int64_t>(predictor_embed_dim)));
  j.set("depth", Json(static_cast<int64_t>(depth)));
  j.set("num_heads", Json(static_cast<int64_t>(num_heads)));
  j.set("mlp_ratio", Json(mlp_ratio));
  j.set("qkv_bias", Json(qkv_bias));
  j.set("use_rope", Json(use_rope));
  j.set("is_frame_causal", Json(is_frame_causal));
  j.set("action_dim", Json(static_cast<int64_t>(action_dim)));
  j.set("use_extrinsics", Json(use_extrinsics));
  j.set("norm_eps", Json(norm_eps));
  return j;
}

ACPredictor::ACPredictor(const ACPredictorConfig& cfg) : cfg_(cfg) {
  const int dim = cfg.predictor_embed_dim;
  blocks_.reserve(static_cast<size_t>(cfg.depth));
  for (int i = 0; i < cfg.depth; ++i) {
    blocks_.emplace_back(dim, cfg.num_heads, cfg.mlp_ratio, cfg.grid_size(), cfg.qkv_bias,
                         cfg.norm_eps);
  }
  predictor_norm_.eps = cfg.norm_eps;

  // Causal mask template: grid_depth = num_frames / tubelet_size (SPEC 6.12).
  const int grid_depth = cfg.num_frames / cfg.tubelet_size;
  const int add_tokens = cfg.use_extrinsics ? 3 : 2;
  attn_mask_ = build_action_block_causal_attention_mask(grid_depth, cfg.grid_size(),
                                                        cfg.grid_size(), add_tokens);
}

void ACPredictor::load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt) {
  const int pd = cfg_.predictor_embed_dim;
  predictor_embed_.load(wl, key_join(prefix, "predictor_embed"), rt);
  action_encoder_.load(wl, key_join(prefix, "action_encoder"), rt);
  state_encoder_.load(wl, key_join(prefix, "state_encoder"), rt);
  // The extrinsics encoder is always present in the official AC checkpoint, even
  // when use_extrinsics=false. Load (and shape-check) it so a corrupt/partial
  // manifest is caught at load time.
  extrinsics_encoder_.load(wl, key_join(prefix, "extrinsics_encoder"), rt);
  for (int i = 0; i < cfg_.depth; ++i) {
    blocks_[static_cast<size_t>(i)].load(
        wl, key_join(prefix, "predictor_blocks." + std::to_string(i)), rt);
  }
  predictor_norm_.load(wl, key_join(prefix, "predictor_norm"), rt);
  predictor_proj_.load(wl, key_join(prefix, "predictor_proj"), rt);

  auto expect = [&](const std::string& what, const Tensor& t,
                    const std::vector<int64_t>& shape) {
    std::vector<int64_t> actual(t.sizes().begin(), t.sizes().end());
    if (actual != shape) {
      die("ac predictor: " + what + " has shape " + shape_str(actual) + ", expected " +
          shape_str(shape) + " (check meta.predictor)");
    }
  };
  expect("predictor_embed.weight", predictor_embed_.weight, {pd, cfg_.embed_dim});
  expect("action_encoder.weight", action_encoder_.weight, {pd, cfg_.action_dim});
  expect("state_encoder.weight", state_encoder_.weight, {pd, cfg_.action_dim});
  expect("extrinsics_encoder.weight", extrinsics_encoder_.weight,
         {pd, static_cast<int64_t>(cfg_.action_dim) - 1});
  expect("predictor_proj.weight", predictor_proj_.weight, {cfg_.embed_dim, pd});
  expect("predictor_norm.weight", predictor_norm_.weight, {pd});
}

Tensor ACPredictor::forward(const Tensor& z, const Tensor& actions, const Tensor& states,
                            const std::optional<Tensor>& extrinsics,
                            const TensorCallback& cb) const {
  TORCH_CHECK(z.dim() == 3, "ACPredictor: z must be [B,N,D], got ", shape_str(z));
  TORCH_CHECK(actions.dim() == 3, "ACPredictor: actions must be [B,T,A], got ",
              shape_str(actions));
  TORCH_CHECK(states.dim() == 3, "ACPredictor: states must be [B,T,A], got ", shape_str(states));

  const int grid = cfg_.grid_size();
  const int64_t HW = static_cast<int64_t>(grid) * grid;
  const int cond = cfg_.use_extrinsics ? 3 : 2;
  const int64_t B = z.size(0);
  TORCH_CHECK(z.size(1) % HW == 0, "ACPredictor: N must be a multiple of H*W");
  const int64_t T = z.size(1) / HW;
  TORCH_CHECK(actions.size(1) == T, "ACPredictor: actions T=", actions.size(1),
              " != z frames ", T);
  TORCH_CHECK(states.size(1) == T, "ACPredictor: states T=", states.size(1), " != z frames ",
              T);

  Tensor x = predictor_embed_.forward(z);  // [B, T*HW, PD]

  // Interleave action / state (and optional extrinsics) tokens per frame.
  Tensor s = state_encoder_.forward(states).unsqueeze(2);  // [B,T,1,PD]
  Tensor a = action_encoder_.forward(actions).unsqueeze(2);
  Tensor x4 = x.view({B, T, HW, x.size(2)});  // [B,T,HW,PD]
  std::vector<Tensor> parts;
  parts.push_back(a);
  parts.push_back(s);
  if (cfg_.use_extrinsics) {
    TORCH_CHECK(extrinsics.has_value() && extrinsics->defined(),
                "ACPredictor: use_extrinsics=true but no extrinsics were provided");
    parts.push_back(extrinsics_encoder_.forward(*extrinsics).unsqueeze(2));
  }
  parts.push_back(x4);
  x = torch::cat(parts, 2).flatten(1, 2);  // [B, T*(cond+HW), PD]
  const int64_t N = x.size(1);
  if (cb) cb("ac.predictor_embed", x);

  Tensor attn_mask;
  if (attn_mask_.defined()) {
    TORCH_CHECK(N <= attn_mask_.size(0),
                "ACPredictor: sequence length ", N, " exceeds the ", attn_mask_.size(0),
                "-token mask template (increase meta.predictor.num_frames)");
    attn_mask = attn_mask_.slice(0, 0, N).slice(1, 0, N).to(x.device()).contiguous();
  }

  for (int i = 0; i < cfg_.depth; ++i) {
    x = blocks_[static_cast<size_t>(i)].forward(x, attn_mask, static_cast<int>(T), grid, grid,
                                                cond);
    if (cb) {
      char name[64];
      std::snprintf(name, sizeof(name), "ac.block.%02d", i);
      cb(std::string(name), x);
    }
  }

  // Drop the conditioning tokens, keep frame tokens only.
  x = x.view({B, T, cond + HW, x.size(2)});
  x = x.slice(2, cond, cond + HW).flatten(1, 2);  // [B, T*HW, PD]
  x = predictor_norm_.forward(x);
  if (cb) cb("ac.norm", x);
  x = predictor_proj_.forward(x);
  if (cb) cb("ac.proj", x);
  return x;
}

}  // namespace vjepa2
