# 长时程多模态智能体 · 零样本多物体抓取：整体任务流程与接口规范

| 项 | 内容 |
|---|---|
| 文档版本 | v2.0（整体任务流程 / 接口冻结版） |
| 日期 | 2026-12-03 |
| 状态 | 待各工作区评审，评审通过后冻结接口 |
| 适用范围 | 多物体零样本识别与抓取；语义慢环（Qwen-VL）+ 物理快环（V-JEPA2-AC + 标量代价头 + 几何安全 + CEM/MPC） |
| 读者 | 慢环/Qwen 组、世界模型与 post-train 组、代价头组、控制规划组、仿真与执行组、集成评测组 |
| 关联材料 | 原《长时程多模态智能体_世界模型MPC方案.docx》；V-JEPA 2 论文（Assran et al., 2025）；`paper_ws/src/v-jepa2`（V-JEPA2-AC C++/LibTorch 复现与真实权重） |

> 本文档回答三个问题：**整体怎么跑、模块之间怎么对接、各工作区交付什么**。
> 所有接口以本文档第 3 节为准；接口变更必须走第 8.4 节的版本流程。

---

## 1. 目标、设计决策与非目标

### 1.1 任务目标

1. **零样本多物体抓取**：给定自然语言指令（如"抓红色杯子"），在包含多个未见物体的场景中完成目标识别、定位、抓取与验证；训练集未出现的物体类别/实例也要能抓。
2. **无 Franka 硬件**：不依赖 Franka 机械臂；先在仿真（MuJoCo / Robosuite / Isaac）验证闭环，再迁移到任意 6/7-DoF + 夹爪的真机；动作/状态走统一的**末端笛卡尔增量接口**。
3. **语义慢环 + 物理快环**：
   - 慢环 Qwen-VL 负责零样本识别/定位、目标选择、抓取点建议、约束、代价权重、进度/失败诊断，**结构化输出**；
   - 快环 V-JEPA2-AC 做 latent 未来预测，冻结 latent 上的**标量头**给出抓取成功概率/进度/属性概率，CEM/MPC 在"可行性过滤 + 标量代价"下规划；
   - 验证器独立判定执行结果，回写任务图/记忆，慢环据此有界更新代价与约束。

### 1.2 关键设计决策（评审时需要确认）

| 编号 | 决策 | 理由 |
|---|---|---|
| D1 | 慢环 = Qwen-VL，低频/事件触发；快环 = V-JEPA2-AC + 标量头 + CEM，控制频率运行 | 大模型不进入高频控制；快环只消费标量 |
| D2 | **目标表示 = 目标物体 crop token + 抓取点几何 + 学习成功头**；不生成"目标关键帧" | 零样本新物体没有现成目标图；生成图不可达/有幻觉 |
| D3 | 文本只用于**选择目标/谓词/权重/约束**，不直接和 latent 算距离 | V-JEPA2 latent 未与文本对齐；维度/语义不可比 |
| D4 | 代价 = **硬可行性过滤 + rank 归一化标量项**（成功概率、进度、属性、碰撞、平滑） | 规避不同量纲/尺度不可比；安全约束不可被权重抵消 |
| D5 | 标量头在**冻结 V-JEPA2 latent** 上训练；patch 级 cross-attention；真实/预测 latent 混合训练 | 数据效率高、毫秒级推理；避免训练/推理分布偏移 |
| D6 | V-JEPA2-AC **post-train** 适配新机械臂：冻结编码器（可加 adapter）、canonical 7 维末端增量、动作条件性验收 | 官方权重仅对 Franka 分布可靠 |
| D7 | 慢环更新**有界、事件触发、影子评估、可回滚**；只改权重/阈值/约束/目标 | 防止代价跳变、安全退化、奖励黑客 |
| D8 | 仿真优先：大规模随机物体 + 脚本/遥操作数据；真机只做小规模校准与最终评测 | 无 Franka / 控制成本；零样本泛化需要大数据 |

### 1.3 非目标（本阶段不做）

- 不训练或微调 Qwen-VL 本身（只做提示/schema/后处理/伪标签）；不要求 Qwen 输出动作或像素关键帧。
- 不做像素级未来帧生成/视频生成；V-JEPA2 只提供 latent 预测（论文 B.3 的解码器未开源，且本方案不需要）。
- 不做端到端可微的"语言→动作"网络；不做安全认证级保证（只做工程安全层）。
- 不在本阶段做多臂协作/移动底盘/多指灵巧手（接口预留 embodiment token 位）。

---

## 2. 总体架构

### 2.1 分层架构

```text
                    ┌────────────────────────────────────────────────────┐
                    │                慢环（低频 / 事件触发）              │
                    │  Qwen-VL：识别/grounding、目标选择、抓取点、       │
                    │  约束、代价权重、阶段、进度、失败诊断（JSON schema）│
                    └───────────────┬────────────────────────────────────┘
                                    │ TargetSpec + CostSpec + TaskState
                    ┌───────────────▼────────────────────────────────────┐
                    │        任务图 / 记忆（结构化状态，外部持久化）      │
                    │  阶段、子目标队列、完成状态、约束集、历史、候选物体 │
                    └───────────────┬────────────────────────────────────┘
                                    │ PlannerRequest
        ┌───────────────────────────▼────────────────────────────────────┐
        │                        快环（控制频率）                          │
        │  ┌──────────────┐   ┌────────────────┐   ┌──────────────────┐  │
        │  │ V-JEPA2-AC   │   │ 标量代价头      │   │ 几何/安全过滤     │  │
        │  │ 世界模型      │──▶│ p_grasp/progress│──▶│ 碰撞/可达/限位   │  │
        │  │ (latent 预测) │   │ /attributes     │   │ (硬约束)         │  │
        │  └──────────────┘   └────────────────┘   └──────────────────┘  │
        │                    CEM / MPC：候选动作 → rollout → J → top-k     │
        └───────────────────────────┬────────────────────────────────────┘
                                    │ Action (7D EE delta) + safety flags
                    ┌───────────────▼────────────────────────────────────┐
                    │  执行适配层（仿真 / 真机：operational-space 控制器） │
                    └───────────────┬────────────────────────────────────┘
                                    │ 观测 + 状态
                    ┌───────────────▼────────────────────────────────────┐
                    │ 验证器：Qwen-VL + 状态/几何/抬升检查 → VerifierResult │
                    └───────────────┬────────────────────────────────────┘
                                    │ 成功/失败/进度/失败原因
                                    └──▶ 写回任务图/记忆；触发慢环更新
```

