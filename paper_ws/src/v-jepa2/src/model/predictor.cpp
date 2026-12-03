#include "vjepa2/model/predictor.h"

#include <cstdio>

namespace vjepa2 {

namespace {

// Number of trainable token slots of the reference module:
//   (num_frames // tubelet_size) * grid * grid  for video, grid*grid for images.
// The learnable mask tokens are repeated to this length before they are gathered
// with the target ids, exactly like `pred_tokens.repeat(B, self.num_patches, 1)`
// in src/models/predictor.py.  We only need the bound for validation (the actual
// repeat is replaced by an equivalent broadcast).
int64_t predictor_num_patches(const PredictorConfig& c) {
  const int64_t grid = c.grid_size();
  if (c.num_frames > 1) {
    return static_cast<int64_t>(c.num_frames / c.tubelet_size) * grid * grid;
  }
  return grid * grid;
}

}  // namespace

// ---------------------------------------------------------------------------
// config
// ---------------------------------------------------------------------------
PredictorConfig PredictorConfig::from_json(const Json& j) {
  PredictorConfig c;
  auto num = [&](const char* k, double d) -> double { return j.has(k) ? j.at(k).as_number() : d; };
  auto in = [&](const char* k, int64_t d) -> int {
    return j.has(k) ? static_cast<int>(j.at(k).as_int()) : static_cast<int>(d);
  };
  c.img_size = in("img_size", c.img_size);
  c.patch_size = in("patch_size", c.patch_size);
  c.num_frames = in("num_frames", c.num_frames);
  c.tubelet_size = in("tubelet_size", c.tubelet_size);
  c.embed_dim = in("embed_dim", c.embed_dim);
  c.predictor_embed_dim = in("predictor_embed_dim", c.predictor_embed_dim);
  c.depth = in("depth", c.depth);
  c.num_heads = in("num_heads", c.num_heads);
  c.mlp_ratio = num("mlp_ratio", c.mlp_ratio);
  c.qkv_bias = j.has("qkv_bias") ? j.at("qkv_bias").as_bool() : c.qkv_bias;
  c.use_rope = j.has("use_rope") ? j.at("use_rope").as_bool() : c.use_rope;
  c.num_mask_tokens = in("num_mask_tokens", c.num_mask_tokens);
  c.norm_eps = num("norm_eps", c.norm_eps);
  // out_embed_dim=None -> embed_dim; the reference also accepts teacher_embed_dim.
  if (j.has("out_embed_dim")) {
    c.out_embed_dim = in("out_embed_dim", c.out_embed_dim);
  } else if (j.has("teacher_embed_dim")) {
    c.out_embed_dim = in("teacher_embed_dim", c.embed_dim);
  } else {
    c.out_embed_dim = c.embed_dim;
  }
  if (!c.use_rope) die("predictor: use_rope=false is not supported by this port");
  if (c.depth <= 0) die("predictor: depth must be positive");
  if (c.num_mask_tokens <= 0) die("predictor: num_mask_tokens must be positive");
  if (c.patch_size <= 0 || c.img_size <= 0) die("predictor: invalid img_size/patch_size");
  if (c.img_size % c.patch_size != 0) die("predictor: img_size must be a multiple of patch_size");
  if (c.predictor_embed_dim % c.num_heads != 0) {
    die("predictor: predictor_embed_dim must be divisible by num_heads");
  }
  return c;
}

Json PredictorConfig::to_json() const {
  Json j;
  j.set("img_size", Json(static_cast<int64_t>(img_size)));
  j.set("patch_size", Json(static_cast<int64_t>(patch_size)));
  j.set("num_frames", Json(static_cast<int64_t>(num_frames)));
  j.set("tubelet_size", Json(static_cast<int64_t>(tubelet_size)));
  j.set("embed_dim", Json(static_cast<int64_t>(embed_dim)));
  j.set("predictor_embed_dim", Json(static_cast<int64_t>(predictor_embed_dim)));
  j.set("out_embed_dim", Json(static_cast<int64_t>(out_embed_dim)));
  j.set("depth", Json(static_cast<int64_t>(depth)));
  j.set("num_heads", Json(static_cast<int64_t>(num_heads)));
  j.set("mlp_ratio", Json(mlp_ratio));
  j.set("qkv_bias", Json(qkv_bias));
  j.set("use_rope", Json(use_rope));
  j.set("num_mask_tokens", Json(static_cast<int64_t>(num_mask_tokens)));
  j.set("norm_eps", Json(norm_eps));
  return j;
}

// ---------------------------------------------------------------------------
// construction / loading
// ---------------------------------------------------------------------------
Predictor::Predictor(const PredictorConfig& cfg) : cfg_(cfg) {
  predictor_norm_.eps = cfg.norm_eps;
  blocks_.reserve(static_cast<size_t>(cfg.depth));
  for (int i = 0; i < cfg.depth; ++i) {
    blocks_.emplace_back(cfg.predictor_embed_dim, cfg.num_heads, cfg.mlp_ratio, cfg.grid_size(),
                         cfg.qkv_bias, cfg.norm_eps);
  }
}

void Predictor::load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt) {
  predictor_embed_.load(wl, key_join(prefix, "predictor_embed"), rt);
  if (predictor_embed_.weight.size(0) != cfg_.predictor_embed_dim ||
      predictor_embed_.weight.size(1) != cfg_.embed_dim) {
    die("predictor_embed.weight shape mismatch: manifest " +
        shape_str(predictor_embed_.weight) + " vs config [" +
        std::to_string(cfg_.predictor_embed_dim) + "," + std::to_string(cfg_.embed_dim) + "]");
  }

  mask_tokens_.clear();
  mask_tokens_.reserve(static_cast<size_t>(cfg_.num_mask_tokens));
  for (int i = 0; i < cfg_.num_mask_tokens; ++i) {
    const std::string key = key_join(prefix, "mask_tokens." + std::to_string(i));
    if (!wl.has(key)) {
      die("missing mask token weight: " + key + " (num_mask_tokens=" +
          std::to_string(cfg_.num_mask_tokens) + ")");
    }
    mask_tokens_.push_back(wl.get_checked(
        key, {1, 1, static_cast<int64_t>(cfg_.predictor_embed_dim)}, rt));
  }

  for (int i = 0; i < cfg_.depth; ++i) {
    blocks_[static_cast<size_t>(i)].load(
        wl, key_join(prefix, "predictor_blocks." + std::to_string(i)), rt);
  }

  predictor_norm_.load(wl, key_join(prefix, "predictor_norm"), rt);
  predictor_proj_.load(wl, key_join(prefix, "predictor_proj"), rt);
  if (predictor_proj_.weight.size(0) != cfg_.out_embed_dim ||
      predictor_proj_.weight.size(1) != cfg_.predictor_embed_dim) {
    die("predictor_proj.weight shape mismatch: manifest " +
        shape_str(predictor_proj_.weight) + " vs config [" +
        std::to_string(cfg_.out_embed_dim) + "," + std::to_string(cfg_.predictor_embed_dim) + "]");
  }

  // The RoPE predictor has no learned positional embedding; a real checkpoint may
  // still carry `predictor_pos_embed` (our manifests skip pos_embed keys).
  const std::string pos_key = key_join(prefix, "predictor_pos_embed");
  if (wl.has(pos_key)) {
    std::fprintf(stderr, "[vjepa2] note: ignoring %s (RoPE predictor)\n", pos_key.c_str());
  }
}

