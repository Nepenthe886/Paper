# Qwen3-VL-8B 验收测试图片（test_images）

本目录是 T3 图片物体识别验收用的 4 张测试图与真值标注，供 `qwen3-vl:8b`（及 4b）识别验收使用。

## 1. 文件清单

| 文件 | 来源 | 尺寸 (W×H) | 大小 | 短边 | 场景 | 主物体数 |
|---|---|---|---:|---:|---|---:|
| [test1.jpg](test1.jpg) | 真实机械臂腕部相机观测（SO-ARM100 仓库示例，Lead 提供） | 1270×956 | 75.6 KB | 956 | 绿色形状分类盒 + 橙色五边形积木 + 机械臂夹爪（真实机器人场景） | 4 |
| [test2.jpg](test2.jpg) | Pexels #3893072（Abhilash Sahoo） | 1280×960 | 83.8 KB | 960 | 白色桌面办公平铺：笔记本电脑、线圈笔记本、咖啡杯、智能手机、圆珠笔（+笔帽） | 5 (+1) |
| [test3.jpg](test3.jpg) | Pexels #36667065（Matvei） | 1280×823 | 158.0 KB | 823 | 静物：橘猫、蓝色玻璃瓶、西瓜、青葡萄、紫红葡萄 | 5 |
| [test4.jpg](test4.jpg) | Pexels #175039（energepic.com） | 1280×960 | 352.2 KB | 960 | 木工台工具平铺：羊角锤、钳子、螺丝刀、活动扳手、卷尺（+膨胀管/批头） | 5 (+3) |
| [ground_truth.json](ground_truth.json) | 人工目测标注 | — | — | — | 近似真值（物体名 + bbox + 来源 + approx 标记） | 23 个物体 |
| [README.md](README.md) | 本文件 | — | — | — | 来源、场景、真值、坐标约定与风险说明 | — |

- 4 张图均为 JPEG、RGB、短边 823–960 px（在 640–1280 范围内），单张 76–352 KB（< 2 MB）。
- 全部图片已用 `read_image` 逐张目视检查；`ground_truth.json` 中所有 bbox 已用叠加框逐张校验，且通过脚本校验（JSON 合法、bbox 在图像范围内、尺寸/字节数/SHA-256 与文件一致）。
- 标有 `(+N)` 的为次要物体（`primary=false`），主物体计数以 `primary=true` 为准。

## 2. 来源与许可

| 文件 | 来源/作者 | 许可 | 原始链接 |
|---|---|---|---|
| test1.jpg | SO-ARM100 / SO-ARM101 仓库示例腕部相机观测（Lead 从本机工作区 `.scratch/mm-camera/soarm_sample_observation.png` 提供） | 上游仓库示例数据；对外再分发请核对上游许可 | —（本地文件） |
| test2.jpg | Pexels，Abhilash Sahoo，photo 3893072 | Pexels License（免费使用，无需署名） | <https://www.pexels.com/photo/macbook-beside-white-notebook-and-pen-3893072/> |
| test3.jpg | Pexels，Matvei，photo 36667065 | Pexels License（免费使用，无需署名） | <https://www.pexels.com/photo/still-life-with-cat-bottle-and-fruits-36667065/> |
| test4.jpg | Pexels，energepic.com，photo 175039 | Pexels License（免费使用，无需署名） | <https://www.pexels.com/photo/175039/> |

- Pexels 图片通过 `images.pexels.com` 以 `?auto=compress&cs=tinysrgb&w=1280` 下载（原图 ≤1280 宽，文件小、网络流量低）。
- 许可说明：<https://www.pexels.com/license/>。Pexels 不要求署名，此处保留作者与链接以备溯源。
- test1 为真实机器人腕部相机画面（非合成、非本次现场抓帧，详见第 6 节）。

## 3. 坐标约定（ground_truth.json）

```json
{
  "version": "1.0",
  "coordinate_system": {
    "origin": "top-left (0,0)",
    "x_axis": "right",
    "y_axis": "down",
    "unit": "pixel",
    "bbox_format": "[x1, y1, x2, y2]",
    "approx": "所有 bbox 均为近似值（approx=true），误差约 ±15~25 px"
  }
}
```

- 原点在图像**左上角**，x 向右、y 向下，单位为**最终 jpg 的像素**（尺寸见各图 `width`/`height`）。
- `bbox = [x1, y1, x2, y2]`：`(x1,y1)` 左上角、`(x2,y2)` 右下角，半开区间语义；贴边物体按画面裁剪（如 test1 绿色分类盒左/下边、test2 笔记本上/左边）。
- 每张图的 `objects[]` 中每个物体含：`id`（稳定英文 id）、`name`（英文名）、`name_zh`（中文名）、`aliases`（可接受同义说法）、`bbox`、`approx`（均为 `true`）、`primary`（是否主物体）、`notes`（位置/遮挡/可接受变体说明）。
- 所有 bbox 都是**人工目测的近似值**，用于判断“物体名称是否正确、位置是否大致合理”，不适合做严格像素级 mIoU 评测。建议判据：
  - 名称命中：中文名、英文名或 `aliases` 任一命中（大小写/单复数不敏感，允许同义改写，如 `mug`≈`杯子`、`laptop`≈`笔记本电脑`、`gripper`≈`夹爪`）。
  - 位置命中：模型返回的像素框与 GT 框 IoU ≥ 0.3，或中心点落入 GT 框内/框外扩 25 px 内。
  - 每图至少命中 `primary=true` 物体的 4/5（test1 为 4/4）视为通过；次要物体命中可作为加分项。