### 2.2 时间尺度与延迟预算

| 环路 | 触发 | 目标延迟 | 备注 |
|---|---|---|---|
| 快环（世界模型 + 头 + CEM） | 每个控制步 | ≤ 50 ms（GPU，批量化） | CPU 上 ViT-g 单步约 11 s，**实时必须 GPU**；可用 action repeat 降频 |
| 执行 | 每个动作 | 与低层控制器同频 | 阻塞控制：等上一条动作完成再发下一条 |
| 验证器 | 每次抓取尝试后 | ≤ 1 s | Qwen 调用可异步；状态/几何检查毫秒级 |
| 慢环 Qwen | 阶段切换/进度停滞/失败/约束冲突/固定间隔 | 0.5–3 s（异步） | 不阻塞快环；结果写入任务状态后由下一控制步生效 |
| 慢环更新（权重/约束/阈值） | 事件 + 影子评估通过 | 秒级~分钟级 | 有界、可回滚、版本化 |

---

## 3. 模块与接口契约（协作核心）

> 约定：所有 JSON 字段使用 `snake_case`；长度单位 **米**；角度 **弧度**；时间戳为 Unix 秒（float）；
> 坐标默认 **机器人基座坐标系 `base`**；RGB 为 `uint8 [H,W,3]`，深度为 `float32 [H,W]`（米）。
> 动作约定见附录 C。所有服务必须提供 `GET /health`、`GET /version`、`GET /schema`。

### 3.1 通用数据模型

#### 3.1.1 Observation

```json
{
  "timestamp": 1764580000.123,
  "rgb": "shared://episodes/000001/obs/rgb/000123.png",
  "depth": "shared://episodes/000001/obs/depth/000123.npy",
  "camera": {
    "intrinsics": [[fx,0,cx],[0,fy,cy],[0,0,1]],
    "T_base_camera": [[...4x4...]]
  },
  "robot": {
    "ee_pose": [x, y, z, roll, pitch, yaw],
    "ee_velocity": [vx, vy, vz, wx, wy, wz],
    "gripper": 0.42,
    "joint_positions": [ ... ],
    "joint_limits_ok": true
  }
}
```

说明：
- `ee_pose` 7 维：位置 3 + 欧拉角（xyz，弧度）3 + 夹爪开合 1（0=闭合，1=张开），与 V-JEPA2-AC 官方数据口径一致；
- 若相机无标定/无深度：`depth`、`camera` 可为空，但碰撞/抓取点 3D 化需在仿真或标定后补齐（见 3.5.3）。

#### 3.1.2 Action（canonical）

```json
{"delta_xyz": [dx, dy, dz], "delta_euler": [dr, dp, dyaw], "delta_gripper": dg}
```

- 共 7 维；`delta_xyz` 单位米、`delta_euler` 弧度、`delta_gripper` 为开合增量；动作限幅由安全层给出；
- **所有机械臂适配器负责把本机动作映射到/从该 7 维 canonical 空间**（见 D6 与附件 C）。

#### 3.1.3 TargetSpec（慢环 → 规划）

```json
{
  "target_id": "obj_003",
  "description": "红色的杯子",
  "bbox": [x, y, w, h],
  "mask": "shared://episodes/000001/target/obj_003_mask.png",
  "attributes": {"color": "red", "shape": "cup", "graspable": true},
  "grasp_type": "top",
  "grasp_point_2d": [u, v],
  "grasp_point_3d": [x, y, z],
  "approach_dir": [0, 0, -1],
  "confidence": 0.86,
  "source": "qwen-vl"
}
```

- `grasp_point_3d` 可为 null（无深度/无标定），此时快环用 2D 点 + 相机模型或退回纯成功头；
- `mask` 为二值 PNG（目标物体），用于属性头目标 token、碰撞避让和验证；
- **不提供"目标抓取图像"**；如需 AC 的 `J_goal` 辅助项，走 3.1.4 的可选 `goal_image`（检索式，非生成）。

#### 3.1.4 CostSpec（慢环可调参数）

```json
{
  "phase": "approach",
  "weights": {"approach": 0.30, "grasp": 0.55, "constraint": 0.15,
              "smooth": 0.05, "uncertainty": 0.05},
  "thresholds": {"p_grasp_min": 0.55, "max_energy_z": 2.5, "collision_margin_m": 0.02},
  "hard_constraints": {
    "reachability": true, "joint_limits": true, "velocity_limits": true,
    "avoid_masks": ["obj_001", "obj_002"], "keep_gripper_open": true
  },
  "success_criteria": {"target_in_gripper": true, "min_lift_m": 0.05, "no_collision": true},
  "goal_image": null,
  "updated_by": "slow_loop",
  "version": 7
}
```

- 权重/阈值只能在慢环给定的**上下界**内更新（见 6.3）；
- `goal_image` 仅在检索到真实参考帧时非空，作为可选 `J_goal`，**不能由生成模型产生**。

#### 3.1.5 VerifierResult

```json
{
  "attempt_id": "att_000021",
  "target_id": "obj_003",
  "success": true,
  "subgoal": "grasp_cup",
  "progress": 0.72,
  "failure_code": null,
  "confidence": 0.91,
  "evidence": {"qwen_vl": true, "gripper_closed": true, "object_lifted_m": 0.07,
               "wrong_object": false, "collision": false},
  "timestamp": 1764580002.5
}
```

`failure_code` 枚举：`RECOGNITION_ERROR`、`TARGET_LOST`、`APPROACH_FAILED`、`GRASP_MISS`、`SLIP`、`COLLISION`、`WRONG_OBJECT`、`TIMEOUT`、`SAFETY_STOP`、`UNKNOWN`。

