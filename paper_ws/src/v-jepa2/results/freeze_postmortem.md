# 系统死机事件分析与防复发措施（2026-12-03 14:39）

## 1. 事件时间线（来自 `/var/log/syslog`、`journalctl -b -1`、内核日志）

| 时间 (CST) | 事件 |
|---|---|
| 14:34–14:38 | 多个 agent 并行：verifier 跑 `tests/run_all.sh`（并发 ViT-g / AC 大模型用例）；ac-impl 跑 bf16/npz 自测；weights-tool 构建/导出权重；golden-tool 已完成 |
| 14:38–14:39 | verifier 的验收套件全部 PASS，写出 `results/run_all/summary.{tsv,md}`（14:39:11）；随后 verifier 启动 `tools/bench.py matrix`（14:39:27） |
| 14:39:18 | **Lead 启动** `rm -rf build-clean && cmake --build build-clean -j16`（16 个 g++ 进程同时编译 LibTorch 重度模板代码） |
| 14:39:27 | 系统日志中断（最后一条 dsh 记录：bench 开始；此前一条进程记录显示某进程已累计 33 分钟 CPU） |
| ~14:39:30 | 整机失去响应（键盘/鼠标/界面全卡）；bench 只写出 2 行日志（`enc_vitl_b1_t16_256` 开始） |
| 14:41:34–14:42:31 | 内核仍能零星打印：USB HID（MCHOSE A5 V2 Ultra 鼠标/键盘）反复 `can't add hid device: -110`（xhci 超时）、反复断开/重连 |
| 14:44:34 | 用户强制重启，新 boot |

## 2. 证据与判断

- **没有** OOM killer / panic / thermal 记录（持久化的 `kern.log` 只保留当前 boot；previous-boot 的 journal 未持久化，最后时间戳停在 14:39:27）。这说明更可能是**内存/IO 抖动导致整机长时间 stall**，而不是一次干脆的 OOM kill；也可能是日志本身没来得及落盘。
- 机器规格：**22.6 GiB RAM + 仅 2 GiB swap**（`free -m`: 23180 MB / 2048 MB）。而发生死机时同时在跑/排队的**高内存任务**：
  - `run_all.sh` 的验收用例：ViT-g 编码器（权重 4.1 GB + 激活/副本，单进程 ~8 GB）、AC 8 帧（encoder 4.2 GB + predictor 1.2 GB，峰值 ~11 GB）、ViT-g 64f/384px（注意力中间量更大）；这些用例本身是串行，但当时还与 bench/自测重叠；
  - `bench.py matrix` 刚启动（又要再加载一份 4 GB 权重）；
  - **Lead 的 `build-clean -j16`**：16 个 g++ 同时编译 LibTorch 头文件模板，单个编译单元常驻 0.8–1.5 GB，合计约 **10–20 GB**；
  - ac-impl 的 bf16/npz 自测、weights-tool 的模型构建也各占 1–5 GB。
  峰值需求明显超过 22 GB；只剩 2 GB swap 时一旦越界就进入**换页抖动（thrash）**：所有进程（包括内核回收线程、输入子系统、日志）被拖慢到近乎停摆，内核 xhci 超时（USB `-110`）与桌面卡死都是典型表现。USB 反复重连是**症状**而非根因（同一套鼠标键盘在空闲 boot 中工作正常）。
- 结论：**根因是多进程/多 agent 的并行重负载（尤其 16 路 LibTorch C++ 编译 + 多个 4–11 GB 模型进程）把 22 GB 内存 + 2 GB swap 打爆，引发整机 swap thrash**；属于资源调度问题，不是代码 bug，也不是 GPU/驱动问题（本机根本没有 NVIDIA 驱动）。

## 3. 已采取的防复发措施（本仓库内）

1. **重负载串行化 + 内存看门狗**：新增 [`tools/heavy_run.sh`](../tools/heavy_run.sh)。
   - 用 `flock results/.heavy.lock` 保证**同一工作区同时只有一个重负载任务**；
   - 启动前检查 `MemAvailable`，低于 `VJEPA2_MIN_AVAIL_MB`（默认 1500 MB）直接拒绝；
   - 运行中每 2 s 检查一次，`MemAvailable` 跌破阈值立即 `kill -TERM/-KILL` 整个进程组（宁可任务失败，不让整机卡死）；
   - 支持 `VJEPA2_TIMEOUT_S` 墙钟超时。
   - 所有 ≥1 GB 内存的命令（ViT-g/ViT-L/AC 前向、bench、`run_all.sh`、大模型导出）此后都必须经它运行；本次恢复阶段已用它重跑 bench/验收。
2. **编译并行度下调**：重新构建使用 `cmake --build build -j8`（不再 `-j16`），并且**不在跑模型时同时编译**（编译也走 `heavy_run.sh` 的锁）。
3. **单模型进程原则**：22 GB 机器上同一时刻只允许一个加载 ≥3 GB 权重的进程；`tests/run_all.sh` 本身是串行脚本，不要多开。
4. **监控与记录**：重负载前记录 `free -m`、`/proc/loadavg`；bench 已把 load 快照写到 `results/bench_load_*.txt`。
5. **环境建议（需用户 root 操作，未自动执行）**：把 swap 从 2 GB 提升到 16–32 GB，并降低 `vm.swappiness`（如 10）；若要长期在这台机器上跑 ViT-g/AC 大分辨率，建议 32–64 GB RAM。命令示例：

   ```bash
   sudo swapoff /swapfile
   sudo fallocate -l 16G /swapfile && sudo chmod 600 /swapfile
   sudo mkswap /swapfile && sudo swapon /swapfile
   # /etc/sysctl.d/99-swappiness.conf: vm.swappiness=10
   ```

6. **任务级约束**：后续如再启用多 agent 并行，只允许 **1 个** agent 做重计算（大模型前向/编译/导出），其余只做写文档/读结果；重计算统一走 `heavy_run.sh`。

## 4. 对本次交付的影响

- 死机前 `tests/run_all.sh` 的验收套件已全部 PASS（见 `results/run_all/summary.md`：算子 9/9、编码器 ViT-L/ViT-g 全部逐层 `max|Δ|=0`、pred_vitl 16/16、AC 33/33 + 6/6、多形状 10+ 项 PASS、独立 numpy 复核全 PASS），**没有被破坏**。
- 只有 `tools/bench.py` 的 benchmark 被打断（`results/bench_run.log` 停在第一项）。恢复后已用 `heavy_run.sh` 串行重跑，产出 `results/bench_summary.md` / `results/bench_raw.json`；验收套件也用同一 guard 复跑一次。
- 未完成的 `results/parity_report.md`、`results/perf.md`、`results/multi_shape.md`、
  `results/weights_manifest.md` 在恢复阶段补齐。
- 恢复阶段还额外完成了一项死机前没做的闭环：**用真实官方 ViT-L 权重生成 golden 并完成 C++ parity**
  （`enc_vitl_real` 27 张量、`pred_vitl_real` 16 张量，全部 `max|Δ|=0`；见
  `results/parity_report.md` §4.4、`tools/export_golden_real.py`）。
- 最终验收套件已用 `tools/heavy_run.sh` 串行重跑（`results/run_all/summary.{tsv,md}`，
  含真实权重两条用例与 `--audit` 独立复核），bench 矩阵也串行重跑（`results/bench_summary.md`）。
- 复盘结论：**根因是资源超卖（RAM）而不是代码缺陷**；后续同一台机器上做重负载时，
  只需保证“同一时刻一个 ≥1GB 任务 + 编译 -j8 + 走 heavy_run.sh”，即可避免复发。
