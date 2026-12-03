#pragma once
// Golden ("gold standard") tensors produced by the PyTorch reference run.
// Format frozen in docs/SPEC.md §3.
#include <map>
#include <string>
#include <vector>

#include "vjepa2/common.h"
#include "vjepa2/json.h"

namespace vjepa2 {

struct GoldenEntry {
  std::string name;
  std::string file;
  std::vector<int64_t> shape;
  std::string dtype;
  int64_t offset = -1;  // valid for inputs.bin entries
  int64_t numel = 1;
};

class GoldenSet {
 public:
  static GoldenSet load(const std::string& dir);

  const std::string& dir() const { return dir_; }
  const Json& meta() const { return meta_; }
  const std::vector<GoldenEntry>& outputs() const { return outputs_; }
  const std::vector<GoldenEntry>& inputs() const { return inputs_; }

  bool has_output(const std::string& name) const;
  bool has_input(const std::string& name) const;
  Tensor output(const std::string& name) const;  // CPU float32
  Tensor input(const std::string& name) const;   // CPU float32 or int64
  std::vector<std::string> output_names() const;
  std::vector<std::string> input_names() const;

 private:
  Tensor read_entry(const GoldenEntry& e, const std::string& default_file) const;

  std::string dir_;
  Json meta_;
  std::vector<GoldenEntry> outputs_;
  std::vector<GoldenEntry> inputs_;
};

// ---------------------------------------------------------------------------
// parity comparison
// ---------------------------------------------------------------------------
struct ParityRow {
  std::string name;
  std::vector<int64_t> shape;
  double max_abs = 0.0;
  double mean_abs = 0.0;
  double cos = 0.0;
  bool ok = false;
  std::string note;
};

class ParityReport {
 public:
  ParityReport(double atol, double min_cos) : atol_(atol), min_cos_(min_cos) {}

  void add(const std::string& name, const Tensor& got, const Tensor& ref);
  void add_missing(const std::string& name, const std::string& note = "missing in C++ output");
  void add_extra(const std::string& name);

  bool all_ok() const;
  int exit_code() const;  // 0 pass, 2 mismatch
  void print() const;
  std::string to_json() const;
  const std::vector<ParityRow>& rows() const { return rows_; }

 private:
  double atol_;
  double min_cos_;
  bool any_missing_ = false;
  std::vector<ParityRow> rows_;
  std::vector<std::string> extras_;
};

// Compares every output declared in the golden set. `produced` maps output name
// -> C++ tensor. Prints a table and returns 0 (pass) or 2 (mismatch).
int compare_against_golden(const GoldenSet& golden,
                           const std::map<std::string, Tensor>& produced,
                           double atol, double min_cos);

// ---------------------------------------------------------------------------
// dump (C++ -> files, same layout as golden outputs)
// ---------------------------------------------------------------------------
class GoldenDumper {
 public:
  GoldenDumper(std::string dir, Json meta);
  void add(const std::string& name, const Tensor& t);
  void save();

 private:
  std::string dir_;
  Json meta_;
  std::map<std::string, Tensor> tensors_;
};

// Reads a raw little-endian float32 file into a tensor of the given shape.
Tensor read_raw_f32(const std::string& path, const std::vector<int64_t>& shape);
// Raw little-endian int32 file -> int64 tensor (mask indices).
Tensor read_raw_i32(const std::string& path, const std::vector<int64_t>& shape);
void write_raw_f32(const std::string& path, const Tensor& t);

}  // namespace vjepa2