#### 3.1.6 HeadOutputs（快环标量头）

```json
{
  "p_grasp": 0.63,
  "progress": 0.48,
  "attributes": {"target_in_gripper": 0.12, "gripper_contact": 0.71,
                 "object_lifted": 0.05, "collision_risk": 0.03},
  "uncertainty": {"p_grasp_std": 0.08, "ensemble_disagreement": 0.05},
  "model_version": "heads_v0.3+calib_v2"
}
```

#### 3.1.7 EpisodeRecord（数据/训练格式）

```text
episode_000001/
  meta.json                      # task, instruction, objects, camera, embodiment, split
  obs/rgb/000000.png ...         # T 帧
  obs/depth/000000.npy ...       # 可选
  state/ee.npy                   # [T,7] float32
  state/gripper.npy              # [T,1]
  action.npy                     # [T-1,7] float32（canonical）
  target/mask_<obj_id>/...       # 每帧目标物体 mask（可选）
  labels/success.npy             # [T] 0/1（该 attempt 内）
  labels/progress.npy            # [T] 0..1
  labels/attributes.jsonl        # {frame, target_in_gripper, gripper_contact,...}
  verifier.json                  # 最终 VerifierResult
```

#### 3.1.8 LatentCache（训练复用）

`.npz`：`z_true [T,N,D] float16`、`z_pred [T,N,D] float16`、`meta`（encoder 版本、normalize=True、weights sha256、图像尺寸/裁剪参数、hash）。缓存必须带 **encoder/权重 hash**，不同版本不混用。

### 3.2 慢环 Qwen-VL 服务（Workstream A 交付）

**接口**：`POST /slow_loop/evaluate`

请求：
```json
{
  "instruction": "把红色杯子抓起来放到左边盘子里",
  "observation": { "...3.1.1..." },
  "task_state": { "...3.3..." },
  "object_candidates": [
    {"id": "obj_001", "bbox": [..], "mask": "shared://...", "attrs": {...}, "confidence": 0.8}
  ]
}
```

响应（等价于 TargetSpec + CostSpec + 诊断）：
```json
{
  "phase": "approach",
  "target": { "...3.1.3..." },
  "cost": { "...3.1.4..." },
  "task_update": {"completed": ["locate_objects"], "next_subgoal": "grasp_cup",
                  "progress": 0.15, "failure_reason": null},
  "need_replan": false,
  "confidence": 0.88,
  "diagnostics": {"grounding": "qwen", "mask_iou_estimate": 0.81}
}
```

要求：
- 输出必须通过 JSON Schema 校验（`schemas/slow_loop.schema.json`），失败则重试/降级；
- 无目标物/低置信度时返回 `target: null` + `need_clarification`，不得编造；
- 超时（默认 3 s）→ 返回上一版缓存结果 + `stale=true`，快环继续用旧目标但触发重新识别；
- 慢环只写 `CostSpec`/`TargetSpec`，不直接写动作。

### 3.3 任务图与记忆（Workstream A/E 共管）

```json
{
  "task_id": "task_0007",
  "instruction": "把红色杯子抓起来",
  "nodes": [
    {"id": "locate_objects", "status": "done", "pre": [], "post": ["target_visible"]},
    {"id": "grasp_cup", "status": "in_progress", "pre": ["target_visible"], "post": ["cup_in_gripper"]},
    {"id": "move_cup", "status": "pending", "pre": ["cup_in_gripper"], "post": ["cup_at_goal"]}
  ],
  "target_queue": ["obj_003"],
  "completed_targets": [],
  "constraints": {"avoid": ["obj_001", "obj_002"], "workspace": [[..]]},
  "history": [{"timestamp": ..., "event": "grasp_attempt", "attempt_id": "att_000021"}],
  "updated_at": 1764580002.5
}
```

规则（原方案已强调，这里落成契约）：
- 只有验证器 `success=true` 才能把节点置为 `done`；Qwen 自述不算数；
- 任务图/记忆持久化到 `shared://tasks/<task_id>/state.json`，版本号单调递增（CAS 写入，防并发覆盖）；
- `target_queue` 支持多物体顺序抓取；每完成一个物体由验证器 + 慢环移出队列；
- 记忆保存最近 N 次尝试的 `VerifierResult` 与关键帧引用，供 Qwen 诊断与检索式 goal 使用。

### 3.4 规划接口（任务图 → 快环）

**接口**：`POST /planner/step`

请求：
```json
{
  "observation": { "...3.1.1..." },
  "target": { "...3.1.3..." },
  "cost": { "...3.1.4..." },
  "context": {"attempt_id": "att_000021", "phase": "approach",
              "history_frames": ["shared://.../000121.png", "shared://.../000122.png"]}
}
```

响应：
```json
{
  "action": {"delta_xyz": [0.01, 0.0, -0.02], "delta_euler": [0,0,0], "delta_gripper": 0.0},
  "diagnostics": {"p_grasp": 0.58, "progress": 0.44, "uncertainty": 0.06,
                  "energy_terms": {"approach": 0.12, "grasp": 0.36, "collision": 0.0},
                  "feasible_candidates": 176, "cem_iters": 5},
  "safety": {"ok": true, "fallback": null}
}
```

约束：
- 请求超时 100 ms（GPU）；超时返回上一动作的"保持/回退"安全动作（`safety.fallback != null`）；
- `action` 必须满足限幅（速度/加速度/工作空间），由安全层最终裁剪，不接受越权动作。

### 3.5 快环组件

#### 3.5.1 世界模型适配器（V-JEPA2-AC，Workstream B 交付）

接口（内部，Python 服务或 C++ 绑定）：
```text
encode(frames: [B,T,H,W,3]) -> z: [B,T,N,D]
predict_next(z_context, actions:[B,T-1,7], states:[B,T-1,7]) -> z_next:[B,T-1,N,D]
```

