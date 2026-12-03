// vjepa2_ac — V-JEPA 2-AC (action-conditioned) inference CLI.
//
// Usage (docs/SPEC.md section 4):
//   vjepa2_ac --ckpt W.bin --inputs-from GOLDEN_DIR
//              | --traj samples.npz --frames 8
//              | --input clip.bin --input-shape 1,3,8,256,256 --actions a.bin --states s.bin
//              [--dtype fp32|bf16] [--device cpu|cuda]
//              [--dump DIR] [--compare GOLDEN_DIR] [--dump-layers]
//              [--teacher-forcing-loss 1] [--atol X] [--min-cos X] [--parity-json FILE]
#include <cmath>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <map>
#include <optional>
#include <string>
#include <vector>

#include "vjepa2/common.h"
#include "vjepa2/golden.h"
#include "vjepa2/io/npz.h"
#include "vjepa2/io/video.h"
#include "vjepa2/model/ac_model.h"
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

std::string join_path(const std::string& dir, const std::string& file) {
  if (!dir.empty() && dir.back() == '/') return dir + file;
  return dir + "/" + file;
}

// ---------------------------------------------------------------------------
// poses_to_diff — SciPy Rotation.from_euler("xyz", degrees=False) equivalent.
// Mirrors app/vjepa_droid/droid.py::DROIDVideoDataset.poses_to_diffs (and the
// numpy-only implementation in tools/prepare_samples.py):
//   R = Rz(c) @ Ry(b) @ Rx(a)      (R = euler_xyz_to_matrix(a,b,c))
//   dR = R_end @ R_start^T
//   dtheta = as_euler("xyz")(dR)
// ---------------------------------------------------------------------------
struct Mat3 {
  double m[3][3];
};

Mat3 euler_xyz_to_matrix(double a, double b, double c) {
  const double ca = std::cos(a), sa = std::sin(a);
  const double cb = std::cos(b), sb = std::sin(b);
  const double cc = std::cos(c), sc = std::sin(c);
  Mat3 R;
  R.m[0][0] = cc * cb;
  R.m[0][1] = cc * sb * sa - sc * ca;
  R.m[0][2] = cc * sb * ca + sc * sa;
  R.m[1][0] = sc * cb;
  R.m[1][1] = sc * sb * sa + cc * ca;
  R.m[1][2] = sc * sb * ca - cc * sa;
  R.m[2][0] = -sb;
  R.m[2][1] = cb * sa;
  R.m[2][2] = cb * ca;
  return R;
}

void matrix_to_euler_xyz(const Mat3& R, double out[3]) {
  const double cb = std::hypot(R.m[0][0], R.m[1][0]);
  out[1] = std::atan2(-R.m[2][0], cb);  // pitch
  if (cb > 1e-8) {
    out[0] = std::atan2(R.m[2][1], R.m[2][2]);  // roll
    out[2] = std::atan2(R.m[1][0], R.m[0][0]);  // yaw
  } else {  // gimbal lock: roll is arbitrary, SciPy/the reference use 0
    out[0] = 0.0;
    out[2] = std::atan2(-R.m[0][1], R.m[1][1]);
  }
}

