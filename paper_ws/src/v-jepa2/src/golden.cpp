#include "vjepa2/golden.h"

#include <algorithm>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <set>
#include <sstream>

namespace vjepa2 {

namespace {

int64_t dtype_size(const std::string& dtype) {
  if (dtype == "float32" || dtype == "int32") return 4;
  if (dtype == "float64" || dtype == "int64") return 8;
  if (dtype == "float16" || dtype == "bfloat16") return 2;
  if (dtype == "uint8" || dtype == "int8") return 1;
  die("golden: unsupported dtype '" + dtype + "'");
}

int64_t numel_of(const std::vector<int64_t>& shape) {
  int64_t n = 1;
  for (int64_t s : shape) n *= s;
  return n;
}

std::string join_path(const std::string& dir, const std::string& file) {
  if (!dir.empty() && dir.back() == '/') return dir + file;
  return dir + "/" + file;
}

GoldenEntry parse_entry(const std::string& name, const Json& spec,
                        const std::string& default_file) {
  GoldenEntry e;
  e.name = name;
  e.file = spec.has("file") ? spec.at("file").as_string() : default_file;
  e.shape = spec.at("shape").as_int_array();
  e.dtype = spec.has("dtype") ? spec.at("dtype").as_string() : "float32";
  e.offset = spec.has("offset") ? spec.at("offset").as_int() : -1;
  e.numel = numel_of(e.shape);
  return e;
}

}  // namespace

GoldenSet GoldenSet::load(const std::string& dir) {
  GoldenSet gs;
  gs.dir_ = dir;
  try {
    Json index = Json::parse_file(join_path(dir, "index.json"));
    if (index.has("meta")) gs.meta_ = index.at("meta");
    if (index.has("tensors")) {
      for (const auto& kv : index.at("tensors").object) {
        gs.outputs_.push_back(parse_entry(kv.first, kv.second, kv.first + ".bin"));
      }
    }
  } catch (const std::exception& e) {
    die("failed to read golden index in " + dir + ": " + e.what());
  }
  // optional inputs.json
  std::ifstream fin(join_path(dir, "inputs.json"));
  if (fin.good()) {
    fin.close();
    try {
      Json in = Json::parse_file(join_path(dir, "inputs.json"));
      if (in.has("tensors")) {
        for (const auto& kv : in.at("tensors").object) {
          gs.inputs_.push_back(parse_entry(kv.first, kv.second, "inputs.bin"));
        }
      }
    } catch (const std::exception& e) {
      die("failed to read golden inputs in " + dir + ": " + e.what());
    }
  }
  return gs;
}

bool GoldenSet::has_output(const std::string& name) const {
  for (const auto& e : outputs_) {
    if (e.name == name) return true;
  }
  return false;
}

bool GoldenSet::has_input(const std::string& name) const {
  for (const auto& e : inputs_) {
    if (e.name == name) return true;
  }
  return false;
}

std::vector<std::string> GoldenSet::output_names() const {
  std::vector<std::string> out;
  for (const auto& e : outputs_) out.push_back(e.name);
  return out;
}

std::vector<std::string> GoldenSet::input_names() const {
  std::vector<std::string> out;
  for (const auto& e : inputs_) out.push_back(e.name);
  return out;
}

Tensor GoldenSet::read_entry(const GoldenEntry& e, const std::string& default_file) const {
  const std::string file = e.file.empty() ? default_file : e.file;
  const std::string path = join_path(dir_, file);
  const int64_t offset = e.offset >= 0 ? e.offset : 0;
  const int64_t esize = dtype_size(e.dtype);
  const int64_t nbytes = e.numel * esize;

  std::ifstream f(path, std::ios::binary);
  if (!f) die("cannot open golden tensor file: " + path);
  f.seekg(offset, std::ios::beg);
  std::vector<char> raw(static_cast<size_t>(nbytes));
  f.read(raw.data(), nbytes);
  if (!f) die("short read for golden tensor '" + e.name + "' in " + path);

  auto opts = torch::TensorOptions().dtype(torch::kFloat32);
  if (e.dtype == "float32") {
    auto t = torch::from_blob(raw.data(), e.shape, opts).clone();
    return t;
  }
  if (e.dtype == "int32") {
    auto t = torch::from_blob(raw.data(), e.shape, opts.dtype(torch::kInt32)).clone();
    return t.to(torch::kLong);
  }
  if (e.dtype == "int64") {
    auto t = torch::from_blob(raw.data(), e.shape, opts.dtype(torch::kInt64)).clone();
    return t;
  }
  if (e.dtype == "uint8") {
    auto t = torch::from_blob(raw.data(), e.shape, opts.dtype(torch::kUInt8)).clone();
    return t;
  }
  die("golden: unsupported dtype " + e.dtype);
}

Tensor GoldenSet::output(const std::string& name) const {
  for (const auto& e : outputs_) {
    if (e.name == name) return read_entry(e, e.file);
  }
  die("golden output not found: " + name + " (in " + dir_ + ")");
}

Tensor GoldenSet::input(const std::string& name) const {
  for (const auto& e : inputs_) {
    if (e.name == name) return read_entry(e, "inputs.bin");
  }
  die("golden input not found: " + name + " (in " + dir_ + ")");
}

// ---------------------------------------------------------------------------
// parity report
// ---------------------------------------------------------------------------
void ParityReport::add(const std::string& name, const Tensor& got, const Tensor& ref) {
  ParityRow row;
  row.name = name;
  row.shape.assign(got.sizes().begin(), got.sizes().end());
  std::vector<int64_t> ref_shape(ref.sizes().begin(), ref.sizes().end());
  if (row.shape != ref_shape) {
    row.note = "shape mismatch: cpp " + shape_str(row.shape) + " vs golden " + shape_str(ref_shape);
    row.max_abs = std::numeric_limits<double>::infinity();
    row.mean_abs = std::numeric_limits<double>::infinity();
    row.cos = 0.0;
    row.ok = false;
    rows_.push_back(row);
    return;
  }
  row.max_abs = max_abs_diff(got, ref);
  row.mean_abs = mean_abs_diff(got, ref);
  row.cos = cosine_sim(got, ref);
  row.ok = (row.max_abs <= atol_) && (row.cos >= min_cos_);
  rows_.push_back(row);
}

void ParityReport::add_missing(const std::string& name, const std::string& note) {
  ParityRow row;
  row.name = name;
  row.note = note;
  row.max_abs = std::numeric_limits<double>::infinity();
  row.mean_abs = std::numeric_limits<double>::infinity();
  row.cos = 0.0;
  row.ok = false;
  any_missing_ = true;
  rows_.push_back(row);
}

void ParityReport::add_extra(const std::string& name) { extras_.push_back(name); }

bool ParityReport::all_ok() const {
  for (const auto& r : rows_) {
    if (!r.ok) return false;
  }
  return !rows_.empty() || !any_missing_;
}

int ParityReport::exit_code() const { return all_ok() ? 0 : 2; }

void ParityReport::print() const {
  std::printf("\n%-42s %-18s %12s %12s %12s  %s\n", "tensor", "shape", "max|d|", "mean|d|", "cos",
              "status");
  std::printf("%s\n", std::string(118, '-').c_str());
  for (const auto& r : rows_) {
    std::string shape = shape_str(r.shape);
    std::printf("%-42s %-18s %12.3e %12.3e %12.8f  %s", r.name.c_str(), shape.c_str(), r.max_abs,
                r.mean_abs, r.cos, r.ok ? "OK" : "FAIL");
    if (!r.note.empty()) std::printf(" (%s)", r.note.c_str());
    std::printf("\n");
  }
  int failed = 0;
  for (const auto& r : rows_) failed += r.ok ? 0 : 1;
  std::printf("%s\n", std::string(118, '-').c_str());
  std::printf("parity: %zu tensors, %d failed, atol=%.3e min_cos=%.8f\n", rows_.size(), failed,
              atol_, min_cos_);
  if (!extras_.empty()) {
    std::printf("note: %zu extra C++ output(s) not present in golden", extras_.size());
    for (size_t i = 0; i < std::min<size_t>(extras_.size(), 6); ++i) std::printf(" %s", extras_[i].c_str());
    std::printf("\n");
  }
}

std::string ParityReport::to_json() const {
  Json root;
  root.set("atol", Json(atol_));
  root.set("min_cos", Json(min_cos_));
  root.set("ok", Json(all_ok()));
  Json rows = Json::array_of({});
  for (const auto& r : rows_) {
    Json row;
    row.set("name", Json(r.name));
    row.set("shape", Json::array_of([&] {
               std::vector<Json> s;
               for (int64_t v : r.shape) s.push_back(Json(v));
               return s;
             }()));
    if (std::isfinite(r.max_abs)) row.set("max_abs", Json(r.max_abs));
    if (std::isfinite(r.mean_abs)) row.set("mean_abs", Json(r.mean_abs));
    row.set("cos", Json(r.cos));
    row.set("ok", Json(r.ok));
    rows.push(row);
  }
  root.set("rows", rows);
  return root.dump(1);
}

int compare_against_golden(const GoldenSet& golden, const std::map<std::string, Tensor>& produced,
                           double atol, double min_cos) {
  ParityReport report(atol, min_cos);
  std::set<std::string> golden_names;
  for (const auto& e : golden.outputs()) {
    golden_names.insert(e.name);
    auto it = produced.find(e.name);
    if (it == produced.end()) {
      report.add_missing(e.name);
    } else {
      report.add(e.name, it->second, golden.output(e.name));
    }
  }
  for (const auto& kv : produced) {
    if (!golden_names.count(kv.first)) report.add_extra(kv.first);
  }
  report.print();
  return report.exit_code();
}

// ---------------------------------------------------------------------------
// dumper
// ---------------------------------------------------------------------------
GoldenDumper::GoldenDumper(std::string dir, Json meta) : dir_(std::move(dir)), meta_(std::move(meta)) {}

void GoldenDumper::add(const std::string& name, const Tensor& t) {
  tensors_[name] = t.detach().to(torch::kCPU, torch::kFloat32).contiguous();
}

void GoldenDumper::save() {
  std::filesystem::create_directories(dir_);
  Json index;
  index.set("format", Json("vjepa2-golden-v1"));
  index.set("meta", meta_);
  Json tensors = Json::object_of({});
  for (auto& kv : tensors_) {
    const std::string path = join_path(dir_, kv.first + ".bin");
    write_raw_f32(path, kv.second);
    Json spec;
    std::vector<Json> shape;
    for (int64_t v : kv.second.sizes()) shape.push_back(Json(v));
    spec.set("file", Json(kv.first + ".bin"));
    spec.set("shape", Json::array_of(shape));
    spec.set("dtype", Json("float32"));
    tensors.set(kv.first, spec);
  }
  index.set("tensors", tensors);
  std::ofstream f(join_path(dir_, "index.json"));
  if (!f) die("cannot write dump index in " + dir_);
  f << index.dump(1);
  std::printf("[vjepa2] dumped %zu tensor(s) to %s\n", tensors_.size(), dir_.c_str());
}

Tensor read_raw_f32(const std::string& path, const std::vector<int64_t>& shape) {
  int64_t numel = numel_of(shape);
  std::ifstream f(path, std::ios::binary | std::ios::ate);
  if (!f) die("cannot open input tensor: " + path);
  int64_t size = static_cast<int64_t>(f.tellg());
  if (size < numel * 4) {
    die("input tensor " + path + " too small: " + std::to_string(size) + " bytes < " +
        std::to_string(numel * 4));
  }
  f.seekg(0);
  std::vector<float> buf(static_cast<size_t>(numel));
  f.read(reinterpret_cast<char*>(buf.data()), numel * 4);
  return torch::from_blob(buf.data(), shape, torch::TensorOptions().dtype(torch::kFloat32)).clone();
}

Tensor read_raw_i32(const std::string& path, const std::vector<int64_t>& shape) {
  int64_t numel = numel_of(shape);
  std::ifstream f(path, std::ios::binary | std::ios::ate);
  if (!f) die("cannot open index tensor: " + path);
  int64_t size = static_cast<int64_t>(f.tellg());
  if (size < numel * 4) die("index tensor " + path + " too small");
  f.seekg(0);
  std::vector<int32_t> buf(static_cast<size_t>(numel));
  f.read(reinterpret_cast<char*>(buf.data()), numel * 4);
  return torch::from_blob(buf.data(), shape, torch::TensorOptions().dtype(torch::kInt32))
      .clone()
      .to(torch::kLong);
}

void write_raw_f32(const std::string& path, const Tensor& t) {
  Tensor c = t.detach().to(torch::kCPU, torch::kFloat32).contiguous();
  std::ofstream f(path, std::ios::binary);
  if (!f) die("cannot write tensor: " + path);
  f.write(reinterpret_cast<const char*>(c.data_ptr<float>()), c.numel() * 4);
}

}  // namespace vjepa2