- 复用现有 `paper_ws/src/v-jepa2` 的 C++ `vjepa2_encode` / `vjepa2_ac` 与其权重格式；新臂 post-train 后导出同一格式；
- 服务必须暴露 `/health`、`/version`、`/schema`，返回权重 hash、编码器版本、动作/状态约定；
- **CPU 基准参考**：ViT-g AC 单步约 11 s/步（本机 CPU，见 `results/perf.md`）→ 快环必须 GPU + batch；无 GPU 时只做离线验证。

#### 3.5.2 标量代价头（Workstream C 交付）

接口：
```text
score(z_cur:[B,N,D], z_goal_or_target:[B,M,D], z_pred:[B,N,D],
      states:[B,7], gripper:[B,1], qwen_cond:[B,K]) -> HeadOutputs[B]
```

- 模型文件：`shared://models/heads/<version>/head.pt` + `calibration.json`（温度/isotonic + 阈值）；
- 输入含**目标物体 crop token**（`z_goal_or_target`），不是类别 embedding；支持 patch cross-attention；
- 推理延迟目标：≤ 5 ms/批（GPU）；
- 训练/推理都必须做 `LayerNorm`，并记录 encoder hash。

#### 3.5.3 几何/安全过滤（Workstream D 交付）

接口：
```text
check(observation, target, action_sequences) -> feasibility_mask[B], reasons[B]
```

实现要点：
- 运动学可达（IK 检查）、关节/速度/加速度限位；
- 碰撞：目标物体以外的 Qwen mask → 深度/点云 → 场景碰撞体；无深度时用保守工作空间约束；
- 抓取点 3D 化：`grasp_point_2d + depth/intrinsics + T_base_camera → grasp_point_3d`；不可得时退化为 2D + 成功头；
- 输出只做硬过滤/回退，不参与代价加权（D4）；
- 真实机器人必须有独立急停/力矩保护，软件安全层不能替代硬件安全。

#### 3.5.4 CEM / MPC（Workstream C 交付）

参数（可在 `configs/planner.yaml` 调整，慢环只能改给定范围）：
```yaml
horizon: 1            # 先 1，稳定后 2-3
samples: 128-400      # 视 GPU 预算
topk: 8-20
iters: 4-8
action_l2_ball: 0.075 # 与论文一致；新臂按动作归一化调整
action_repeat: 1-2
```

代价（见附录 B）：

```text
J = 1[feasible] * (
      w_approach * rank(d_ee_to_grasp)
    + w_grasp    * (-log p_grasp)
    + w_progress * (1 - progress)
    + w_attr     * (1 - p_attr_required)
    + w_constraint * collision_penalty(soft)   # 硬碰撞走 feasibility
    + w_smooth   * smoothness
    + w_uncertainty * uncertainty
)
```

- 所有项先做 **rank/z-score 归一化**，再乘慢环权重；权重有上下界；
- CEM 的初始分布建议用记忆检索的 warm start（成功轨迹的动作均值/方差）；
- 每个控制步只执行第一步，重新编码/重新规划（MPC 闭环）。

### 3.6 执行适配层（Workstream E 交付）

接口：
```text
step(action_canonical) -> observation;  reset(task);  emergency_stop()
```

- 仿真：MuJoCo / Robosuite / Isaac（优先 Robosuite，含 Franka/UR5 等模型，可渲染 RGB + 状态）；
- 真机：operational-space 控制器把 canonical 7 维末端增量转换为关节指令；阻塞控制；
- 适配器负责：动作限幅、状态回读（ee_pose/gripper）、时间同步、异常上报；不负责规划。

### 3.7 验证器（Workstream A/E 交付）

接口：`POST /verifier/check`

输入：执行前后 Observation、目标 TargetSpec、`attempt_id`；输出 VerifierResult（3.1.5）。

多源证据（至少两路一致）：
1. Qwen-VL 图像问答（"目标物体是否在夹爪中/是否被抬起/是否为空抓"）；
2. 状态/几何（夹爪闭合、末端抬升高度、目标 mask 位移/遮挡变化）；
3. （可选）深度/触觉/称重。

规则：
- 验证器是任务图推进的**唯一依据**；Qwen 慢环自述不算；
- 误抓检测：目标 mask 未动而其他物体移动 → `WRONG_OBJECT`；
- 失败时输出枚举 `failure_code` 用于慢环归因与更新。

### 3.8 跨工作区传输与契约测试

推荐：**Python 服务 + JSON over HTTP/gRPC**；真机侧可加 ROS2 话题（可选，不强制）。

| 组件 | 端点/话题 | 方向 | 超时 | 失败策略 |
|---|---|---|---|---|
| Qwen 慢环 | `POST /slow_loop/evaluate` | 任务图 → Qwen | 3 s | 返回 stale 缓存 + 触发重识别 |
| 任务图 | `GET/PUT /task/{id}/state` | 全组件 ↔ 存储 | 200 ms | CAS 重试 |
| 规划 | `POST /planner/step` | 任务图 → 快环 | 100 ms | 安全回退动作 |
| 世界模型 | `POST /world_model/predict` | 规划 → WM | 50 ms | 降级用缓存/回退 |
| 头 | `POST /heads/score` | 规划 → 头 | 20 ms | 降级只用几何/失败安全 |
| 验证器 | `POST /verifier/check` | 任务图 → 验证 | 1 s | 标记 UNKNOWN，请求慢环 |

**契约测试**（集成工作区负责）：`tests/contract/` 下提供：
- 各 schema 的 JSON 样例（合法/非法）；
- mock 服务（Qwen mock、WM mock、heads mock）供解耦开发；
- 一键测试 `pytest tests/contract -q`，任何工作区改接口后必须过；
- 版本协商：请求头 `X-API-Version: 2.0`，不兼容变更升 major。

---

## 4. 模型与训练规格

### 4.1 V-JEPA2-AC post-train（Workstream B）

#### 4.1.1 数据与输入

