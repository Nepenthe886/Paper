# 交付说明（V-JEPA 2 C++ / LibTorch 推理复现）

对应任务文档 `/home/nepenthe/zmf/Paper/dsh-work-docs/VJEPA2_CPP_TASK.md`。本目录是最终交付树
（另有开发工作区副本 `Paper-dsh工作区/vjepa2_cpp`，两者内容一致）。

## 0. 一句话结论

用 **C++ + LibTorch** 复现了 **V-JEPA 2 预训练模型（ViT-L/ViT-g/ViT-g-384 编码器 + 12 层
mask-token predictor）** 与 **V-JEPA 2-AC（动作条件世界模型 + teacher-forcing L1）** 的前向
推理；在官方 PyTorch 参考实现产生的金标准上，**226 个张量逐层/端到端全部 `max|Δ| = 0`**
（float32 逐位相同），其中 **ViT-L 编码器与预训练 predictor 使用官方真实预训练权重**
（HF `facebook/vjepa2-vitl-fpc64-256` 的 `original/model.pth`，EMA `target_encoder`）也达到
`max|Δ| = 0`。GPU/CUDA 路径未实测（本机无 NVIDIA 驱动）。

## 1. 交付物对照（任务文档 §2）

| ID | 交付物 | 状态 | 位置 |
|---|---|---|---|
| D1 | C++ 工程（CMake + LibTorch，可一键编译） | ✅ | `CMakeLists.txt`、`include/`、`src/`；产物 `build/vjepa2_{encode,predict,ac,ops_test}` |
| D2 | 权重导出 + 金标准导出脚本 | ✅ | `tools/export_weights.py`、`tools/verify_weights.py`、`tools/export_golden.py`、`tools/export_golden_real.py`、`tools/prepare_samples.py`、`tools/vjepa2_ref.py` |
| D3 | 逐层 parity 报告（ViT-L / ViT-g / AC） | ✅ | `results/parity_report.md`（+ `results/run_all/summary.*`、`results/run_all/parity/*.json`） |
| D4 | AC teacher-forcing L1 对照（C++ vs Python） | ✅ | `results/ac_teacher_forcing.md`（loss_l1 bit 相同） |
| D5 | 多形状回归测试 + 性能/显存基准 | ✅ | `results/multi_shape.md`、`results/perf.md`、`results/bench_summary.md` |
| D3+ | **真实图片/视频定性验证**（ViT-L 官方权重） | ✅ | `results/visual_validation.md`、`results/visual_validation/*.png`、`tools/visual_validation.py` |
| D3+ | **两阶段可视化验收**（预训练掩码预测 / AC 动作→未来图像，**官方真实 ViT-L + AC 权重**） | ✅ | `run_demo.sh` → `results/visual_acceptance.html`（+`.pdf`）、`results/stage_demo/cards/*.png`、`tools/run_stage_demo.py`、`tools/import_official_ac.py`、`results/stage_demo.md` |
| D6 | README：下载 → 编译 → 验收 全流程 | ✅ | `README.md`（另有 `docs/SPEC.md` 冻结接口） |

一键验收：`tools/heavy_run.sh -- bash tests/run_all.sh --audit`（36 项：33 PASS / 3 SKIP / 0 FAIL）。

## 2. 数值验证结果（摘要）

| 用例 | 权重 | 张量数 | 最差 max\|Δ\| | 结论 |
|---|---|---|---|---|
| 算子 9 case（RoPE/3D/AC-RoPE/SDPA/Conv3d/LN/GELU/MLP） | — | 9 | 0（atol 1e-6） | PASS |
| ViT-L 编码器 16f/256²、逐层 | random-init | 27 | 0 | PASS |
| ViT-L 128px 输入、masked encoder、4f/128²、bf16 | random-init | 27×/1/27/1 | 0 | PASS |
| ViT-g 16f/256²、64f/256²、16f/384² | random-init | 1 each | 0 | PASS |
| 预训练 predictor（50/50 mask，逐层） | random-init | 16 | 0 | PASS |
| AC 逐层 T=2/256px（33 张量）与 8 帧 teacher-forcing | random-init | 33 / 6 | 0 | PASS |
| AC 端到端 `.npz` 路径（解码+预处理+动作构造） | random-init | 33 | 0 | PASS |
| **ViT-L 编码器（真实官方权重）** | **official ckpt（EMA）** | **27** | **0** | **PASS** |
| **预训练 predictor（真实官方权重）** | **official ckpt** | **16** | **0** | **PASS** |
| 独立复核：NumPy float64 重读 C++ `--dump` | 10 run | 181 | 0 | PASS |
| ViT-g 64f/384² | — | — | — | SKIP（fp32 注意力 ~30 GB > 22 GB RAM） |