## 4. 逐图场景与真值概要

### test1.jpg — 真实机械臂腕部场景（1270×956，主物体 4）

场景：白色桌面 + 米色纸板围边，左侧绿色形状分类盒（带圆/三角等孔洞），中央橙色五边形积木，前景左右两根黑色夹爪指（俯视特写）。

| id | 名称（中/英） | bbox [x1,y1,x2,y2] | 备注 |
|---|---|---|---|
| green_shape_sorting_box | 绿色形状分类盒 / green shape sorting box | [0, 250, 460, 956] | 左、下边缘被画面裁剪 |
| orange_pentagonal_block | 橙色五边形积木 / orange pentagonal block | [530, 452, 750, 732] | 中央，无遮挡 |
| robot_gripper_left_finger | 机械臂夹爪左指 / robot gripper left finger | [222, 598, 438, 956] | 下边缘被裁剪；与右指同属一个夹爪 |
| robot_gripper_right_finger | 机械臂夹爪右指 / robot gripper right finger | [765, 592, 1145, 956] | 下边缘被裁剪；与左指同属一个夹爪 |

说明：夹爪两指之间隔着橙色积木，因此拆成两个 bbox；若模型合并回答为“机械臂夹爪 / robot gripper”，覆盖 `[222, 592, 1145, 956]` 亦视为合理。

### test2.jpg — 白色桌面办公平铺（1280×960，主物体 5 + 次物体 1）

| id | 名称（中/英） | bbox | 主/次 | 备注 |
|---|---|---|---|---|
| laptop | 笔记本电脑 / laptop | [0, 0, 438, 882] | 主 | 左侧，部分出画 |
| spiral_notebook | 线圈笔记本 / spiral notebook | [398, 148, 940, 748] | 主 | 中间白色空白本 |
| coffee_mug | 咖啡杯 / coffee mug | [948, 62, 1205, 355] | 主 | 右上，深色咖啡，杯柄朝右下 |
| smartphone | 智能手机 / smartphone | [1020, 358, 1255, 705] | 主 | 右侧白色手机 |
| ballpoint_pen | 圆珠笔 / pen | [700, 700, 1015, 855] | 主 | 下方斜放透明笔杆笔 |
| pen_cap | 笔帽 / pen cap | [562, 778, 692, 850] | 次 | 黑色，独立放在笔左侧 |

注意：“笔记本”一词可能指 laptop（电脑）或 notebook（本子）；`spiral_notebook` 的备注已提示不要与 laptop 混淆，评估时两者都算命中。

### test3.jpg — 静物：猫 + 瓶 + 水果（1280×823，主物体 5）

| id | 名称（中/英） | bbox | 备注 |
|---|---|---|---|
| cat | 猫 / cat | [228, 208, 1245, 668] | 完整 bbox 含右侧绕出的尾巴；仅猫身约 [228, 208, 705, 668] |
| blue_glass_bottle | 蓝色玻璃瓶 / blue glass bottle | [648, 84, 794, 670] | 中央，底部略被葡萄遮挡 |
| watermelon | 西瓜 / watermelon | [752, 404, 1058, 682] | 整只 |
| green_grapes | 青葡萄 / green grapes | [488, 590, 718, 712] | 前景偏左 |
| red_grapes | 紫红葡萄 / red grapes | [995, 598, 1140, 698] | 右下角 |

注意：猫尾从西瓜右侧伸出（约 `[1040, 495, 1245, 650]`），因此完整 bbox 很宽；模型只框猫身同样合理。两串葡萄若合并为一个“葡萄”物体亦应接受。

### test4.jpg — 木工台工具平铺（1280×960，主物体 5 + 次物体 3）

| id | 名称（中/英） | bbox | 主/次 | 备注 |
|---|---|---|---|---|
| claw_hammer | 羊角锤 / hammer | [355, 130, 872, 822] | 主 | 斜放，锤头左上、手柄右下 |
| combination_pliers | 钳子 / pliers | [160, 383, 518, 912] | 主 | 黄黑双色柄，钳口朝上 |
| screwdriver | 螺丝刀 / screwdriver | [630, 48, 1185, 468] | 主 | 金属长杆 + 红色手柄 |
| adjustable_wrench | 活动扳手 / adjustable wrench | [735, 418, 1085, 705] | 主 | 银色钳口 + 深蓝手柄 |
| tape_measure | 卷尺 / tape measure | [508, 648, 690, 825] | 主 | 标签印有 “2 METER” |
| wall_plugs | 塑料膨胀管 / wall plugs | [85, 225, 320, 528] | 次 | 左侧 4 排灰白膨胀管 |
| screwdriver_bits | 螺丝刀批头 / screwdriver bits | [678, 195, 940, 420] | 次 | 中上部一组金属批头 |
| small_wall_anchors | 小塑料膨胀管 / small plastic wall anchors | [925, 408, 1045, 558] | 次 | 扳手右侧 3 个红/橙小件 |