- 输入：连续帧（建议 T=8–16，与官方 AC 训练一致）、canonical 7 维动作、7 维末端状态、夹爪状态；
- 新臂数据 + DROID 子集 replay（防遗忘）；每台机器人/相机/夹爪一个 `embodiment_id`；
- 相机固定/可标定；训练与部署同视角；目标图像仅用于评测/可选 goal 检索，不参与 post-train 输入。

#### 4.1.2 训练 recipe

- 冻结 V-JEPA2 编码器（基线）；若视觉域差异大，加 LoRA/adapter（对比实验）；
- 损失：teacher-forcing L1（Eq.2 形式，T=15）+ 两步 rollout L1（官方实现），表征做 `LayerNorm`（`normalize_reps=True`）；
- 可选：action-contrastive/counterfactual 辅助损失（同观测不同动作 → 预测不同）；
- 动作/状态**逐机器人归一化**（均值/方差写入 checkpoint meta；部署必须同参数）；
- 训练完成后导出 C++ manifest（`tools/export_weights.py` 路径），C++ 与 PyTorch 做逐元素 parity（目标 max|Δ|=0 或 rel-L2<1e-4），记录 `results/parity_report.md`。

#### 4.1.3 验收门（必须过才能进集成）

| 检查 | 指标 | 门槛 |
|---|---|---|
| 动作条件性 | 同观测不同动作，预测 latent 的差异 / 动作排序相关性 | 明显高于"忽略动作"基线（具体阈值由 B/C 组定，建议 top-1 排序 >70%） |
| 短期预测 | 1-step / 2-step latent L1、cos | 优于 copy-current 与上下文均值基线 |
| 数值一致性 | C++ vs PyTorch | h 逐元素一致；pred rel-L2 ≤ 1e-4 |
| 规划可行性 | 仿真短时程抓取成功率 | 优于随机动作/纯几何基线（M2 门槛） |

### 4.2 标量代价头（Workstream C）

#### 4.2.1 架构

- 输入：`LN(z_t)` patch tokens、目标物体 crop tokens `u`、`LN(ẑ_{t+H})`、末端状态/夹爪、Qwen 条件 `c`；
- 主干：2–4 层 cross-attention（Q=当前/预测 patch，K/V=目标物体 token），池化后接 MLP；
- 头：`p_grasp`（sigmoid）、`progress`（sigmoid+Huber）、属性多标签（sigmoid）、可选异方差/集成；
- Qwen 条件通过 FiLM/AdaLN 注入，不做文本-latent 距离。

#### 4.2.2 训练

- 标签：仿真成功/失败、抬升高度、进度（1−t/T）、抓取点/接触、属性；真机验证器/Qwen 伪标签；
- 损失：focal BCE + Huber + 单调正则 + 实例对比（可选）+ 属性 BCE + 校准；
- 混合训练：50% 真实 `LN(z_{t+H})` + 50% 模型预测 `LN(ẑ_{t+H})`（用当前 AC 模型 rollout 生成）；
- 数据划分：按**物体类别/场景/相机**留出；训练类别 ≠ 测试类别（零样本）；
- 校准：held-out 上 temperature scaling/isotonic，产出 `calibration.json`；ECE 报告；
- 数据量建议：pooled MLP 1k–10k 帧；cross-attention 10k–100k 帧（仿真可批量生成）。

#### 4.2.3 验收门

| 检查 | 指标 | 建议门槛 |
|---|---|---|
| 成功预测 | AUC / AP | 留出物体 AUC ≥0.85（M2 目标，最终以数据为准） |
| 校准 | ECE / Brier | ECE ≤0.10 |
| 进度 | MAE / Spearman | MAE ≤0.15，ρ≥0.6 |
| 规划增益 | 用头 vs 不用头成功率 | 显著提升（统计检验） |
| 跨本体 | 新相机/新臂退化 | 记录并给出校准方案 |

### 4.3 Qwen-VL 慢环使用规范（Workstream A）

- 模型：Qwen2.5-VL / Qwen3-VL（按部署算力选择 3B/7B）；服务独立部署，异步调用；
- 能力：
  1. 开放词汇检测/grounding（输出 bbox/mask/属性/置信度）；
  2. 目标选择（指令 → 目标物体；多物体歧义时请求澄清）；
  3. 抓取点/抓取方式建议（2D 点 + top/side）；
  4. 约束（避让物体、夹爪状态、顺序）与代价权重（结构化）；
  5. 验证（抓取后问答）与失败归因；
- 伪标签：对无标注真机数据，用 Qwen 生成 mask/属性/阶段标签，经置信度过滤 + 一致性（多视角/多帧）后用于头训练；
- **禁止**：Qwen 直接输出动作、直接和 latent 计算数值距离、生成目标关键帧（可检索真实帧）。

### 4.4 模型/数据登记

- 所有模型、头、校准文件、数据集、latent cache 必须有 `manifest.json`：版本、sha256、训练日期、数据划分、指标、依赖的 encoder hash；
- 存放：`shared://models/...` 与 `shared://datasets/...`；本仓库 `configs/registry.yaml` 记录指针；
- 任何评测结果必须引用 manifest 版本，禁止"最新文件"隐式引用。

---

## 5. 数据与标注管线

### 5.1 仿真数据（优先，Workstream E）

- 环境：MuJoCo / Robosuite / Isaac Sim（建议 Robosuite，动作/状态/RGB 可直接导出）；
- 物体：YCB、ShapeNet、随机几何体；每场景 2–8 个物体，随机位姿/堆叠/遮挡；
- 采集策略：脚本抓取 + 少量遥操作；覆盖成功、失败、重试、误抓、碰撞；
- 随机化：相机位姿/焦距、光照、背景纹理、桌面材质、物体颜色/尺度；
- 标注：成功/失败、抬升高度、抓取点、接触、碰撞、进度、目标 mask；
- 规模目标：≥2k 物体实例、≥50k episodes（可分阶段）；发布 dataset manifest。

### 5.2 真机数据（Workstream E + A）

- 小规模（每臂 50–200 episodes）：用于头校准 + AC post-train 校准 + 真机评测；
- 采集协议：固定相机/标定、阻塞控制、每 episode 记录 VerifierResult；
- 无标注数据用 Qwen 伪标签 + 验证器标签；人工只审核高价值失败样本。

