#pragma once
// Common types / small utilities shared by every V-JEPA 2 C++ module.
#include <torch/torch.h>

#include <cmath>
#include <cstdint>
#include <functional>
#include <map>
#include <optional>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace vjepa2 {

using Tensor = torch::Tensor;

// Callback used to dump intermediate activations (`--dump-layers` / parity hooks).
using TensorCallback = std::function<void(const std::string&, const Tensor&)>;

struct Runtime {
  torch::Device device{torch::kCPU};
  torch::Dtype dtype{torch::kFloat32};

  bool is_bf16() const { return dtype == torch::kBFloat16; }
  bool is_cuda() const { return device.is_cuda(); }

  // Cast a weight/activation to the run dtype+device.
  Tensor cast(const Tensor& t) const { return t.to(device, dtype); }
  Tensor f32(const Tensor& t) const { return t.to(device, torch::kFloat32); }
};

std::string dtype_name(torch::Dtype dt);
torch::Dtype parse_dtype(const std::string& s);
torch::Device parse_device(const std::string& s);

std::string shape_str(const std::vector<int64_t>& shape);
std::string shape_str(const Tensor& t);

// "blocks.0" + "attn.qkv" -> "blocks.0.attn.qkv"; empty prefix returns name.
std::string key_join(const std::string& prefix, const std::string& name);

// ---------------------------------------------------------------------------
// command line
// ---------------------------------------------------------------------------
struct Args {
  std::map<std::string, std::string> kv;
  std::vector<std::string> positional;

  static Args parse(int argc, char** argv);

  bool has(const std::string& key) const;
  std::string get(const std::string& key, const std::string& fallback = "") const;
  int64_t get_int(const std::string& key, int64_t fallback) const;
  double get_double(const std::string& key, double fallback) const;
  std::vector<int64_t> get_shape(const std::string& key, bool required = false) const;
};

[[noreturn]] void die(const std::string& message);

// ---------------------------------------------------------------------------
// numeric helpers
// ---------------------------------------------------------------------------
double max_abs_diff(const Tensor& a, const Tensor& b);
double mean_abs_diff(const Tensor& a, const Tensor& b);
double cosine_sim(const Tensor& a, const Tensor& b);

// LayerNorm without learnable affine params (PyTorch F.layer_norm default eps=1e-5).
Tensor layer_norm_no_affine(const Tensor& x, double eps = 1e-5);

// x [B, N, D], idx [B, K] (int64) -> [B, K, D] (result of x.gather(1, ...)).
Tensor gather_tokens(const Tensor& x, const Tensor& idx);

Tensor arange_i64(int64_t n, const Runtime& rt);
Tensor arange_f32(int64_t n, const Runtime& rt);

// index tensor on CPU int64 (used for masks / golden io)
Tensor to_index_tensor(const Tensor& t);

}  // namespace vjepa2
