#pragma once
// V-JEPA 2-AC inference model: frozen frame encoder + action-conditioned
// predictor + teacher-forcing L1 (matches app/vjepa_droid/train.py).
#include <optional>

#include "vjepa2/model/ac_predictor.h"
#include "vjepa2/model/encoder.h"

namespace vjepa2 {

struct ACModelConfig {
  EncoderConfig encoder;
  ACPredictorConfig predictor;

  static ACModelConfig from_json(const Json& meta);
  Json to_json() const;
};

class ACModel {
 public:
  explicit ACModel(const ACModelConfig& cfg);

  struct Output {
    Tensor h;          // [B, T*HW, D]  raw encoder features
    Tensor h_norm;     // [B, T*HW, D]  layer-normed (normalize_reps=True)
    Tensor pred;       // [B, (T-1)*HW, D]
    Tensor pred_norm;  // [B, (T-1)*HW, D]
    Tensor loss;       // [1] teacher-forcing L1
  };

  // clip:    [B, 3, T, H, W]  (T frames, encoded one frame at a time)
  // actions: [B, T-1, 7]
  // states:  [B, T-1, 7]      (states fed to the predictor = original states[:-1])
  // Activation sink names: encoder tag "enc", predictor tag "ac".
  Output forward(const Tensor& clip, const Tensor& actions, const Tensor& states,
                 const std::optional<Tensor>& extrinsics = std::nullopt,
                 const TensorCallback& cb = nullptr) const;

  // clip -> [B, T*HW, D] raw per-frame encoder features (no layer norm).
  Tensor encode_frames(const Tensor& clip, const TensorCallback& cb = nullptr,
                       const std::string& tag = "enc") const;

  void load(const WeightLoader& wl, const Runtime& rt,
            const std::string& encoder_prefix = "encoder",
            const std::string& predictor_prefix = "predictor");

  const ACModelConfig& config() const { return cfg_; }

 private:
  ACModelConfig cfg_;
  Encoder encoder_;
  ACPredictor predictor_;
};

}  // namespace vjepa2