// states [B,T,7] float32 -> actions [B,T-1,7] float32.
Tensor poses_to_diffs(const Tensor& states) {
  TORCH_CHECK(states.dim() == 3 && states.size(2) == 7,
              "poses_to_diffs expects states [B,T,7], got ", shape_str(states));
  Tensor s = states.to(torch::kCPU, torch::kFloat32).contiguous();
  const int64_t B = s.size(0);
  const int64_t T = s.size(1);
  const int64_t Td = T > 0 ? T - 1 : 0;
  Tensor out = torch::empty({B, Td, 7}, torch::TensorOptions().dtype(torch::kFloat32));
  const float* src = s.data_ptr<float>();
  float* dst = out.data_ptr<float>();
  for (int64_t b = 0; b < B; ++b) {
    for (int64_t t = 0; t < Td; ++t) {
      const float* start = src + ((b * T) + t) * 7;
      const float* end = start + 7;
      float* o = dst + ((b * Td) + t) * 7;
      // Reference subtracts in float32 and then promotes to float64; keep that.
      for (int i = 0; i < 3; ++i) o[i] = end[i] - start[i];
      const Mat3 Rs = euler_xyz_to_matrix(start[3], start[4], start[5]);
      const Mat3 Re = euler_xyz_to_matrix(end[3], end[4], end[5]);
      Mat3 dR;
      for (int i = 0; i < 3; ++i) {
        for (int j = 0; j < 3; ++j) {
          dR.m[i][j] = Re.m[i][0] * Rs.m[j][0] + Re.m[i][1] * Rs.m[j][1] +
                       Re.m[i][2] * Rs.m[j][2];  // Re @ Rs^T
        }
      }
      double theta[3];
      matrix_to_euler_xyz(dR, theta);
      for (int i = 0; i < 3; ++i) o[3 + i] = static_cast<float>(theta[i]);
      o[6] = end[6] - start[6];
    }
  }
  return out;
}

// uint8 [B,T,H,W,C] frames -> normalized [B,3,T,H,W] float32 (SPEC section 9).
Tensor preprocess_frames(const Tensor& frames) {
  TORCH_CHECK(frames.dim() == 5 && frames.size(4) == 3,
              "preprocess_frames expects [B,T,H,W,3], got ", shape_str(frames));
  Tensor x = frames.to(torch::kCPU, torch::kFloat32);
  const float mean[3] = {0.485f * 255.0f, 0.456f * 255.0f, 0.406f * 255.0f};
  const float std[3] = {0.229f * 255.0f, 0.224f * 255.0f, 0.225f * 255.0f};
  auto opts = torch::TensorOptions().dtype(torch::kFloat32);
  Tensor mean_t = torch::tensor({mean[0], mean[1], mean[2]}, opts).view({1, 1, 1, 1, 3});
  Tensor std_t = torch::tensor({std[0], std[1], std[2]}, opts).view({1, 1, 1, 1, 3});
  Tensor y = (x - mean_t) / std_t;  // [B,T,H,W,C]
  return y.permute({0, 4, 1, 2, 3}).contiguous();  // [B,3,T,H,W]
}

// Deterministic tiling rule used by the AC goldens: frame t -> source frame t % T_real.
Tensor tile_indices(int64_t frames, int64_t t_real) {
  if (t_real <= 0) die("cannot tile a trajectory with 0 frames");
  return torch::arange(frames, torch::TensorOptions().dtype(torch::kLong)) % t_real;
}

struct Inputs {
  Tensor clip;    // [B,3,T,H,W]
  Tensor actions; // [B,T-1,7]
  Tensor states;  // [B,T-1,7]
  std::optional<Tensor> extrinsics;  // [B,T-1,6]
  std::string source;
};

Tensor read_input_tensor(const std::string& path, int64_t offset,
                         const std::vector<int64_t>& shape, const std::string& dtype) {
  int64_t itemsize = 0;
  torch::Dtype dt = torch::kFloat32;
  if (dtype == "float32") {
    itemsize = 4;
    dt = torch::kFloat32;
  } else if (dtype == "int32") {
    itemsize = 4;
    dt = torch::kInt32;
  } else if (dtype == "int64") {
    itemsize = 8;
    dt = torch::kInt64;
  } else if (dtype == "uint8") {
    itemsize = 1;
    dt = torch::kUInt8;
  } else {
    die("inputs: unsupported dtype '" + dtype + "' for " + path);
  }
  int64_t numel = 1;
  for (int64_t s : shape) numel *= s;
  std::ifstream f(path, std::ios::binary | std::ios::ate);
  if (!f) die("cannot open inputs file: " + path);
  const int64_t size = static_cast<int64_t>(f.tellg());
  if (offset < 0 || offset + numel * itemsize > size) {
    die("inputs file " + path + " is too small for offset " + std::to_string(offset) +
        " + " + std::to_string(numel * itemsize) + " bytes");
  }
  f.seekg(offset);
  std::vector<char> raw(static_cast<size_t>(numel * itemsize));
  f.read(raw.data(), static_cast<std::streamsize>(raw.size()));
  if (!f) die("short read in inputs file " + path);
  return torch::from_blob(raw.data(), shape, torch::TensorOptions().dtype(dt)).clone();
}