### 5.3 数据/评测划分

| split | 用途 | 约束 |
|---|---|---|
| train | AC post-train / 头训练 | 物体类别、场景、相机与 test 不重叠 |
| val | 校准/早停 | 同上 |
| test_seen | 同分布评测 | 见过的物体类别 |
| test_unseen_obj | **零样本物体** | 未出现的类别/实例 |
| test_unseen_scene | 新场景/新相机 | 验证泛化 |
| test_multi | 多物体顺序抓取 | 目标任务组合 |

划分清单必须写入 dataset manifest（可复现）。

---

## 6. 在线运行流程

### 6.1 状态机

```text
IDLE
  └─(指令到达)→ RECOGNIZE（Qwen 检测/识别全部候选物体）
       └→ SELECT_TARGET（Qwen/任务图选择目标 + 抓取点 + 约束）
            └→ APPROACH（快环：接近抓取点）
                 └→ ALIGN（快环：对准/姿态调整）
                      └→ CLOSE（闭合夹爪）
                           └→ LIFT（抬升）
                                └→ VERIFY（验证器）
                                     ├─ success → NEXT_TARGET / DONE
                                     └─ fail → RECOVER（Qwen 诊断 + 慢环更新）
```

每个状态都允许触发慢环（事件/超时/停滞/约束冲突）；慢环返回后从当前状态继续，不重置整个任务。

### 6.2 快环伪代码

```python
while phase != DONE:
    obs = execution.get_observation()
    spec = task_state.current_target_and_cost()

    # 1) 采样/约束投影
    candidates = cem_propose(spec, memory)           # warm start + 限制 L1 球
    # 2) 世界模型 rollout（批量）
    z_pred = world_model.predict(obs, candidates)    # [B, T, N, D]
    # 3) 硬可行性过滤
    feasible, reasons = safety.check(obs, spec, candidates, z_pred)
    # 4) 标量头打分
    heads = cost_heads.score(obs, spec, z_pred)
    # 5) rank 归一化 + 代价
    J = build_cost(feasible, heads, obs, candidates, spec)
    # 6) CEM 更新（4–8 轮）
    candidates = cem_update(candidates, J)
    # 7) 执行第一步（安全层最终裁剪）
    action = safety.clip(candidates.best[0])
    obs_next = execution.step(action)
    # 8) 验证/状态推进（事件触发）
    if attempt_finished:
        verifier_result = verifier.check(obs, obs_next, spec)
        task_state.update(verifier_result)
```

### 6.3 慢环更新规则（有界）

| 更新对象 | 触发 | 允许范围 | 安全措施 |
|---|---|---|---|
| 目标/抓取点 | 识别失败、目标丢失、误抓 | 仅从 Qwen 候选/记忆检索中选 | 可达性预检查；变更记录 |
| 代价权重 `w` | 阶段切换、连续失败 | ±20%/次，总区间由 config 给定 | 影子评估 + 回滚 |
| 硬约束阈值 | 碰撞/超界后 | 只收紧安全项；放松需人工确认 | 版本化 + 审计日志 |
| 校准时/阈值 | 验证器数据累积 | temperature ∈ [0.5,2]，阈值有界 | held-out 验证 ECE 不升 |
| 任务图/子目标 | 失败归因/完成 | 增删节点需验证器证据 | 版本化、可回放 |

规则：**慢环不在控制步内同步调用**；更新写入 `task_state` 后下一控制步生效；更新必须记 `version` 与 `reason`，支持回滚到上一版本。

### 6.4 失败恢复矩阵（示例）

| failure_code | 快环动作 | 慢环动作 |
|---|---|---|
| RECOGNITION_ERROR / TARGET_LOST | 停止接近，回到安全位 | 重新 grounding、更新目标/置信度 |
| APPROACH_FAILED | 重试策略（换抓取点/换角度） | 更新 grasp point/约束 |
| GRASP_MISS | 打开夹爪、退回预抓取位 | 调整抓取方式/权重 |
| SLIP | 停止抬升、重新抓 | 降低抬升速度、更新抓取点 |
| COLLISION | 急停/回退 | 更新避让 mask/安全阈值（只收紧） |
| WRONG_OBJECT | 放置回原处 | 更新目标选择/验证器阈值 |
| TIMEOUT / SAFETY_STOP | 安全动作/人工接管 | 慢环复盘、记录 |

---

## 7. 评测与验收

### 7.1 指标

| 维度 | 指标 | 目标（M5 验收待定基线） |
|---|---|---|
| 零样本识别 | 目标 grounding 准确率、mask IoU、目标选择正确率 | 见各工作区门 |
| 抓取 | **未见物体抓取成功率**、误抓率、碰撞率、平均尝试次数 | 相对基线显著提升 |
| 头质量 | AUC/AP、ECE/Brier、进度 MAE/Spearman、属性 mAP | 4.2.3 门槛 |
| 规划增益 | 用头 vs 只用 latent L1 vs 随机/纯几何 | 统计显著 |
| 长时程/多物体 | 多物体任务完成率、子目标完成率、重规划次数 | 见 M4 |
| 系统 | 控制频率、规划延迟、Qwen 调用次数/延迟 | 满足 2.2 预算 |
| 安全 | 约束违反率、碰撞率、人工接管率 | 不高于基线 |

### 7.2 基线与消融

基线：
1. 纯几何抓取（无学习头）；2. V-JEPA2-AC 原版（目标图 latent L1，无头/无 Qwen 调制）；3. Qwen 关键帧 + MPC（对照，验证"不生成关键帧"的必要性）；4. 无慢环（固定权重）；5. 本方案完整版。

消融：
- 目标物体 token 有无；patch-attention vs 全局池化；真实/预测 latent 混合；Qwen 条件 FiLM；硬约束 vs 软代价；慢环更新开/关；post-train 冻结 vs adapter；warm start vs 随机 CEM。

### 7.3 验收门（里程碑）

