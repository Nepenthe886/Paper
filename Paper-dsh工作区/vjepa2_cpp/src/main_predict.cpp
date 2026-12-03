// vjepa2_predict -- V-JEPA 2 pretraining predictor (mask-token, RoPE) forward.
//
//   vjepa2_predict --weights W.bin [--weights-json J] [--prefix P]
//                  (--inputs-from GOLDEN_DIR |
//                   --input x_ctx.bin --input-shape B,N,D
//                   --mask-ctx mask_ctx.bin --mask-ctx-shape B,N
//                   --mask-tgt mask_tgt.bin --mask-tgt-shape B,K [--mask-index 1])
//                  [--dtype fp32|bf16] [--device cpu|cuda]
//                  [--dump DIR] [--compare GOLDEN_DIR] [--dump-layers]
//                  [--atol X] [--min-cos X] [--parity-json FILE]
#include <cstdio>
#include <cstring>
#include <fstream>
#include <map>
#include <string>

#include "vjepa2/common.h"
#include "vjepa2/golden.h"
#include "vjepa2/model/predictor.h"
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

// Resolve the prefix that `Predictor::load` should use.  SPEC section 4 describes
// the default as `meta.kind == "pretrain" ? "target_encoder" : ""`, but the
// predictor module of a pretraining checkpoint lives under the `predictor.`
// top-level prefix (the `target_encoder.` prefix is the context encoder, whose
// features are passed in as `x_ctx`).  Accept the requested prefix when it really
// contains the predictor, otherwise fall back to the known layouts.
std::string resolve_predictor_prefix(const WeightLoader& wl, const std::string& requested) {
  auto probes = [&](const std::string& p) { return wl.has(key_join(p, "predictor_embed.weight")); };
  if (requested != "none" && !requested.empty() && probes(requested)) return requested;
  for (const char* cand : {"predictor", "target_encoder.predictor", "encoder.predictor", ""}) {
    if (probes(cand)) {
      if (cand != requested && requested != "none" && !requested.empty()) {
        std::fprintf(stderr,
                     "[vjepa2_predict] note: prefix '%s' has no predictor weights; using '%s'\n",
                     requested.c_str(), std::string(cand).c_str());
      }
      return cand;
    }
  }
  die("no predictor weights found in weight manifest (tried prefix '" + requested +
      "', 'predictor', 'target_encoder.predictor', 'encoder.predictor', and the root)");
}

}  // namespace