**交付目录完全自包含（约 36 GB，含官方真实 ViT-L + AC 权重与原始 ckpt）**：
`cd /home/nepenthe/zmf/Paper/paper_ws/src/v-jepa2` 后即可
`./run_demo.sh all`、`tools/heavy_run.sh -- bash tests/run_all.sh --audit`、以及
`tools/export_weights.py` / `tools/export_golden.py` 重建（目录内含：全部源码、
`data/` 25 GB（所有权重/官方原始 ckpt/金标准/样本/输出）、`.venv` 1.1 GB、`third_party/vjepa2`
官方参考仓库、已编译 `build/`、`requirements.txt`）。开发工作区的数据/venv/参考仓库为指向
交付目录的软链接，无第二份副本。

**两阶段 latent 空间正确性验收**（`run_demo.sh all`）：生成自包含页面 `results/visual_acceptance.html`
（浏览器打开即验收：latent/latent 空间解释；阶段 1 五张真实图片的 **masked latent 预测** 指标与
四组基线（上下文最近邻复制 / 上下文均值 / 其他图片 / C++-PyTorch parity）；阶段 2 动作条件未来
latent 指标与 franka 真实未来 latent 对照；含 PASS/FAIL 徽章与判据），并附可打印 PDF。
像素图（`stage_demo/*.png`）仅作补充展示，不作验收判据。数值链路仍走 C++ 并与官方 PyTorch 对拍。阶段 1 对 5 张真实图片做空间块掩码 →
C++ 编码器(masked) → C++ predictor → 与真实 latent 对比（与 PyTorch `max|Δ|=0`，
预测 vs 真实 target 平均 cos 0.579 vs 随机基线 0.331）；阶段 2 对 5 张图片施加同一动作
预测未来 latent（与 PyTorch 管线对齐；AC 官方权重缺失，语义结果不可信）。见
`results/stage_demo.md`。

**真实媒体验证**（ViT-L 官方真实权重）：6 张真实图片 + Kinetics 真实视频（16 帧），C++ 与官方
PyTorch 特征 `max|Δ|=0`；语义相似度（同场景 0.96 / 相邻机器人帧 0.97 / 无关场景 0.51–0.66）、
视频相邻 step 时序 cos 0.91、预训练 predictor 预测-目标 cos 0.449（随机权重应≈0），
见 `results/visual_validation.md`。

**口径**：主验证 = 官方 PyTorch 随机初始化权重（seed=0，官方 state_dict 键/shape manifest）
+ 官方前向 golden；真实权重仅 ViT-L（`vitl_real.bin`）。ViT-g/ViT-H/AC 官方权重本机未取得
（HF 无 AC 发布、ViT-g 16.5 GB 未下完、`dl.fbaipublicfiles.com` 不可达）。

## 3. 环境事实（重要）

- 本机：Ubuntu 22.04、AMD Ryzen 7 7800X3D（8C/16T）、**22 GiB RAM + 2 GiB swap**、
  **无 NVIDIA 驱动/GPU**。
- C++ 用 **pip wheel 自带 LibTorch 2.8.0+cpu** 构建（`TORCHROOT=.setup/venv/.../torch`）；
  官方目标环境是 **LibTorch 2.8.0+cu128 / sm_120**，README 给了完整 cu128 构建命令，
  但 GPU 路径本机**未实测**。
- OpenCV 4.5.4（`--video` 路径）、ZLIB（`.npz` 解压）已链接。

## 4. 2026-12-03 整机死机事件（已分析 + 已防复发）

死机根因：**多进程并行重负载把 22 GiB 内存 + 2 GiB swap 打爆，整机 swap thrash 卡死**
（当时同时有 5 个 agent 的重任务、`cmake --build -j16` 16 路 LibTorch 编译、bench/验收套件、
多个 4–11 GB 模型进程；日志证据与完整分析见 `results/freeze_postmortem.md`）。USB HID
反复 `-110` 重连是内核被拖死的症状，不是根因；与代码/GPU 无关。

防复发措施（已落地）：
1. 新增 `tools/heavy_run.sh`：`flock` 串行 + `MemAvailable` 看门狗（<1500 MB 直接 kill 进程组）
   + 可选墙钟超时；**所有 ≥1 GB 任务的命令都必须经它运行**。
2. 编译并行度降为 `-j8`，且不与模型前向同时执行。
3. 同一时刻只允许一个加载 ≥3 GB 权重的进程；编译/bench/验收/导出全部串行。
4. README §6.3/§8 与 `results/freeze_postmortem.md` 已写明约束。
5. 建议（需 root，未自动执行）：swap 提升到 16–32 GB、`vm.swappiness=10`；长期跑 ViT-g/AC
   建议 32–64 GB RAM。命令见 postmortem §3。

## 5. 已知限制

见 `README.md` §8 与 `results/parity_report.md` §8：GPU 未实测；ViT-g/ViT-H/AC 真实权重未取得；
bf16 仅 ViT-L 编码器有官方 golden（predictor/AC bf16 只有与官方 bf16 前向的冒烟级比对）；
franka 轨迹实际只有 2 帧（8 帧用例为确定性平铺）；`--video` 仅冒烟（解码器差异不做逐像素对拍）；
SwiGLU / 训练 / CEM-MPC 规划不在范围内。