// Reads a golden-style inputs.json/inputs.bin pair. Only the inputs are required
// (docs/SPEC.md section 3: `--inputs-from` reads the inputs, index.json is the
// *outputs* manifest and may be absent, e.g. for a `--dump-inputs` directory).
std::map<std::string, Tensor> read_inputs_dir(const std::string& dir) {
  const std::string json_path = join_path(dir, "inputs.json");
  std::ifstream probe(json_path);
  if (!probe.good()) die("cannot open " + json_path + " (--inputs-from needs inputs.json/inputs.bin)");
  probe.close();
  Json root;
  try {
    root = Json::parse_file(json_path);
  } catch (const std::exception& e) {
    die("failed to read " + json_path + ": " + e.what());
  }
  if (!root.has("tensors")) die("inputs.json has no 'tensors' object: " + json_path);
  std::map<std::string, Tensor> out;
  for (const auto& kv : root.at("tensors").object) {
    const Json& spec = kv.second;
    const std::string file = spec.has("file") ? spec.at("file").as_string() : "inputs.bin";
    const int64_t offset = spec.has("offset") ? spec.at("offset").as_int() : 0;
    if (!spec.has("shape")) die("inputs.json entry '" + kv.first + "' has no shape");
    const std::vector<int64_t> shape = spec.at("shape").as_int_array();
    const std::string dtype = spec.has("dtype") ? spec.at("dtype").as_string() : "float32";
    out[kv.first] = read_input_tensor(join_path(dir, file), offset, shape, dtype);
  }
  return out;
}

Inputs inputs_from_golden(const std::string& dir) {
  std::map<std::string, Tensor> arrays = read_inputs_dir(dir);
  auto need = [&](const std::string& name) -> Tensor {
    auto it = arrays.find(name);
    if (it == arrays.end()) die("golden inputs in " + dir + " have no '" + name + "' tensor");
    return it->second.to(torch::kFloat32);
  };
  Inputs in;
  in.clip = need("clip");
  in.actions = need("actions");
  in.states = need("states");
  if (arrays.count("extrinsics")) in.extrinsics = arrays["extrinsics"].to(torch::kFloat32);
  in.source = "golden:" + dir;
  return in;
}

Inputs inputs_from_traj(const std::string& npz_path, int64_t frames) {
  NpzData npz = load_npz(npz_path);
  if (!npz.has("observations")) die("npz " + npz_path + " has no 'observations' array");
  if (!npz.has("states")) die("npz " + npz_path + " has no 'states' array");
  Tensor obs = npz.at("observations");
  Tensor states = npz.at("states");
  if (obs.dim() == 4) obs = obs.unsqueeze(0);
  if (states.dim() == 2) states = states.unsqueeze(0);
  if (obs.dim() != 5 || obs.size(4) != 3) {
    die("npz observations must be [T,H,W,3] or [B,T,H,W,3], got " + shape_str(obs));
  }
  if (states.dim() != 3 || states.size(2) != 7) {
    die("npz states must be [T,7] or [B,T,7], got " + shape_str(states));
  }
  const int64_t B = obs.size(0);
  const int64_t t_real = obs.size(1);
  if (states.size(0) != B) die("npz observations/states batch mismatch");
  if (states.size(1) != t_real) {
    die("npz observations/states frame count mismatch (" + std::to_string(t_real) + " vs " +
        std::to_string(states.size(1)) + ")");
  }
  if (frames < 2) die("--frames must be >= 2 for AC teacher forcing, got " + std::to_string(frames));

  Tensor idx = tile_indices(frames, t_real);
  Tensor frames_sel = obs.index_select(1, idx);      // [B,frames,H,W,3]
  Tensor states_sel = states.index_select(1, idx);   // [B,frames,7]

  Inputs in;
  in.clip = preprocess_frames(frames_sel);
  in.actions = poses_to_diffs(states_sel);
  in.states = states_sel.slice(1, 0, frames - 1);
  in.source = "npz:" + npz_path;
  return in;
}

