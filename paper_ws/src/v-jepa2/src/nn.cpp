#include "vjepa2/nn.h"

namespace vjepa2 {

Tensor Linear::forward(const Tensor& x) const {
  if (!weight.defined()) die("Linear::forward called before load()");
  return at::linear(x, weight, has_bias ? c10::optional<Tensor>(bias) : c10::nullopt);
}

void Linear::load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt) {
  const std::string wkey = key_join(prefix, "weight");
  if (!wl.has(wkey)) die("missing linear weight: " + wkey);
  std::vector<int64_t> shape = wl.shape_of(wkey);
  if (shape.size() != 2) die("linear weight must be 2-D: " + wkey);
  weight = wl.get(wkey, rt);
  const std::string bkey = key_join(prefix, "bias");
  if (wl.has(bkey)) {
    bias = wl.get(bkey, rt);
    has_bias = true;
  } else {
    has_bias = false;
    bias = Tensor();
  }
}

Tensor LayerNorm::forward(const Tensor& x) const {
  if (!weight.defined()) die("LayerNorm::forward called before load()");
  return at::layer_norm(x, std::vector<int64_t>{weight.size(0)}, weight, bias, eps);
}

void LayerNorm::load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt) {
  const std::string wkey = key_join(prefix, "weight");
  const std::string bkey = key_join(prefix, "bias");
  if (!wl.has(wkey) || !wl.has(bkey)) die("missing layer-norm params: " + prefix);
  weight = wl.get(wkey, rt);
  bias = wl.get(bkey, rt);
}

Tensor Conv3d::forward(const Tensor& x) const {
  if (!weight.defined()) die("Conv3d::forward called before load()");
  return at::conv3d(x, weight, has_bias ? c10::optional<Tensor>(bias) : c10::nullopt, stride,
                    padding);
}

void Conv3d::load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt,
                  const std::vector<int64_t>& stride_in, const std::vector<int64_t>& padding_in) {
  const std::string wkey = key_join(prefix, "weight");
  if (!wl.has(wkey)) die("missing conv3d weight: " + wkey);
  weight = wl.get(wkey, rt);
  const std::string bkey = key_join(prefix, "bias");
  if (wl.has(bkey)) {
    bias = wl.get(bkey, rt);
    has_bias = true;
  } else {
    has_bias = false;
    bias = Tensor();
  }
  stride = stride_in;
  padding = padding_in;
}

Tensor Mlp::forward(const Tensor& x) const {
  Tensor h = fc1.forward(x);
  h = at::gelu(h, "none");
  return fc2.forward(h);
}

void Mlp::load(const WeightLoader& wl, const std::string& prefix, const Runtime& rt) {
  fc1.load(wl, key_join(prefix, "fc1"), rt);
  fc2.load(wl, key_join(prefix, "fc2"), rt);
}

Tensor gelu_exact(const Tensor& x) { return at::gelu(x, "none"); }

}  // namespace vjepa2
