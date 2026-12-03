#pragma once
// Video decoding + V-JEPA preprocessing (requires OpenCV at build time).
#include "vjepa2/common.h"

namespace vjepa2 {

bool video_backend_available();

// Decode the first `frames` frames of `path`, resize to res x res (bilinear),
// apply V-JEPA normalization ((px - 255*mean) / (255*std), ImageNet mean/std)
// and return [3, T, res, res] float32.
Tensor load_video_clip(const std::string& path, int64_t frames, int64_t res);

}  // namespace vjepa2
