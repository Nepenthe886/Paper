#include "vjepa2/weight_loader.h"

#include <cstring>
#include <fstream>
#include <iostream>

namespace vjepa2 {

namespace {
int64_t product(const std::vector<int64_t>& shape) {
  int64_t n = 1;
  for (int64_t s : shape) n *= s;
  return n;
}
int64_t dtype_size(const std::string& dtype) {
  if (dtype == "float32" || dtype == "int32") return 4;
  if (dtype == "float64" || dtype == "int64") return 8;
  if (dtype == "float16" || dtype == "bfloat16") return 2;
  if (dtype == "uint8" || dtype == "int8") return 1;
  die("unsupported manifest dtype: " + dtype);
}
}  // namespace

WeightLoader WeightLoader::load(const std::string& bin_path, const std::string& json_path) {
  WeightLoader wl;
  wl.bin_path_ = bin_path;
  try {
    wl.manifest_ = Json::parse_file(json_path);
  } catch (const std::exception& e) {
    die("failed to read weight manifest " + json_path + ": " + e.what());
  }
  const Json& tensors = wl.manifest_.at("tensors");
  for (const auto& kv : tensors.object) {
    TensorSpec spec;
    spec.shape = kv.second.at("shape").as_int_array();
    spec.offset = kv.second.at("offset").as_int();
    spec.dtype = kv.second.at("dtype").as_string();
    spec.numel = product(spec.shape);
    wl.specs_[kv.first] = spec;
  }
  std::ifstream f(bin_path, std::ios::binary | std::ios::ate);
  if (!f) die("cannot open weight binary: " + bin_path);
  int64_t file_size = static_cast<int64_t>(f.tellg());
  if (wl.manifest_.has("total_bytes")) {
    int64_t declared = wl.manifest_.at("total_bytes").as_int();
    if (declared > file_size) {
      die("weight binary truncated: manifest declares " + std::to_string(declared) +
          " bytes but file has " + std::to_string(file_size));
    }
  }
  return wl;
}

bool WeightLoader::has(const std::string& key) const { return specs_.count(key) > 0; }

std::vector<std::string> WeightLoader::keys() const {
  std::vector<std::string> out;
  out.reserve(specs_.size());
  for (const auto& kv : specs_) out.push_back(kv.first);
  return out;
}

std::vector<int64_t> WeightLoader::shape_of(const std::string& key) const {
  auto it = specs_.find(key);
  if (it == specs_.end()) die("tensor not found in weight manifest: " + key);
  return it->second.shape;
}

Tensor WeightLoader::get_f32(const std::string& key) const {
  auto it = specs_.find(key);
  if (it == specs_.end()) {
    die("weight key missing: " + key + " (in " + bin_path_ + ")");
  }
  const TensorSpec& spec = it->second;
  const int64_t esize = dtype_size(spec.dtype);
  std::ifstream f(bin_path_, std::ios::binary);
  if (!f) die("cannot open weight binary: " + bin_path_);
  f.seekg(spec.offset, std::ios::beg);
  int64_t nbytes = spec.numel * esize;
  std::vector<char> raw(static_cast<size_t>(nbytes));
  f.read(raw.data(), nbytes);
  if (!f) die("short read for weight " + key + " at offset " + std::to_string(spec.offset));
  used_.insert(key);

  if (spec.dtype != "float32") {
    die("weight " + key + " has dtype " + spec.dtype + " but weight manifests must be float32");
  }
  std::vector<float> buf(static_cast<size_t>(spec.numel));
  std::memcpy(buf.data(), raw.data(), static_cast<size_t>(nbytes));
  return torch::from_blob(buf.data(), spec.shape, torch::TensorOptions().dtype(torch::kFloat32)).clone();
}

Tensor WeightLoader::get(const std::string& key, const Runtime& rt) const {
  return get_f32(key).to(rt.device, rt.dtype);
}

Tensor WeightLoader::get_checked(const std::string& key, const std::vector<int64_t>& shape,
                                 const Runtime& rt) const {
  std::vector<int64_t> actual = shape_of(key);
  if (actual != shape) {
    die("shape mismatch for " + key + ": manifest " + shape_str(actual) + " vs expected " +
        shape_str(shape));
  }
  return get(key, rt);
}

const Json& WeightLoader::meta() const {
  if (!manifest_.has("meta")) {
    static const Json empty;
    return empty;
  }
  return manifest_.at("meta");
}

std::string WeightLoader::kind() const {
  if (!meta().has("kind")) return "";
  return meta().at("kind").as_string();
}

Json WeightLoader::config_section(const std::string& name) const {
  if (!meta().has(name)) {
    die("weight manifest meta is missing section '" + name + "' (" + bin_path_ + ")");
  }
  return meta().at(name);
}

void WeightLoader::report_unused(const std::string& prefix, bool strict) const {
  std::vector<std::string> unused;
  for (const auto& kv : specs_) {
    if (!prefix.empty() && kv.first.rfind(prefix + ".", 0) != 0) continue;
    if (!used_.count(kv.first)) unused.push_back(kv.first);
  }
  if (unused.empty()) return;
  std::cerr << "[vjepa2] warning: " << unused.size() << " weight tensor(s) were never loaded";
  if (!prefix.empty()) std::cerr << " (prefix '" << prefix << "')";
  std::cerr << ", e.g.:\n";
  for (size_t i = 0; i < std::min<size_t>(unused.size(), 8); ++i) {
    std::cerr << "  - " << unused[i] << "\n";
  }
  if (strict) die("unused weight tensors under prefix '" + prefix + "'");
}

}  // namespace vjepa2
