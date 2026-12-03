# data/（运行产物，不入库）

| 目录 | 内容 | 生成方式 |
|---|---|---|
| `weights/` | 官方 state_dict 清洗后导出的 `<name>.bin` + `.json` manifest（~21 GB） | `python tools/export_weights.py --model vitl|vith|vitg|vitg384|ac` |
| `golden/` | 官方 PyTorch 前向金标准（20 run，~0.7 GB） | `python tools/export_golden.py` |
| `samples/` | 测试输入（franka 轨迹、合成视频等，`.bin` 可由 prepare_samples 重新生成） | `python tools/prepare_samples.py` |
| `out/` | C++ `--dump` 输出 | 运行 CLI 时生成 |

真实官方 `.pt` 权重：`python tools/export_weights.py --model vitg --ckpt vitg.pt --out data/weights/vitg`。
格式契约见 `docs/SPEC.md` §2/§3。