Inputs inputs_from_raw(const Args& args) {
  std::vector<int64_t> shape = args.get_shape("input-shape", true);
  if (shape.size() != 5) die("--input-shape must be 5-D (B,3,T,H,W), got " + shape_str(shape));
  if (shape[1] != 3) die("--input-shape must have 3 channels");
  if (shape[2] < 2) die("--input-shape T must be >= 2");
  if (args.get("actions").empty()) die("raw --input mode requires --actions a.bin");
  if (args.get("states").empty()) die("raw --input mode requires --states s.bin");
  Inputs in;
  in.clip = read_raw_f32(args.get("input"), shape);
  const int64_t B = shape[0];
  const int64_t Td = shape[2] - 1;
  in.actions = read_raw_f32(args.get("actions"), {B, Td, 7});
  in.states = read_raw_f32(args.get("states"), {B, Td, 7});
  in.source = "raw:" + args.get("input");
  return in;
}

void dump_inputs(const std::string& dir, const Inputs& in) {
  std::filesystem::create_directories(dir);
  const std::string bin_path = join_path(dir, "inputs.bin");
  std::ofstream f(bin_path, std::ios::binary);
  if (!f) die("cannot write " + bin_path);
  Json tensors = Json::object_of({});
  std::map<std::string, Tensor> named;
  named["clip"] = in.clip;
  named["actions"] = in.actions;
  named["states"] = in.states;
  if (in.extrinsics.has_value()) named["extrinsics"] = *in.extrinsics;
  int64_t offset = 0;
  for (const auto& kv : named) {
    Tensor t = kv.second.detach().to(torch::kCPU, torch::kFloat32).contiguous();
    f.write(reinterpret_cast<const char*>(t.data_ptr<float>()), t.numel() * 4);
    if (!f) die("short write to " + bin_path);
    Json spec;
    std::vector<Json> shape;
    for (int64_t v : t.sizes()) shape.push_back(Json(v));
    spec.set("file", Json("inputs.bin"));
    spec.set("offset", Json(offset));
    spec.set("shape", Json::array_of(shape));
    spec.set("dtype", Json("float32"));
    tensors.set(kv.first, spec);
    offset += t.numel() * 4;
  }
  Json root;
  root.set("format", Json("vjepa2-inputs-v1"));
  root.set("tensors", tensors);
  std::ofstream jf(join_path(dir, "inputs.json"));
  if (!jf) die("cannot write " + join_path(dir, "inputs.json"));
  jf << root.dump(1) << "\n";
  std::printf("[vjepa2_ac] wrote inputs (%s) to %s\n", in.source.c_str(), dir.c_str());
}

const char* kHelp =
    "usage: vjepa2_ac --ckpt W.bin\n"
    "         (--inputs-from GOLDEN_DIR\n"
    "          | --traj samples.npz --frames 8\n"
    "          | --input clip.bin --input-shape 1,3,8,256,256 --actions a.bin --states s.bin)\n"
    "         [--dtype fp32|bf16] [--device cpu|cuda]\n"
    "         [--dump DIR] [--compare GOLDEN_DIR] [--dump-layers]\n"
    "         [--teacher-forcing-loss 1] [--atol X] [--min-cos X]\n"
    "         [--dump-inputs DIR] [--parity-json FILE]\n"
    "\n"
    "Outputs: h, h_norm, pred, pred_norm, loss_l1, pred_next (+ enc.*/ac.* with --dump-layers).\n"
    "Exit codes: 0 pass, 1 runtime error, 2 parity mismatch.\n";

}  // namespace

