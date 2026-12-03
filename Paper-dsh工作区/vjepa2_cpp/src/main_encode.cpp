#include <cstdio>
#include <cstring>
#include <fstream>
#include <map>
#include <string>

#include "vjepa2/common.h"
#include "vjepa2/golden.h"
#include "vjepa2/io/video.h"
#include "vjepa2/model/encoder.h"
#include "vjepa2/weight_loader.h"

using namespace vjepa2;

namespace {

std::string derive_json_path(const std::string& bin_path) {
  const std::string suffix = ".bin";
  if (bin_path.size() > suffix.size() &&
      bin_path.compare(bin_path.size() - suffix.size(), suffix.size(), suffix) == 0) {
    return bin_path.substr(0, bin_path.size() - suffix.size()) + ".json";
  }
  return bin_path + ".json";
}

std::string build_argv(int argc, char** argv) {
  std::string out;
  for (int i = 0; i < argc; ++i) {
    if (i) out += " ";
    out += argv[i];
  }
  return out;
}

}  // namespace

int main(int argc, char** argv) {
  try {
    Args args = Args::parse(argc, argv);
    if (args.has("help")) {
      std::printf(
          "usage: vjepa2_encode --weights W.bin [--prefix target_encoder]\n"
          "         (--inputs-from GOLDEN_DIR | --input clip.bin --input-shape 1,3,16,256,256 |\n"
          "          --video test.mp4 --frames 16 --res 256)\n"
          "         [--dtype fp32|bf16] [--device cpu|cuda] [--dump DIR] [--compare GOLDEN_DIR]\n"
          "         [--dump-layers] [--atol X] [--min-cos X] [--parity-json FILE]\n");
      return 0;
    }
    Runtime rt;
    rt.dtype = parse_dtype(args.get("dtype", "fp32"));
    rt.device = parse_device(args.get("device", "cpu"));
    if (rt.is_cuda() && !torch::cuda::is_available()) die("CUDA requested but not available");

    const std::string weights_bin = args.get("weights");
    if (weights_bin.empty()) die("missing --weights");
    const std::string weights_json = args.get("weights-json", derive_json_path(weights_bin));
    WeightLoader loader = WeightLoader::load(weights_bin, weights_json);

    if (!loader.meta().has("encoder")) die("weight manifest has no meta.encoder section");
    EncoderConfig cfg = EncoderConfig::from_json(loader.config_section("encoder"));
    Encoder encoder(cfg);

    std::string prefix = args.get("prefix", loader.kind() == "pretrain" ? "target_encoder"
                                                                       : "encoder");
    if (prefix == "none") prefix = "";
    encoder.load(loader, prefix, rt);
    loader.report_unused(prefix, false);

    // ---- golden set (optional) --------------------------------------------
    GoldenSet golden;
    const bool has_compare = args.has("compare");
    if (has_compare) golden = GoldenSet::load(args.get("compare"));

    // ---- inputs -----------------------------------------------------------
    Tensor clip;
    std::optional<Tensor> mask_ids;
    if (args.has("inputs-from")) {
      GoldenSet inputs = GoldenSet::load(args.get("inputs-from"));
      clip = inputs.input("clip").to(rt.device, rt.dtype);
      if (inputs.has_input("mask_ctx")) {
        mask_ids = inputs.input("mask_ctx").to(rt.device).to(torch::kLong);
      }
    } else if (args.has("video")) {
      if (!video_backend_available()) die("OpenCV video backend not compiled in");
      int64_t frames = args.get_int("frames", 16);
      int64_t res = args.get_int("res", 256);
      Tensor c = load_video_clip(args.get("video"), frames, res);  // [3,T,res,res]
      clip = c.unsqueeze(0).to(rt.device, rt.dtype);
    } else if (args.has("input")) {
      std::vector<int64_t> shape = args.get_shape("input-shape", true);
      clip = read_raw_f32(args.get("input"), shape).to(rt.device, rt.dtype);
    } else {
      die("no input: pass --inputs-from, --input or --video");
    }

    bool want_layers = args.has("dump-layers");
    if (has_compare && !want_layers) {
      for (const auto& e : golden.outputs()) {
        if (e.name.find(".block.") != std::string::npos ||
            e.name.find(".patch_embed") != std::string::npos) {
          want_layers = true;
          break;
        }
      }
    }

    std::map<std::string, Tensor> produced;
    TensorCallback cb;
    if (want_layers) {
      cb = [&](const std::string& name, const Tensor& t) {
        produced[name] = t.detach().to(torch::kCPU, torch::kFloat32);
      };
    }
    Tensor out = encoder.forward(clip, mask_ids, cb, "tr");
    produced["out"] = out.detach().to(torch::kCPU, torch::kFloat32);

    std::printf("[vjepa2_encode] clip=%s out=%s dtype=%s device=%s\n", shape_str(clip).c_str(),
                shape_str(out).c_str(), dtype_name(rt.dtype).c_str(),
                rt.device.is_cuda() ? "cuda" : "cpu");

    if (args.has("dump")) {
      Json meta;
      meta.set("kind", Json("encode"));
      meta.set("weights", Json(weights_bin));
      meta.set("dtype", Json(dtype_name(rt.dtype)));
      meta.set("config", cfg.to_json());
      meta.set("argv", Json(build_argv(argc, argv)));
      GoldenDumper dumper(args.get("dump"), meta);
      for (const auto& kv : produced) dumper.add(kv.first, kv.second);
      dumper.save();
    }

    int code = 0;
    if (has_compare) {
      double atol = args.get_double("atol", rt.is_bf16() ? 1e-2 : 1e-5);
      double min_cos = args.get_double("min-cos", rt.is_bf16() ? 0.999 : 0.99999);
      ParityReport report(atol, min_cos);
      std::map<std::string, Tensor> compared;
      for (const auto& e : golden.outputs()) {
        auto it = produced.find(e.name);
        if (it != produced.end()) compared[e.name] = it->second;
      }
      code = compare_against_golden(golden, compared, atol, min_cos);
      if (args.has("parity-json")) {
        // re-run report for JSON export
        ParityReport rep(atol, min_cos);
        for (const auto& e : golden.outputs()) {
          auto it = produced.find(e.name);
          if (it == produced.end()) {
            rep.add_missing(e.name);
          } else {
            rep.add(e.name, it->second, golden.output(e.name));
          }
        }
        std::ofstream f(args.get("parity-json"));
        if (f) f << rep.to_json();
      }
    }
    return code;
  } catch (const std::exception& e) {
    std::fprintf(stderr, "[vjepa2_encode] fatal: %s\n", e.what());
    return 1;
  }
}