说明：5 件大工具为斜向平铺，bbox 之间有重叠（锤子 vs 扳手/钳子）属正常；评估主物体召回时以 `primary=true` 的 5 个为准。

## 5. 真值标注方法与校验

1. 用 PIL 读取源图，统一转 RGB，短边 >1280 才等比缩小到 1280；其余保持原始像素，不做裁剪或旋转（已检查 EXIF 方向，保存时去除 EXIF）。
2. 以 `quality=90, optimize=True, progressive=True` 保存为 JPEG。
3. 在最终图上叠加 100 px 坐标网格与候选框，用 `read_image` 逐图目视核对并二次收紧/放宽 bbox（重点核对了 test2 杯柄/笔尖、test3 猫尾、test4 斜放工具端点）。
4. 脚本校验：JSON 可解析；每张图 `width/height` 与 PIL 一致；所有 bbox 满足 `0 ≤ x1 < x2 ≤ width`、`0 ≤ y1 < y2 ≤ height`；`bytes`、`sha256` 与文件一致；`primary_object_count`、`expected_object_count` 与对象数组一致。

SHA-256（最终 jpg）：

| 文件 | SHA-256 |
|---|---|
| test1.jpg | `4663b13fc82f477e09076c3ba943a8485bd62e034ca80f028be03239dbaacef8` |
| test2.jpg | `e774cc0ecce8e89524b4051160fdc4f2990f8399fde7745597ce36b758aca2e9` |
| test3.jpg | `305014fdaddbd135b7051c92b806eee8997cbaf5d731d02fce6f79e6c64dc0ab` |
| test4.jpg | `45f278e78b9706d0f12a731ad4b225472c2f1589a21eca11f782cd73e8089b9a` |

## 6. 已知限制与风险（请验收时注意）

1. **test1 不是本次现场抓帧**：当前会话容器内 `/dev/video0..7` 不可见（`/dev` 为隔离 tmpfs，仅 `/sys/class/video4linux` 有条目），无法直接抓 RealSense/ARC 帧；Lead 用 full-access 抓到的 ARC 帧 `video0.jpg` 画面为天花板/灯/夹爪特写、缺少可识别物体，已弃用。故 test1 采用 SO-ARM100 仓库的真实腕部相机观测（SO-ARM100 示例观测，1270×956），属于真实机械臂场景。
2. **generate_image 不可用**：本会话中 `generate_image` 连续 4 次失败（3 图批次、2 次单图均返回失败），未生成任何图；同时 Wikimedia 网络超时。故 test2–test4 采用 Pexels 实拍照片（CDN 可达，单张 < 380 KB），均为真实照片而非合成图。
3. **图片与现场机器人无直接对应**：test2–test4 是通用桌面/工具/静物场景，不代表本机机械臂工位；test1 才是机器人相关场景。若验收强调“本机真实工位”，需另行在有摄像头设备权限的会话补抓。
4. **真值为近似值**：bbox 为人工目测（±15~25 px），且斜放/重叠/裁切物体（test1 夹爪与盒、test3 猫尾、test4 工具）存在多种合理框法，已在 `notes` 中写明可接受变体；请按第 3 节宽松判据评估，不要按严格 IoU 0.5 判失败。
5. **共 23 个物体标注（含 5 个次要物体）**：主物体数为 4/5/5/5；若模型只输出主物体属正常，次要物体缺失不应判错。模型可能输出 6~10 个物体（含背景“桌面/木桌/幕布”），背景类不计入召回，建议在评测脚本中过滤 `table/desk/background/桌子/桌面/背景` 等。
6. **无 EXIF 方向问题**；JPEG 为 progressive 编码（PIL 默认支持；若某些推理链路的 JPEG 解码器不支持 progressive，请反馈，可改为 baseline 重存）。

## 7. 验收命令示例（在 `multimodal_models/` 目录下）

```sh
ollama run qwen3-vl:8b ./test_images/test1.jpg "图里有哪些物体？分别给出物体名称和大致位置"
python3 scripts/qwen3vl_detect.py test_images/test1.jpg
python3 scripts/qwen3vl_detect.py test_images/test1.jpg --num-ctx 8192
```

建议至少覆盖 test1（真实机器人场景）与 test2–test4（多物体场景），并对照 `ground_truth.json` 记录：识别到的物体名称、是否漏检主物体、bbox 是否落在对应 GT 框附近（IoU≥0.3 或中心点在框内）。

---
生成日期：2026-12-18；标注：image-assets（T3.2 图片资产子任务）。如需调整某张图/bbox，改动本目录并同步更新 `ground_truth.json` 中对应 `bytes` 与 `sha256`。
