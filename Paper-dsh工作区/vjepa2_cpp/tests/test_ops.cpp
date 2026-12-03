// Operator-level parity tests against data/golden/ops/<case>.
// Exit code 0 = pass, 1 = failure.
#include <cmath>
#include <cstdio>
#include <string>

#include "vjepa2/common.h"
#include "vjepa2/golden.h"
#include "vjepa2/model/attention.h"
#include "vjepa2/model/rope3d.h"
#include "vjepa2/nn.h"

using namespace vjepa2;

namespace {

int g_failures = 0;
int g_total = 0;

void check(const std::string& case_name, const std::string& tensor_name, const Tensor& got,
           const Tensor& ref, double atol) {
  ++g_total;
  std::vector<int64_t> a(got.sizes().begin(), got.sizes().end());
  std::vector<int64_t> b(ref.sizes().begin(), ref.sizes().end());
  if (a != b) {
    std::printf("[FAIL] %-16s %-12s shape %s vs %s\n", case_name.c_str(), tensor_name.c_str(),
                shape_str(a).c_str(), shape_str(b).c_str());
    ++g_failures;
    return;
  }
  double maxd = max_abs_diff(got, ref);
  double cos = cosine_sim(got, ref);
  bool ok = maxd <= atol;
  std::printf("[%s] %-16s %-12s max|d|=%.3e cos=%.9f (atol=%.1e)\n", ok ? " OK " : "FAIL",
              case_name.c_str(), tensor_name.c_str(), maxd, cos, atol);
  if (!ok) ++g_failures;
}

double meta_double(const GoldenSet& g, const char* key, double fallback) {
  if (!g.meta().has(key)) return fallback;
  return g.meta().at(key).as_number();
}

int meta_int(const GoldenSet& g, const char* key, int fallback) {
  if (!g.meta().has(key)) return fallback;
  return static_cast<int>(g.meta().at(key).as_int());
}

std::string root_dir(int argc, char** argv) {
  return argc > 1 ? std::string(argv[1]) : std::string("data/golden/ops");
}

double tolerance(int argc, char** argv) {
  return argc > 2 ? std::stod(argv[2]) : 1e-6;
}

void test_rope_basic(const std::string& root, double atol) {
  GoldenSet g = GoldenSet::load(root + "/rope_basic");
  Tensor y = rotate_queries_or_keys(g.input("x"), g.input("pos"));
  check("rope_basic", "y", y, g.output("y"), atol);
}

void test_rope_dup(const std::string& root, double atol) {
  GoldenSet g = GoldenSet::load(root + "/rope_dup");
  Tensor y = rotate_queries_or_keys(g.input("x"), g.input("pos"));
  check("rope_dup", "y", y, g.output("y"), atol);
}

void test_rope_3d(const std::string& root, double atol) {
  GoldenSet g = GoldenSet::load(root + "/rope_3d");
  Tensor q = g.input("q");
  Tensor ids = g.input("ids");
  int H = meta_int(g, "H", 0);
  int W = meta_int(g, "W", 0);
  int grid = meta_int(g, "grid_size", 0);
  if (H <= 0 || W <= 0 || grid <= 0) die("rope_3d: missing H/W/grid_size in meta");
  bool scale_hw = !g.meta().has("scale_hw") || g.meta().at("scale_hw").as_bool();
  auto pos = separate_positions_3d(ids, H, W, grid, scale_hw);
  Tensor qd = rotate_queries_or_keys(q.slice(-1, 0, 20), pos.d);
  Tensor qh = rotate_queries_or_keys(q.slice(-1, 20, 40), pos.h);
  Tensor qw = rotate_queries_or_keys(q.slice(-1, 40, 60), pos.w);
  Tensor y = torch::cat({qd, qh, qw}, -1);
  check("rope_3d", "y", y, g.output("y"), atol);
}

void test_rope_action(const std::string& root, double atol) {
  GoldenSet g = GoldenSet::load(root + "/rope_action");
  Tensor q = g.input("q");
  int T = meta_int(g, "T", 0);
  if (T <= 0) T = static_cast<int>(q.size(2));
  Tensor pos = torch::arange(T, torch::TensorOptions().dtype(torch::kFloat32));
  Tensor qd = rotate_queries_or_keys(q.slice(-1, 0, 20), pos);
  Tensor y = torch::cat({qd, q.slice(-1, 20, q.size(-1))}, -1);
  check("rope_action", "y", y, g.output("y"), atol);
}

void test_sdpa_bool(const std::string& root, double atol) {
  GoldenSet g = GoldenSet::load(root + "/sdpa_bool");
  Tensor mask = g.input("mask").to(torch::kBool);
  Tensor y = at::scaled_dot_product_attention(g.input("q"), g.input("k"), g.input("v"), mask,
                                              0.0, false);
  check("sdpa_bool", "y", y, g.output("y"), atol);
}

void test_conv3d(const std::string& root, double atol) {
  GoldenSet g = GoldenSet::load(root + "/conv3d");
  Conv3d conv;
  conv.weight = g.input("weight");
  conv.bias = g.input("bias");
  conv.has_bias = true;
  conv.stride = {2, 16, 16};
  conv.padding = {0, 0, 0};
  Tensor y = conv.forward(g.input("x"));
  check("conv3d", "y", y, g.output("y"), atol);
}

void test_ln(const std::string& root, double atol) {
  GoldenSet g = GoldenSet::load(root + "/ln");
  LayerNorm ln;
  ln.weight = g.input("weight");
  ln.bias = g.input("bias");
  ln.eps = meta_double(g, "eps", 1e-6);
  Tensor y = ln.forward(g.input("x"));
  check("ln", "y", y, g.output("y"), atol);
}

void test_gelu(const std::string& root, double atol) {
  GoldenSet g = GoldenSet::load(root + "/gelu");
  Tensor y = gelu_exact(g.input("x"));
  check("gelu", "y", y, g.output("y"), atol);
}

void test_mlp(const std::string& root, double atol) {
  GoldenSet g = GoldenSet::load(root + "/mlp");
  Mlp mlp;
  mlp.fc1.weight = g.input("fc1.weight");
  mlp.fc1.bias = g.input("fc1.bias");
  mlp.fc1.has_bias = true;
  mlp.fc2.weight = g.input("fc2.weight");
  mlp.fc2.bias = g.input("fc2.bias");
  mlp.fc2.has_bias = true;
  Tensor y = mlp.forward(g.input("x"));
  check("mlp", "y", y, g.output("y"), atol);
}

}  // namespace

int main(int argc, char** argv) {
  try {
    const std::string root = root_dir(argc, argv);
    const double atol = tolerance(argc, argv);
    std::printf("[vjepa2_ops_test] root=%s atol=%.1e\n", root.c_str(), atol);

    test_rope_basic(root, atol);
    test_rope_dup(root, atol);
    test_rope_3d(root, atol);
    test_rope_action(root, atol);
    test_sdpa_bool(root, atol);
    test_conv3d(root, atol);
    test_ln(root, atol);
    test_gelu(root, atol);
    test_mlp(root, atol);

    std::printf("\n[vjepa2_ops_test] %d/%d checks passed\n", g_total - g_failures, g_total);
    return g_failures == 0 ? 0 : 1;
  } catch (const std::exception& e) {
    std::fprintf(stderr, "[vjepa2_ops_test] fatal: %s\n", e.what());
    return 1;
  }
}
