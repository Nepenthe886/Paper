#include "vjepa2/common.h"

#include <algorithm>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>

namespace vjepa2 {

std::string dtype_name(torch::Dtype dt) {
  if (dt == torch::kFloat32) return "fp32";
  if (dt == torch::kBFloat16) return "bf16";
  if (dt == torch::kFloat16) return "fp16";
  if (dt == torch::kFloat64) return "fp64";
  if (dt == torch::kInt64) return "int64";
  if (dt == torch::kInt32) return "int32";
  return "unknown";
}

torch::Dtype parse_dtype(const std::string& s) {
  if (s == "fp32" || s == "float32" || s == "f32") return torch::kFloat32;
  if (s == "bf16" || s == "bfloat16") return torch::kBFloat16;
  if (s == "fp16" || s == "float16") return torch::kFloat16;
  die("unknown dtype: " + s + " (expected fp32|bf16)");
}

torch::Device parse_device(const std::string& s) {
  if (s.empty() || s == "cpu") return torch::Device(torch::kCPU);
  if (s == "cuda") return torch::Device(torch::kCUDA, 0);
  if (s.rfind("cuda:", 0) == 0) {
    int idx = std::stoi(s.substr(5));
    return torch::Device(torch::kCUDA, idx);
  }
  die("unknown device: " + s + " (expected cpu|cuda|cuda:N)");
}

std::string shape_str(const std::vector<int64_t>& shape) {
  std::ostringstream os;
  os << "[";
  for (size_t i = 0; i < shape.size(); ++i) {
    if (i) os << ",";
    os << shape[i];
  }
  os << "]";
  return os.str();
}

std::string shape_str(const Tensor& t) {
  std::vector<int64_t> s;
  s.reserve(t.dim());
  for (int64_t v : t.sizes()) s.push_back(v);
  return shape_str(s);
}

std::string key_join(const std::string& prefix, const std::string& name) {
  if (prefix.empty()) return name;
  return prefix + "." + name;
}

// ---------------------------------------------------------------------------
// Args
// ---------------------------------------------------------------------------
Args Args::parse(int argc, char** argv) {
  Args a;
  for (int i = 1; i < argc; ++i) {
    std::string arg = argv[i];
    if (arg.rfind("--", 0) == 0) {
      std::string key = arg.substr(2);
      std::string val;
      auto eq = key.find('=');
      if (eq != std::string::npos) {
        val = key.substr(eq + 1);
        key = key.substr(0, eq);
      } else if (i + 1 < argc && std::string(argv[i + 1]).rfind("--", 0) != 0) {
        val = argv[++i];
      }
      a.kv[key] = val;
    } else {
      a.positional.push_back(arg);
    }
  }
  return a;
}

bool Args::has(const std::string& key) const { return kv.count(key) > 0; }

std::string Args::get(const std::string& key, const std::string& fallback) const {
  auto it = kv.find(key);
  return it == kv.end() ? fallback : it->second;
}

int64_t Args::get_int(const std::string& key, int64_t fallback) const {
  auto it = kv.find(key);
  if (it == kv.end()) return fallback;
  return std::stoll(it->second);
}

double Args::get_double(const std::string& key, double fallback) const {
  auto it = kv.find(key);
  if (it == kv.end()) return fallback;
  return std::stod(it->second);
}

std::vector<int64_t> Args::get_shape(const std::string& key, bool required) const {
  auto it = kv.find(key);
  if (it == kv.end() || it->second.empty()) {
    if (required) die("missing required --" + key);
    return {};
  }
  std::vector<int64_t> shape;
  std::stringstream ss(it->second);
  std::string item;
  while (std::getline(ss, item, ',')) {
    if (!item.empty()) shape.push_back(std::stoll(item));
  }
  if (shape.empty() && required) die("empty shape for --" + key);
  return shape;
}

void die(const std::string& message) {
  std::cerr << "\n[vjepa2] ERROR: " << message << "\n";
  std::exit(1);
}

// ---------------------------------------------------------------------------
// numeric helpers
// ---------------------------------------------------------------------------
namespace {
Tensor as_f32_cpu(const Tensor& t) {
  return t.to(torch::kCPU, torch::kFloat32).contiguous();
}
}  // namespace

double max_abs_diff(const Tensor& a, const Tensor& b) {
  if (a.numel() != b.numel()) {
    die("max_abs_diff: size mismatch " + shape_str(a) + " vs " + shape_str(b));
  }
  Tensor d = (as_f32_cpu(a) - as_f32_cpu(b)).abs();
  return d.numel() == 0 ? 0.0 : d.max().item<double>();
}

double mean_abs_diff(const Tensor& a, const Tensor& b) {
  if (a.numel() != b.numel()) {
    die("mean_abs_diff: size mismatch " + shape_str(a) + " vs " + shape_str(b));
  }
  Tensor d = (as_f32_cpu(a) - as_f32_cpu(b)).abs();
  return d.numel() == 0 ? 0.0 : d.mean().item<double>();
}

double cosine_sim(const Tensor& a, const Tensor& b) {
  if (a.numel() != b.numel()) {
    die("cosine_sim: size mismatch " + shape_str(a) + " vs " + shape_str(b));
  }
  Tensor x = as_f32_cpu(a).to(torch::kFloat64).flatten();
  Tensor y = as_f32_cpu(b).to(torch::kFloat64).flatten();
  if (x.numel() == 0) return 1.0;
  double dot = (x * y).sum().item<double>();
  double nx = (x * x).sum().item<double>();
  double ny = (y * y).sum().item<double>();
  if (nx <= 0.0 || ny <= 0.0) return (dot == 0.0) ? 1.0 : 0.0;
  return dot / (std::sqrt(nx) * std::sqrt(ny));
}

Tensor layer_norm_no_affine(const Tensor& x, double eps) {
  return at::layer_norm(x, std::vector<int64_t>{x.size(-1)}, c10::nullopt, c10::nullopt, eps);
}

Tensor gather_tokens(const Tensor& x, const Tensor& idx) {
  TORCH_CHECK(x.dim() == 3, "gather_tokens expects [B,N,D], got ", shape_str(x));
  Tensor index = idx.to(x.device()).to(torch::kLong);
  int64_t B = x.size(0), K = index.size(1), D = x.size(2);
  return x.gather(1, index.unsqueeze(-1).expand({B, K, D}));
}

Tensor arange_i64(int64_t n, const Runtime& rt) {
  return torch::arange(n, torch::TensorOptions().dtype(torch::kLong).device(rt.device));
}

Tensor arange_f32(int64_t n, const Runtime& rt) {
  return torch::arange(n, torch::TensorOptions().dtype(torch::kFloat32).device(rt.device));
}

Tensor to_index_tensor(const Tensor& t) {
  return t.to(torch::kCPU).to(torch::kLong).contiguous();
}

}  // namespace vjepa2