// ---------------------------------------------------------------------------
// forward -- strict port of vjepa2/src/models/predictor.py::forward
// ---------------------------------------------------------------------------
Tensor Predictor::forward(const Tensor& x_ctx, const Tensor& mask_ctx, const Tensor& mask_tgt,
                          int64_t mask_index, const TensorCallback& cb) const {
  TORCH_CHECK(x_ctx.dim() == 3, "Predictor expects x_ctx [B,N_ctx,D], got ", shape_str(x_ctx));
  const int64_t B = x_ctx.size(0);
  const int64_t N_ctx = x_ctx.size(1);
  const int64_t D_in = x_ctx.size(2);
  const int64_t P = cfg_.predictor_embed_dim;
  if (D_in != cfg_.embed_dim) {
    die("predictor: x_ctx last dim " + std::to_string(D_in) + " != embed_dim " +
        std::to_string(cfg_.embed_dim));
  }

  Tensor mctx = mask_ctx.to(x_ctx.device()).to(torch::kLong);
  Tensor mtgt = mask_tgt.to(x_ctx.device()).to(torch::kLong);
  TORCH_CHECK(mctx.dim() == 2 && mctx.size(0) == B && mctx.size(1) == N_ctx,
              "mask_ctx must be [B, N_ctx] = [", B, ", ", N_ctx, "], got ", shape_str(mctx));
  TORCH_CHECK(mtgt.dim() == 2 && mtgt.size(0) == B,
              "mask_tgt must be [B, N_tgt], got ", shape_str(mtgt));
  const int64_t K = mtgt.size(1);

  // -- sanity: the reference gathers the repeated mask tokens with mask_tgt, so
  //    every target id must index into [0, num_patches) of the predictor grid.
  const int64_t num_patches = predictor_num_patches(cfg_);
  if (K > 0) {
    const int64_t lo = mtgt.min().item<int64_t>();
    const int64_t hi = mtgt.max().item<int64_t>();
    if (lo < 0 || hi >= num_patches) {
      die("predictor: mask_tgt ids must be in [0," + std::to_string(num_patches) +
          ") (predictor grid), got [" + std::to_string(lo) + "," + std::to_string(hi) + "]");
    }
  }
  if (N_ctx > 0 && mctx.min().item<int64_t>() < 0) {
    die("predictor: mask_ctx contains a negative token id");
  }

  // x = self.predictor_embed(x)   (no positional embedding with RoPE)
  Tensor x = predictor_embed_.forward(x_ctx);
  if (cb) cb("pred.predictor_embed", x);

  // -- target tokens: mask_tokens[mask_index % num_mask_tokens], repeated to
  //    [B, num_patches, P] then gathered with mask_tgt (here an equivalent
  //    broadcast to [B, K, P]; P>0 so gather is the identity on the id axis).
  const int64_t num_masks = static_cast<int64_t>(mask_tokens_.size());
  int64_t mi = mask_index % num_masks;
  if (mi < 0) mi += num_masks;  // Python semantics for negative indices
  Tensor tok = mask_tokens_[static_cast<size_t>(mi)];  // [1,1,P]
  Tensor pred_tokens = tok.expand({B, K, P}).contiguous();

  // -- Concatenate context & target tokens, then positions.
  Tensor all_x = torch::cat({x, pred_tokens}, /*dim=*/1);          // [B, N_ctx+K, P]
  Tensor masks = torch::cat({mctx, mtgt}, /*dim=*/1);              // [B, N_ctx+K]

  // -- Put tokens in sorted order (torch.argsort default, exact same op).
  Tensor argsort = torch::argsort(masks, /*dim=*/static_cast<int64_t>(1), /*descending=*/false);
  Tensor masks_sorted = masks.gather(1, argsort);
  const int64_t N = N_ctx + K;
  Tensor x_sorted = all_x.gather(1, argsort.unsqueeze(-1).expand({B, N, P}).contiguous());

  // -- Transformer stack.  The reference calls blk(x, mask=masks) with
  //    T/H_patches/W_patches unset, so RoPEAttention derives positions with the
  //    model's own grid_size (tokens_per_frame = grid^2, tokens_per_row = grid).
  //    SeparatePositions3D with H=W=grid_size reproduces that exactly.
  const int T = cfg_.num_frames / cfg_.tubelet_size;
  const int G = cfg_.grid_size();
  for (size_t i = 0; i < blocks_.size(); ++i) {
    x_sorted = blocks_[i].forward(x_sorted, masks_sorted, T, G, G);
    if (cb) {
      char name[64];
      std::snprintf(name, sizeof(name), "pred.block.%02d", static_cast<int>(i));
      cb(std::string(name), x_sorted);
    }
  }
  x_sorted = predictor_norm_.forward(x_sorted);
  if (cb) cb("pred.norm", x_sorted);

  // -- Return output corresponding to target tokens: reverse the sort, then take
  //    the last N_tgt positions (the original mask_tgt order).
  Tensor reverse_argsort =
      torch::argsort(argsort, /*dim=*/static_cast<int64_t>(1), /*descending=*/false);
  Tensor x_unsorted =
      x_sorted.gather(1, reverse_argsort.unsqueeze(-1).expand({B, N, P}).contiguous());
  Tensor target = x_unsorted.slice(1, N_ctx, N_ctx + K);
  if (cb) cb("pred.proj", target);  // `pred.proj` = input of predictor_proj (SPEC section 5)
  return predictor_proj_.forward(target);
}

}  // namespace vjepa2
