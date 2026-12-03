// Video decoding + V-JEPA 2 AC preprocessing (optional OpenCV backend).
// Matches app/vjepa_droid/transforms.py for fixed parameters:
//   decode -> resize to (res, res) bilinear -> RGB -> (px - 255*mean)/(255*std)
// with ImageNet mean/std and output layout [3, T, res, res].
#include "vjepa2/io/video.h"

#include <cstdio>
#include <cstring>
#include <vector>

#ifdef VJEPA2_HAVE_OPENCV
#include <opencv2/core.hpp>
#include <opencv2/imgproc.hpp>
#include <opencv2/videoio.hpp>
#endif

namespace vjepa2 {

namespace {
constexpr float kMean[3] = {0.485f, 0.456f, 0.406f};
constexpr float kStd[3] = {0.229f, 0.224f, 0.225f};
}  // namespace

bool video_backend_available() {
#ifdef VJEPA2_HAVE_OPENCV
  return true;
#else
  return false;
#endif
}

Tensor load_video_clip(const std::string& path, int64_t frames, int64_t res) {
  if (frames <= 0) die("load_video_clip: --frames must be positive");
  if (res <= 0) die("load_video_clip: --res must be positive");
#ifdef VJEPA2_HAVE_OPENCV
  cv::VideoCapture cap(path);
  if (!cap.isOpened()) die("cannot open video: " + path);

  Tensor clip = torch::empty({3, frames, res, res}, torch::TensorOptions().dtype(torch::kFloat32));
  float* out = clip.data_ptr<float>();
  const int64_t plane = res * res;
  cv::Mat frame_bgr, frame_rgb, frame_resized;
  int64_t got = 0;
  while (got < frames) {
    if (!cap.read(frame_bgr) || frame_bgr.empty()) break;
    if (frame_bgr.cols != res || frame_bgr.rows != res) {
      cv::resize(frame_bgr, frame_resized, cv::Size(static_cast<int>(res), static_cast<int>(res)),
                 0.0, 0.0, cv::INTER_LINEAR);
    } else {
      frame_resized = frame_bgr;
    }
    cv::cvtColor(frame_resized, frame_rgb, cv::COLOR_BGR2RGB);
    const unsigned char* px = frame_rgb.ptr<unsigned char>(0);
    for (int64_t c = 0; c < 3; ++c) {
      const float mean = 255.0f * kMean[c];
      const float std = 255.0f * kStd[c];
      float* dst = out + c * frames * plane + got * plane;
      for (int64_t i = 0; i < plane; ++i) {
        dst[i] = (static_cast<float>(px[i * 3 + c]) - mean) / std;
      }
    }
    ++got;
  }
  cap.release();
  if (got == 0) die("no frames decoded from video: " + path);
  if (got < frames) {
    // Pad by repeating the last decoded frame, so the clip shape stays [3,T,res,res].
    std::fprintf(stderr, "[vjepa2] warning: video %s only has %lld frame(s), repeating last\n",
                 path.c_str(), static_cast<long long>(got));
    for (; got < frames; ++got) {
      for (int64_t c = 0; c < 3; ++c) {
        const float* src = out + c * frames * plane + (got - 1) * plane;
        float* dst = out + c * frames * plane + got * plane;
        std::memcpy(dst, src, static_cast<size_t>(plane) * sizeof(float));
      }
    }
  }
  return clip;
#else
  (void)path;
  (void)frames;
  (void)res;
  die("video decoding is not available (this build has no OpenCV)");
#endif
}

}  // namespace vjepa2