int main(int argc, char** argv) {
  try {
    Args args = Args::parse(argc, argv);
    if (args.has("help")) {
      std::fputs(kHelp, stdout);
      return 0;
    }

    Runtime rt;
    rt.dtype = parse_dtype(args.get("dtype", "fp32"));
    rt.device = parse_device(args.get("device", "cpu"));
    if (rt.is_cuda() && !torch::cuda::is_available()) die("CUDA requested but not available");

    std::string weights_bin = args.get("ckpt");
    if (weights_bin.empty()) weights_bin = args.get("weights");
    if (weights_bin.empty()) die("missing --ckpt W.bin");
    const std::string weights_json = args.get("weights-json", derive_json_path(weights_bin));
    WeightLoader loader = WeightLoader::load(weights_bin, weights_json);
    const std::string kind = loader.kind();
    if (!kind.empty() && kind != "ac") {
      die("--ckpt " + weights_bin + " has meta.kind='" + kind + "', expected 'ac'");
    }
    if (!loader.meta().has("encoder") || !loader.meta().has("predictor")) {
      die("weight manifest meta is missing 'encoder'/'predictor' sections (needs an AC checkpoint)");
    }

    ACModelConfig cfg = ACModelConfig::from_json(loader.meta());
    ACModel model(cfg);
    model.load(loader, rt, "encoder", "predictor");
    loader.report_unused("encoder", false);
    loader.report_unused("predictor", false);

    // ---- golden set (drives --compare and the layer-name auto-detection) ----
    GoldenSet golden;
    const bool has_compare = args.has("compare");
    bool has_ac_layer_names = false;
    bool has_enc_layer_names = false;
    if (has_compare) {
      golden = GoldenSet::load(args.get("compare"));
      for (const auto& e : golden.outputs()) {
        if (e.name.rfind("ac.", 0) == 0) has_ac_layer_names = true;
        if (e.name.rfind("enc.", 0) == 0) has_enc_layer_names = true;
      }
    }
    const bool dump_layers_flag = args.has("dump-layers");
    const bool want_ac_layers = has_ac_layer_names || dump_layers_flag;
    const bool want_enc_layers =
        has_enc_layer_names || (dump_layers_flag && !has_compare);

    // ---- inputs ------------------------------------------------------------
    Inputs in;
    if (args.has("inputs-from")) {
      in = inputs_from_golden(args.get("inputs-from"));
    } else if (args.has("traj")) {
      const int64_t frames = args.get_int("frames", 8);
      in = inputs_from_traj(args.get("traj"), frames);
    } else if (args.has("input")) {
      in = inputs_from_raw(args);
    } else {
      die("no input: pass --inputs-from, --traj or --input");
    }

    Tensor clip = in.clip.to(rt.device, rt.dtype);
    Tensor actions = in.actions.to(rt.device, rt.dtype);
    Tensor states = in.states.to(rt.device, rt.dtype);
    std::optional<Tensor> extrinsics;
    if (cfg.predictor.use_extrinsics) {
      if (!in.extrinsics.has_value()) {
        die("checkpoint uses extrinsics but no 'extrinsics' input was provided");
      }
      extrinsics = in.extrinsics->to(rt.device, rt.dtype);
    }

    TORCH_CHECK(clip.dim() == 5 && clip.size(1) == 3,
                "clip must be [B,3,T,H,W], got ", shape_str(clip));
    const int64_t T = clip.size(2);
    const int64_t H = clip.size(3);
    const int64_t W = clip.size(4);
    TORCH_CHECK(actions.dim() == 3 && actions.size(0) == clip.size(0) &&
                    actions.size(1) == T - 1 && actions.size(2) == 7,
                "actions must be [B,T-1,7], got ", shape_str(actions));
    TORCH_CHECK(states.dim() == 3 && states.size(0) == clip.size(0) &&
                    states.size(1) == T - 1 && states.size(2) == 7,
                "states must be [B,T-1,7], got ", shape_str(states));
    const int64_t HW = (H / cfg.encoder.patch_size) * (W / cfg.encoder.patch_size);

    // ---- forward -----------------------------------------------------------
    const bool compute_loss = args.get_int("teacher-forcing-loss", 1) != 0;
    std::map<std::string, Tensor> produced;
    std::map<std::string, Tensor> layer_map;
    TensorCallback cb;
    if (want_ac_layers || want_enc_layers) {
      cb = [&](const std::string& name, const Tensor& t) {
        const bool is_ac = name.rfind("ac.", 0) == 0;
        const bool is_enc = name.rfind("enc.", 0) == 0;
        if (is_ac && !want_ac_layers) return;
        if (is_enc && !want_enc_layers) return;
        layer_map[name] = t.detach().to(torch::kCPU, torch::kFloat32);
      };
    }

    ACModel::Output out = model.forward(clip, actions, states, extrinsics, cb);
    produced["h"] = out.h.detach().to(torch::kCPU, torch::kFloat32);
    produced["h_norm"] = out.h_norm.detach().to(torch::kCPU, torch::kFloat32);
    produced["pred"] = out.pred.detach().to(torch::kCPU, torch::kFloat32);
    produced["pred_norm"] = out.pred_norm.detach().to(torch::kCPU, torch::kFloat32);
    if (compute_loss) {
      produced["loss_l1"] = out.loss.detach().to(torch::kCPU, torch::kFloat32);
    } else {
      std::printf("[vjepa2_ac] note: --teacher-forcing-loss 0 -> loss_l1 is not emitted\n");
    }
    if (out.pred.size(1) > 0) {
      produced["pred_next"] = out.pred.slice(1, 0, HW).detach().to(torch::kCPU, torch::kFloat32);
    }
    for (const auto& kv : layer_map) produced[kv.first] = kv.second;

    std::printf(
        "[vjepa2_ac] source=%s clip=%s actions=%s states=%s\n"
        "             h=%s pred=%s loss_l1=%s dtype=%s device=%s\n",
        in.source.c_str(), shape_str(clip).c_str(), shape_str(actions).c_str(),
        shape_str(states).c_str(), shape_str(produced["h"]).c_str(),
        shape_str(produced["pred"]).c_str(),
        compute_loss ? std::to_string(produced["loss_l1"][0].item<float>()).c_str() : "n/a",
        dtype_name(rt.dtype).c_str(), rt.device.is_cuda() ? "cuda" : "cpu");
    if (want_ac_layers || want_enc_layers) {
      std::printf("[vjepa2_ac] layer dumps: %zu tensor(s)\n", layer_map.size());
    }

    // ---- dump --------------------------------------------------------------
    if (args.has("dump")) {
      Json meta;
      meta.set("kind", Json("ac"));
      meta.set("weights", Json(weights_bin));
      meta.set("dtype", Json(dtype_name(rt.dtype)));
      meta.set("config", cfg.to_json());
      meta.set("argv", Json(build_argv(argc, argv)));
      GoldenDumper dumper(args.get("dump"), meta);
      for (const auto& kv : produced) dumper.add(kv.first, kv.second);
      dumper.save();
    }
    if (args.has("dump-inputs")) dump_inputs(args.get("dump-inputs"), in);

    // ---- compare -----------------------------------------------------------
    int code = 0;
    if (has_compare) {
      const double atol = args.get_double("atol", rt.is_bf16() ? 1e-2 : 1e-5);
      const double min_cos = args.get_double("min-cos", rt.is_bf16() ? 0.999 : 0.99999);
      std::map<std::string, Tensor> compared;
      for (const auto& e : golden.outputs()) {
        auto it = produced.find(e.name);
        if (it != produced.end()) compared[e.name] = it->second;
      }
      code = compare_against_golden(golden, compared, atol, min_cos);
      if (args.has("parity-json")) {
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
    std::fprintf(stderr, "[vjepa2_ac] fatal: %s\n", e.what());
    return 1;
  }
}