| 里程碑 | 验收 |
|---|---|
| M0 | 接口 schema + mock + 契约测试全过（无需硬件） |
| M1 | Qwen 慢环识别/grounding 在静态多物体图上达标；头 v0 AUC/ECE 达标；WM 服务可调用 |
| M2 | 仿真单物体抓取闭环；零样本物体集成功率 > 基线 |
| M3 | 新臂 post-train 过动作条件性 + 规划可行性；多头 patch 版达标 |
| M4 | 多物体顺序抓取 + Qwen 调制 + 慢环更新；消融完成 |
| M5 | 真机/新臂迁移 + 完整评测报告；安全指标达标 |

统计：每任务 ≥20 次尝试、≥3 随机种子（仿真）；报告均值±95% CI；真机按可用样本量报告。

---

## 8. 分工、里程碑与协作规则

### 8.1 工作流划分（Workstreams）

| 工作区 | 范围 | 主要交付 | 对外接口 |
|---|---|---|---|
| **A 慢环/Qwen** | Qwen-VL 服务、grounding、schema、伪标签、验证器语义部分 | `qwen_slow_loop` 服务、prompts、schema、伪标签工具 | `/slow_loop/evaluate`、`/verifier/check`（语义） |
| **B 世界模型/post-train** | V-JEPA2-AC 适配、新臂 post-train、权重导出、数值 parity | AC 服务、post-train 脚本、权重/card、parity 报告 | `/world_model/predict` |
| **C 代价头/规划** | 标量头训练/校准、CEM/MPC、代价归一化 | 头模型、规划器、配置 | `/heads/score`、`/planner/step` |
| **D 几何/安全** | 标定、3D 抓取点、碰撞/可达/限位过滤、安全回退 | 安全层服务、标定工具 | `/safety/check` |
| **E 仿真/数据/执行** | 仿真环境、数据采集、Episode 格式、执行适配器、验证器几何部分 | 数据集、仿真闭环、机器人适配器 | `execution.step/reset`、`/verifier/check`（状态） |
| **F 集成/评测** | 契约测试、端到端集成、评测基准、报告 | 集成 demo、评测报告、CI | 全部 |

### 8.2 RACI（简版）

| 事项 | A | B | C | D | E | F |
|---|---|---|---|---|---|---|
| 接口 schema/契约 | C | C | C | C | C | **A/R** |
| Qwen 慢环 | **R** | I | C | I | C | A |
| AC post-train | I | **R** | C | I | C | A |
| 头训练/校准 | C | C | **R** | I | C | A |
| 安全层 | I | C | C | **R** | C | A |
| 仿真数据/执行 | I | C | C | C | **R** | A |
| 端到端评测 | C | C | C | C | C | **R** |

### 8.3 里程碑与依赖

```text
M0 接口冻结 ─┬─▶ M1 慢环/头/WM 单模块就绪 ─┬─▶ M2 仿真单物体闭环
              │                              ├─▶ M3 新臂 post-train + 多头
              │                              └─▶ M4 多物体+慢环更新
              └──────────────────────────────▶ M5 真机迁移/最终评测
```

- M0 必须先于所有编码：schema 冻结 + mock + 契约测试；
- M1 依赖 M0；M2 依赖 M1 的 A/B/C/D；M3 依赖 B（新臂数据由 E 提供）；M4 依赖 M2/M3；M5 依赖 M4。
- 建议周期（可调整）：M0 1 周、M1 2 周、M2 2 周、M3 2 周、M4 2 周、M5 3 周。

### 8.4 协作规则

1. **仓库/目录**：见附录 F；每个工作流独立目录，**不跨目录写文件**；共享区只读。
2. **接口变更**：先改 `schemas/` + 契约测试 → 评审 → 升版本；不兼容升 major，所有服务同步升级。
3. **分支/PR**：`feat/<workstream>-<topic>`；PR 必须过契约测试 + 相关单测；至少 1 名其他工作区 reviewer。
4. **数据/模型版本**：只用 manifest 引用；禁止隐式"最新"路径；数据集/权重变更通知全员。
5. **复现**：每个里程碑产物附 `reproduce.sh` 或 notebook；报告含 seed、版本、硬件、延迟。
6. **同步节奏**：每周一次跨工作区同步（接口/风险/数据）；阻塞项进 issue 看板，24h 内响应。
7. **安全红线**：真机测试必须有人在场 + 急停；软件安全层不得替代硬件安全；违反安全阈值的更新一律回滚。

---

## 9. 风险登记表

| 风险 | 影响 | 概率 | 对策 | 责任 |
|---|---|---|---|---|
| Qwen grounding 错误/幻觉 | 抓错物体、目标不可达 | 中 | mask/几何校验、多帧一致性、置信度阈值、失败重识别 | A/D |
| 零样本物体上头过拟合类别 | 新物体成功率低 | 中高 | 目标 token 不带类别、类别留出、实例对比、仿真大规模随机化 | C/E |
| 无目标抓取图像，AC `J_goal` 不可用 | 规划缺少吸引项 | 高 | 成功头 + 几何接近为主；检索式 goal 辅助 | C/B |
| AC 新臂域偏移 | 预测失真、规划失败 | 高 | post-train + adapter、动作条件性验收、仿真先行 | B/E |
| 头被 MPC 利用（假高概率） | 误抓/空抓 | 中 | 独立验证器、属性头交叉、不确定性惩罚、硬约束 | C/F |
| 无深度/标定误差 | 3D 抓取点/碰撞不准 | 中 | 标定流程、保守工作空间、深度相机优先 | D/E |
| 延迟超预算（CPU/大模型） | 快环不可用 | 高 | GPU、批量、action repeat、异步慢环、模型量化 | B/C/F |
| 慢环更新导致代价震荡/不安全 | 行为退化 | 中 | 有界更新、影子评估、版本化、回滚、人工确认 | A/F |
| 仿真-真机差距 | 迁移失败 | 高 | 域随机化、真机小样本校准、分阶段验收 | E/F |
| 接口漂移 | 集成返工 | 中 | schema 冻结 + 契约测试 + 版本协商 | F |

---

