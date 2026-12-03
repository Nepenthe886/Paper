// V-JEPA 2-AC inference model (frozen frame encoder + AC predictor + teacher-
// forcing L1).  Mirrors app/vjepa_droid/train.py::forward_target /
// forward_predictions / loss_fn with normalize_reps=True, loss_exp=1,
// auto_steps=1 (only the teacher-forcing step is part of this inference port).
#include "vjepa2/model/ac_model.h"

namespace vjepa2 {

ACModelConfig ACModelConfig::from_json(const Json& meta) {
  if (!meta.is_object() || !meta.has("encoder")) {
    die("AC model config: missing 'encoder' section");
  }
  if (!meta.has("predictor")) {
    die("AC model config: missing 'predictor' section");
  }
  ACModelConfig c;
  c.encoder = EncoderConfig::from_json(meta.at("encoder"));
  c.predictor = ACPredictorConfig::from_json(meta.at("predictor"));
  return c;
}

Json ACModelConfig::to_json() const {
  Json j;
  j.set("encoder", encoder.to_json());
  j.set("predictor", predictor.to_json());
  return j;
}

ACModel::ACModel(const ACModelConfig& cfg)
    : cfg_(cfg), encoder_(cfg.encoder), predictor_(cfg.predictor) {}

void ACModel::load(const WeightLoader& wl, const Runtime& rt, const std::string& encoder_prefix,
                   const std::string& predictor_prefix) {
  encoder_.load(wl, encoder_prefix, rt);
  predictor_.load(wl, predictor_prefix, rt);
}

Tensor ACModel::encode_frames(const Tensor& clip, const TensorCallback& cb,
                              const std::string& tag) const {
  TORCH_CHECK(clip.dim() == 5, "ACModel::encode_frames expects clip [B,3,T,H,W], got ",
              shape_str(clip));
  TORCH_CHECK(clip.size(1) == 3, "ACModel::encode_frames expects 3 input channels");
  const int64_t B = clip.size(0);
  const int64_t T = clip.size(2);

  // [B,3,T,H,W] -> [B*T,3,1,H,W] -> replicate the single frame along the tubelet
  // dimension of 2 (SPEC 6.13 / notebooks/utils/world_model_wrapper.py::encode).
  Tensor frames = clip.permute({0, 2, 1, 3, 4}).flatten(0, 1);  // [B*T,3,H,W]
  frames = frames.unsqueeze(2).repeat({1, 1, 2, 1, 1});          // [B*T,3,2,H,W]
  Tensor h = encoder_.forward(frames, std::nullopt, cb, tag);    // [B*T,HW,D]
  return h.view({B, T, h.size(1), h.size(2)}).flatten(1, 2);     // [B,T*HW,D]
}

ACModel::Output ACModel::forward(const Tensor& clip, const Tensor& actions,
                                 const Tensor& states,
                                 const std::optional<Tensor>& extrinsics,
                                 const TensorCallback& cb) const {
  TORCH_CHECK(clip.dim() == 5, "ACModel::forward expects clip [B,3,T,H,W], got ",
              shape_str(clip));
  const int64_t T = clip.size(2);
  TORCH_CHECK(T >= 2, "ACModel::forward needs at least 2 frames, got ", T);

  Output out;
  out.h = encode_frames(clip, cb, "enc");  // [B, T*HW, D]  (raw, not normalized)
  const int64_t D = out.h.size(2);
  const int64_t HW = out.h.size(1) / T;
  const int64_t Tp = T - 1;

  TORCH_CHECK(actions.dim() == 3 && actions.size(0) == out.h.size(0) &&
                  actions.size(1) == Tp && actions.size(2) == 7,
              "ACModel::forward expects actions [B,T-1,7], got ", shape_str(actions));
  TORCH_CHECK(states.dim() == 3 && states.size(0) == out.h.size(0) && states.size(1) == Tp &&
                  states.size(2) == 7,
              "ACModel::forward expects states [B,T-1,7], got ", shape_str(states));

  // h_norm = F.layer_norm(h, (D,))  (no affine, PyTorch default eps=1e-5).
  out.h_norm = layer_norm_no_affine(out.h);

  // Teacher forcing: predict frames 1..T-1 from frames 0..T-2 + actions/states.
  Tensor x_ctx = out.h_norm.slice(1, 0, Tp * HW);
  out.pred = predictor_.forward(x_ctx, actions, states, extrinsics, cb);
  out.pred_norm = layer_norm_no_affine(out.pred);

  if (out.pred.size(1) != Tp * HW) {
    die("ACModel::forward: predictor produced " + std::to_string(out.pred.size(1)) +
        " tokens, expected " + std::to_string(Tp * HW));
  }

  // loss = mean(|LN(pred) - h_norm[:, HW:]|)  (L1, loss_exp=1, reduce all).
  Tensor target = out.h_norm.slice(1, HW, T * HW);
  out.loss = (out.pred_norm - target).abs().mean().reshape({1});
  (void)D;
  return out;
}

}  // namespace vjepa2