int main(int argc, char** argv) {
  try {
    Args args = Args::parse(argc, argv);
    if (args.has("help")) {
      std::printf(
          "usage: vjepa2_predict --weights W.bin [--weights-json J] [--prefix P]\n"
          "         (--inputs-from GOLDEN_DIR |\n"
          "          --input x_ctx.bin --input-shape B,N,D\n"
          "          --mask-ctx mask_ctx.bin --mask-ctx-shape B,N\n"
          "          --mask-tgt mask_tgt.bin --mask-tgt-shape B,K [--mask-index 1])\n"
          "         [--dtype fp32|bf16] [--device cpu|cuda] [--dump DIR]\n"
          "         [--compare GOLDEN_DIR] [--dump-layers] [--atol X] [--min-cos X]\n"
          "         [--parity-json FILE]\n"
          "\n"
          "  --weights         weight bundle (.json manifest path derived automatically)\n"
          "  --inputs-from     read x_ctx/mask_ctx/mask_tgt/mask_index (+ clip, ignored)\n"
          "                    from a golden set (strict parity mode)\n"
          "  --prefix          predictor module prefix (default: kind==pretrain ?\n"
          "                    target_encoder : ''; resolves to 'predictor' automatically)\n"
          "  --mask-index      learnable mask-token index (default 1, modulo num_mask_tokens);\n"
          "                    overrides the mask_index stored in golden inputs\n"
          "  --dump-layers     also dump pred.predictor_embed / pred.block.NN / pred.norm /\n"
          "                    pred.proj (auto-enabled when the golden has layer outputs)\n"
          "  exit codes: 0 parity ok, 1 runtime error, 2 parity above threshold\n");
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

    // ---- predictor config + weights ---------------------------------------
    Json predictor_json = loader.config_section("predictor");
    PredictorConfig cfg = PredictorConfig::from_json(predictor_json);
    Predictor predictor(cfg);

    const std::string default_prefix = loader.kind() == "pretrain" ? "target_encoder" : "";
    const std::string prefix = resolve_predictor_prefix(loader, args.get("prefix", default_prefix));
    predictor.load(loader, prefix, rt);
    loader.report_unused(prefix, false);

    // ---- golden set (optional) --------------------------------------------
    GoldenSet golden;
    const bool has_compare = args.has("compare");
    if (has_compare) golden = GoldenSet::load(args.get("compare"));

    // ---- inputs -----------------------------------------------------------
    Tensor x_ctx;
    Tensor mask_ctx;
    Tensor mask_tgt;
    int64_t mask_index = args.get_int("mask-index", 1);

    if (args.has("inputs-from")) {
      GoldenSet inputs = GoldenSet::load(args.get("inputs-from"));
      if (!inputs.has_input("x_ctx")) die("golden inputs have no 'x_ctx' tensor");
      if (!inputs.has_input("mask_ctx")) die("golden inputs have no 'mask_ctx' tensor");
      if (!inputs.has_input("mask_tgt")) die("golden inputs have no 'mask_tgt' tensor");
      x_ctx = inputs.input("x_ctx").to(rt.device, rt.dtype);
      mask_ctx = inputs.input("mask_ctx").to(rt.device).to(torch::kLong);
      mask_tgt = inputs.input("mask_tgt").to(rt.device).to(torch::kLong);
      // An explicit --mask-index overrides the value stored in the golden set.
      if (inputs.has_input("mask_index") && !args.has("mask-index")) {
        mask_index = inputs.input("mask_index").reshape({-1}).slice(0, 0, 1).item<int64_t>();
      }
    } else {
      if (!args.has("input")) {
        die("no input: pass --inputs-from GOLDEN_DIR or --input x_ctx.bin --input-shape B,N,D");
      }
      const std::vector<int64_t> x_shape = args.get_shape("input-shape", true);
      if (x_shape.size() != 3) die("--input-shape must be B,N,D for x_ctx");
      x_ctx = read_raw_f32(args.get("input"), x_shape).to(rt.device, rt.dtype);

      if (!args.has("mask-ctx") || !args.has("mask-tgt")) {
        die("missing --mask-ctx / --mask-tgt (needed in non golden-input mode)");
      }
      const std::vector<int64_t> mctx_shape = args.get_shape("mask-ctx-shape", true);
      const std::vector<int64_t> mtgt_shape = args.get_shape("mask-tgt-shape", true);
      mask_ctx = read_raw_i32(args.get("mask-ctx"), mctx_shape).to(rt.device).to(torch::kLong);
      mask_tgt = read_raw_i32(args.get("mask-tgt"), mtgt_shape).to(rt.device).to(torch::kLong);
    }

    // ---- layer dumping ----------------------------------------------------
    bool want_layers = args.has("dump-layers");
    if (has_compare && !want_layers) {
      // auto-enable layer capture when the golden contains anything besides `out`
      for (const auto& e : golden.outputs()) {
        if (e.name != "out") {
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

    Tensor out = predictor.forward(x_ctx, mask_ctx, mask_tgt, mask_index, cb);
    produced["out"] = out.detach().to(torch::kCPU, torch::kFloat32);

    std::printf("[vjepa2_predict] x_ctx=%s out=%s dtype=%s device=%s prefix='%s' mask_index=%lld\n",
                shape_str(x_ctx).c_str(), shape_str(out).c_str(), dtype_name(rt.dtype).c_str(),
                rt.device.is_cuda() ? "cuda" : "cpu", prefix.c_str(),
                static_cast<long long>(mask_index));

    // ---- dump -------------------------------------------------------------
    if (args.has("dump")) {
      Json meta;
      meta.set("kind", Json("predict"));
      meta.set("weights", Json(weights_bin));
      meta.set("dtype", Json(dtype_name(rt.dtype)));
      meta.set("config", cfg.to_json());
      meta.set("argv", Json(build_argv(argc, argv)));
      GoldenDumper dumper(args.get("dump"), meta);
      for (const auto& kv : produced) dumper.add(kv.first, kv.second);
      dumper.save();
    }

    // ---- parity -----------------------------------------------------------
    int code = 0;
    if (has_compare) {
      const double atol = args.get_double("atol", rt.is_bf16() ? 1e-2 : 1e-5);
      const double min_cos = args.get_double("min-cos", rt.is_bf16() ? 0.999 : 0.99999);
      code = compare_against_golden(golden, produced, atol, min_cos);
      if (args.has("parity-json")) {
        ParityReport rep(atol, min_cos);
        std::set<std::string> golden_names;
        for (const auto& e : golden.outputs()) {
          golden_names.insert(e.name);
          auto it = produced.find(e.name);
          if (it == produced.end()) {
            rep.add_missing(e.name);
          } else {
            rep.add(e.name, it->second, golden.output(e.name));
          }
        }
        for (const auto& kv : produced) {
          if (!golden_names.count(kv.first)) rep.add_extra(kv.first);
        }
        std::ofstream f(args.get("parity-json"));
        if (f) f << rep.to_json();
      }
    }
    return code;
  } catch (const std::exception& e) {
    std::fprintf(stderr, "[vjepa2_predict] fatal: %s\n", e.what());
    return 1;
  }
}