## 10. 附录

### A. JSON Schema 文件清单（M0 交付）

```text
schemas/
  common.schema.json          # Observation/Action/State
  slow_loop_request.schema.json
  slow_loop_response.schema.json
  target_spec.schema.json
  cost_spec.schema.json
  verifier_result.schema.json
  head_outputs.schema.json
  planner_request.schema.json
  planner_response.schema.json
  task_state.schema.json
  episode_meta.schema.json
```

### B. 代价归一化与公式

```text
rank01(x) = rank_percentile(x among candidates)          # 0..1
z(x)      = (x - mean_candidates) / (std_candidates + eps)

J = feasible_mask * (
      w_approach * rank01(d_ee_grasp)
    + w_grasp    * (-log(clamp(p_grasp, 1e-4, 1)))
    + w_progress * (1 - progress)
    + w_attr     * (1 - p_attr_required)
    + w_smooth   * rank01(smoothness)
    + w_uncertainty * rank01(uncertainty)
)
```

- `feasible_mask`：几何/运动学/碰撞硬过滤；
- 权重 `w` 由慢环在 `configs/planner.yaml` 给定范围内更新；
- `p_grasp` 必须经校准（temperature/isotonic），校准参数版本写入 HeadOutputs。

### C. Canonical 动作/状态约定

- 坐标系：机器人基座 `base`；相机标定 `T_base_camera`；
- 状态：`[x,y,z,roll,pitch,yaw,gripper]`（米/弧度/0..1）；
- 动作：`[Δx,Δy,Δz,Δroll,Δpitch,Δyaw,Δgripper]`（米/弧度/增量）；
- 与 V-JEPA2-AC 官方口径一致（extrinsic Euler xyz、动作由相邻状态差分）；适配器负责 quaternion/rotvec ↔ Euler 转换并处理角度包裹；
- 限幅：由机器人适配器/安全层给出，训练数据也应按相同限幅归一化。

### D. 契约测试清单（M0 必须全过）

- [ ] 每个 schema 有合法/非法样例，非法样例必须被拒绝；
- [ ] mock 服务端可启动，返回固定结果，端到端链路可跑通（无真实模型/硬件）；
- [ ] 版本协商：错误 major 版本被拒绝并返回明确错误码；
- [ ] 超时/失败策略：Qwen 超时→stale；WM 超时→安全回退；验证器失败→UNKNOWN；
- [ ] 数据/模型 manifest 必填字段校验；
- [ ] Episode 格式加载器对样例数据可读，字段形状/类型符合 3.1.7。

### E. 术语表

| 术语 | 含义 |
|---|---|
| latent | 编码器对每个 patch 输出的高维向量（ViT-L 1024 / ViT-g 1408 维） |
| latent 空间 | 所有 latent 构成的空间；训练/规划距离在此度量 |
| 标量头 | 把 latent 映射为概率/进度/属性等标量的轻量模型 |
| TargetSpec | 慢环给出的目标物体/抓取点/约束/权重结构化描述 |
| VerifierResult | 独立验证器的成功/失败/进度/证据 |
| CEM/MPC | 交叉熵方法优化动作序列；滚动时域执行第一步 |
| canonical action | 统一 7 维末端增量动作接口 |
| embodiment_id | 机器人/夹爪/相机组合标识，用于 post-train 与头条件 |

### F. 建议目录结构（跨工作区共享仓库）

```text
world_model_agent/
├── docs/
│   └── 长时程多模态智能体_零样本多物体抓取_任务流程_v2.md   # 本文档
├── schemas/                 # JSON Schema + 样例 + 版本
├── contracts/               # mock 服务 + 契约测试
├── qwen_slow_loop/          # A: prompts, service, pseudo-label tools
├── world_model/             # B: V-JEPA2-AC adapter, post-train, export
├── cost_heads/              # C: training, inference, calibration
├── planner/                 # C: CEM/MPC, cost builder
├── safety/                  # D: geometry, collision, reachability
├── simulation/              # E: env wrappers, data generation
├── execution/               # E: sim/robot adapters
├── verifier/                # A/E: Qwen + state/geometry verification
├── data_pipeline/           # E: episode format, latent cache, registry
├── eval/                    # F: benchmarks, metrics, reports
├── configs/                 # planner/head/post-train configs + registry
├── scripts/                 # reproduce/run entrypoints
└── tests/                   # unit + contract + integration
```

### G. 现有可复用资产（`paper_ws/src/v-jepa2`）

| 资产 | 用途 |
|---|---|
| C++ `vjepa2_encode` / `vjepa2_predict` / `vjepa2_ac` | 编码/预训练 predictor/AC 前向；权重 manifest 格式见 `docs/SPEC.md` |
| 官方真实权重 `data/weights/vitl_real.bin`、`ac_vitg_real.bin` | 基线/初始化；post-train 起点 |
| `tools/export_weights.py`、`tools/verify_weights.py` | 权重导出/校验（PyTorch → C++） |
| `tools/run_stage_demo.py`、`tools/heavy_run.sh` | 前向验证/可视化与内存看门狗 |
| `results/parity_report.md`、`results/stage_demo/*` | 数值 parity 与 latent 验收基线 |
| 说明 | 现有实现为 CPU fp32；快环实时化需新增 GPU/批量推理路径（B/C 组） |

### H. 评审问题清单（请各工作区在 M0 前确认）

1. 新机械臂型号/DoF/夹爪/相机是否有标定与深度？
2. 仿真器选型（MuJoCo/Robosuite/Isaac）与渲染/物理步长？
3. Qwen 版本与部署方式（本地/API）、可接受的慢环延迟？
4. 快环 GPU 预算（显存/型号）与目标控制频率？
5. 真机安全负责人与急停流程？
6. 数据存储位置/容量（仿真 50k episodes 的 RGB+latent 体积）？
7. 是否有可用的示教数据/物体集合（用于冷启动）？

---

> 本文档为 v2.0 草案：接口/字段/阈值在 M0 评审后冻结。变更请走 `schemas/` + 契约测试 + 版本协商流程。
