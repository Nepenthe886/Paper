#!/usr/bin/env python3
"""用本地 Ollama 的 Qwen3-VL-8B 识别图片中的物体（机械臂视觉感知测试脚本）。

只依赖 Python 3 标准库，无需安装任何第三方包。

用法（在项目根目录 /home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models 下执行）:
    python3 scripts/qwen3vl_detect.py test_images/test1.jpg
    python3 scripts/qwen3vl_detect.py test_images/test1.jpg --num-ctx 8192
    python3 scripts/qwen3vl_detect.py test_images/test1.jpg --prompt "图里有哪些物体？"
    python3 scripts/qwen3vl_detect.py test_images/test1.jpg --raw
    python3 scripts/qwen3vl_detect.py test_images/test1.jpg --save-json /tmp/objects.json

输出约定:
    stdout: 识别结果 JSON（默认是严格 JSON；--prompt/--raw 时为模型原文）
    stderr: 耗时、速度、bbox 越界/坐标约定提示等日志

识别 JSON 结构:
    {"objects": [{"name": "杯子", "bbox": [x1, y1, x2, y2], "confidence": 0.92}, ...]}

脚本在 stdout 输出的 bbox 为图片像素坐标（原点在左上角，x 向右、y 向下；[x1,y1] 左上角、[x2,y2] 右下角）。
实测 Qwen3-VL-8B（Ollama qwen3-vl:8b）即使被要求输出像素坐标，也会返回 0–1000 归一化坐标；
因此提示词按 0–1000 归一化要求输出，脚本默认（--coord-mode norm1000）再换算为像素坐标：
    x_px = x / 1000 * 宽,  y_px = y / 1000 * 高
如换用确实返回像素坐标的模型，可加 --coord-mode pixel 跳过换算。

退出码:
    0  成功（--prompt/--raw 时只要成功收到回复即为 0）
    1  读图错误 / 连接失败 / HTTP 错误 / 保存文件失败
    2  模型输出不是合法 JSON，或不符合 {"objects": [...]} 结构（原文打印到 stderr）

服务: 默认连接本机用户级 Ollama 服务 http://127.0.0.1:11434；模型默认 qwen3-vl:8b。
      服务启停/模型拉取/故障排查见 README.md。
"""

import argparse
import base64
import json
import math
import os
import struct
import sys
import time
import urllib.error
import urllib.request

DEFAULT_MODEL = "qwen3-vl:8b"
DEFAULT_HOST = "http://127.0.0.1:11434"
DEFAULT_NUM_CTX = 8192
DEFAULT_TEMPERATURE = 0.1
DEFAULT_TIMEOUT = 600

# 项目根目录（scripts/ 的上一级）；仅用于报错提示中的路径，不参与推理。
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULT_PROMPT_TMPL = """你是机械臂的视觉感知模块。请识别图像中适合抓取或操作的物体。

图片尺寸: 宽 {width} 像素, 高 {height} 像素。

要求:
1. 只输出 JSON，不要输出任何解释文字。
2. JSON 格式: {{"objects": [{{"name": "物体中文名称", "bbox": [x1, y1, x2, y2], "confidence": 0.0 到 1.0}}]}}
3. bbox 使用 0–1000 归一化坐标: x1,y1,x2,y2 均为 0 到 1000 的整数（左上角 (0,0)、右下角 (1000,1000)）；不要输出像素坐标。
4. 只列出清晰可见、可以操作的物体（如杯子、瓶子、盒子、水果、工具等）；看不清的物体不要猜。
5. 如果没有合适的物体，输出 {{"objects": []}}。"""

# 结构化输出 schema（Ollama /api/chat 的 format 字段）。
SCHEMA = {
    "type": "object",
    "properties": {
        "objects": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "bbox": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 4,
                        "maxItems": 4,
                    },
                    "confidence": {"type": "number"},
                },
                "required": ["name", "bbox"],
            },
        }
    },
    "required": ["objects"],
}


# ---------------------------------------------------------------------------
# 图片 / 请求基础函数（run_acceptance.py 会 import 复用）
# ---------------------------------------------------------------------------

def image_size(data: bytes):
    """用标准库读取 PNG/JPEG 的 (宽, 高)，读不到返回 None。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return w, h
    if data[:2] == b"\xff\xd8":  # JPEG: 找 SOF 段
        i = 2
        n = len(data)
        while i + 9 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            if marker == 0xD9:
                break
            if i + 4 > n:
                break
            seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                          0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if i + 9 <= n:
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return w, h
                break
            i += 2 + seg_len
    return None


def normalize_host(host: str) -> str:
    """容错处理 --host：缺 scheme 时补 http://，去掉结尾的 /。"""
    host = (host or DEFAULT_HOST).strip()
    if not host.startswith(("http://", "https://")):
        host = "http://" + host
    return host.rstrip("/")


def build_messages(image_bytes: bytes, image_path: str, prompt, num_ctx: int,
                   temperature: float):
    """构造 /api/chat 的 messages；prompt=None 时用内置识别提示词（带图片尺寸）。"""
    img_b64 = base64.b64encode(image_bytes).decode("ascii")
    size = image_size(image_bytes)
    if prompt is None:
        if size:
            width, height = size
        else:
            width, height = 0, 0
        prompt = DEFAULT_PROMPT_TMPL.format(width=width, height=height)
    user_msg = {"role": "user", "content": prompt, "images": [img_b64]}
    return [user_msg]


def build_payload(messages, model: str = DEFAULT_MODEL,
                  num_ctx: int = DEFAULT_NUM_CTX,
                  temperature: float = DEFAULT_TEMPERATURE,
                  structured: bool = True, think=None):
    """构造 /api/chat 请求体；structured=True 时附带严格 JSON schema。"""
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": {
            "temperature": temperature,
            "num_ctx": num_ctx,
        },
    }
    if structured:
        payload["format"] = SCHEMA
    if think is not None:
        payload["think"] = bool(think)
    return payload


def post_chat(host: str, payload: dict, timeout: int):
    """POST /api/chat（非流式），返回解析后的响应 dict；失败抛异常。"""
    url = host.rstrip("/") + "/api/chat"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fmt_ns(ns):
    """纳秒 -> 秒字符串；缺失返回 '-'。"""
    if not ns:
        return "-"
    return f"{ns / 1e9:.2f}s"


# ---------------------------------------------------------------------------
# 输出校验：结构 + bbox 越界 / 归一化检测（run_acceptance.py 复用）
# ---------------------------------------------------------------------------

def _is_number(v) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(float(v)))


CONVENTION_LABELS = {
    "pixel": "像素坐标（在图像范围内）",
    "suspected_normalized_0_1": "疑似 0–1 归一化（坐标未越界但均 ≤1）",
    "normalized_0_1": "疑似 0–1 归一化（bbox 越界）",
    "normalized_0_1000": "疑似 0–1000 归一化（bbox 越界）",
    "mixed": "疑似混合坐标约定（0–1 与 0–1000 并存）",
    "out_of_range_unknown": "bbox 越界且无法判断坐标约定",
    "no_objects": "objects 为空（未识别到物体）",
    "unknown_size": "图片尺寸未知，无法校验 bbox 范围",
    "invalid": "JSON/结构不合法",
}


def analyze_objects(parsed, width=None, height=None, tolerance=None):
    """校验 {"objects":[{name,bbox,confidence?}]} 结构并分析 bbox 坐标约定。

    参数:
        parsed:    模型输出经 json.loads 得到的对象
        width/height: 图片像素宽高（读不到时传 None）
        tolerance: bbox 越界容差（像素，默认 max(2, 0.5% * 长边)）

    返回可直接 JSON 序列化的 dict，关键字段:
        schema_ok / schema_errors
        objects: 每个对象的 name/bbox/confidence/valid/within_image/issues/
                 suspected_normalized/suggested_pixel_bbox 等
        out_of_range_count: 越界对象数
        coordinate_convention: pixel | suspected_normalized_0_1 | normalized_0_1 |
                 normalized_0_1000 | mixed | out_of_range_unknown | no_objects |
                 unknown_size | invalid
        notes: 人类可读的说明（越界/归一化/换算建议）
    """
    schema_errors = []
    notes = []
    has_size = bool(width and height and width > 0 and height > 0)
    tol = None
    if has_size:
        tol = tolerance if tolerance is not None else max(2.0, 0.005 * max(width, height))

    raw_objects = []
    if not isinstance(parsed, dict):
        schema_errors.append("顶层不是 JSON 对象")
    elif "objects" not in parsed:
        schema_errors.append("缺少 objects 字段")
    elif not isinstance(parsed["objects"], list):
        schema_errors.append("objects 不是数组")
    else:
        raw_objects = parsed["objects"]

    objects = []
    for idx, it in enumerate(raw_objects):
        item_errors = []
        issues = []
        if not isinstance(it, dict):
            item_errors.append("不是 JSON 对象")
            objects.append({
                "index": idx, "name": None, "bbox": None, "confidence": None,
                "valid": False, "errors": item_errors, "issues": issues,
                "within_image": None, "in_0_1_range": None,
                "in_0_1000_range": None, "suspected_normalized": None,
                "suggested_pixel_bbox": None,
            })
            schema_errors.append(f"objects[{idx}]: 不是 JSON 对象")
            continue

        name = it.get("name")
        if not isinstance(name, str) or not name.strip():
            item_errors.append("name 缺失或不是非空字符串")

        bbox = it.get("bbox")
        coords = None
        if bbox is None:
            item_errors.append("bbox 缺失")
        elif not isinstance(bbox, list):
            item_errors.append("bbox 不是数组")
        elif len(bbox) != 4:
            item_errors.append(f"bbox 长度应为 4，实际 {len(bbox)}")
        elif not all(_is_number(v) for v in bbox):
            item_errors.append("bbox 含非数值元素")
        else:
            coords = [float(v) for v in bbox]

        conf = it.get("confidence")
        if conf is not None:
            if not _is_number(conf):
                item_errors.append("confidence 不是数值")
            elif not (0.0 <= float(conf) <= 1.0):
                issues.append(f"confidence={conf} 超出 [0,1]")

        valid = not item_errors
        in_0_1 = in_0_1000 = within = None
        if coords is not None:
            x1, y1, x2, y2 = coords
            in_0_1 = all(0.0 <= c <= 1.0 for c in coords)
            in_0_1000 = all(0.0 <= c <= 1000.0 for c in coords)
            if x1 > x2 or y1 > y2:
                issues.append("bbox 坐标顺序异常（x1>x2 或 y1>y2）")
            if has_size:
                within = (all(-tol <= x <= width + tol for x in (x1, x2))
                          and all(-tol <= y <= height + tol for y in (y1, y2)))
                if within and (x1 < 0 or y1 < 0 or x2 > width or y2 > height):
                    issues.append(
                        f"bbox 轻微越界（在容差 ±{tol:.1f}px 内，已视为在图像范围内）")

        objects.append({
            "index": idx,
            "name": name if isinstance(name, str) else None,
            "bbox": bbox,
            "confidence": conf if _is_number(conf) else None,
            "valid": valid,
            "errors": item_errors,
            "issues": issues,
            "within_image": within,
            "in_0_1_range": in_0_1,
            "in_0_1000_range": in_0_1000,
            "suspected_normalized": None,
            "suggested_pixel_bbox": None,
        })
        if item_errors:
            schema_errors.append(f"objects[{idx}]: " + "；".join(item_errors))

    schema_ok = not schema_errors
    shaped = [o for o in objects if o["in_0_1_range"] is not None]
    out_objs = [o for o in shaped if o["within_image"] is False]
    out_of_range_count = len(out_objs)

    if not schema_ok:
        convention = "invalid"
    elif not shaped:
        convention = "no_objects"
    elif not has_size:
        convention = "unknown_size"
        notes.append("图片尺寸读取失败（仅支持 JPEG/PNG），无法校验 bbox 是否在图像范围内")
    else:
        out_kinds = set()
        for o in out_objs:
            if o["in_0_1_range"]:
                out_kinds.add("0-1")
            elif o["in_0_1000_range"]:
                out_kinds.add("0-1000")
            else:
                out_kinds.add("other")
        if not out_objs:
            if all(o["in_0_1_range"] for o in shaped) and max(width, height) > 2:
                convention = "suspected_normalized_0_1"
                notes.append("bbox 均在图像范围内，但所有坐标都落在 [0,1]，"
                             "疑似 0–1 归一化坐标（不是像素坐标），请核对")
            else:
                convention = "pixel"
                notes.append("bbox 均在图像像素范围内")
        elif out_kinds == {"0-1"}:
            convention = "normalized_0_1"
        elif out_kinds == {"0-1000"}:
            convention = "normalized_0_1000"
        elif out_kinds <= {"0-1", "0-1000"}:
            convention = "mixed"
        else:
            convention = "out_of_range_unknown"

    for o in shaped:
        conv = None
        if convention == "normalized_0_1" and o["in_0_1_range"]:
            conv = "0-1"
        elif convention == "normalized_0_1000" and o["in_0_1000_range"]:
            conv = "0-1000"
        elif convention == "suspected_normalized_0_1" and o["in_0_1_range"]:
            conv = "0-1"
        elif convention == "mixed" and o["within_image"] is False:
            if o["in_0_1_range"]:
                conv = "0-1"
            elif o["in_0_1000_range"]:
                conv = "0-1000"
        o["suspected_normalized"] = conv
        if conv and has_size:
            x1, y1, x2, y2 = [float(v) for v in o["bbox"]]
            scale_x = float(width) if conv == "0-1" else width / 1000.0
            scale_y = float(height) if conv == "0-1" else height / 1000.0
            px = [min(max(x1 * scale_x, 0.0), float(width)),
                  min(max(y1 * scale_y, 0.0), float(height)),
                  min(max(x2 * scale_x, 0.0), float(width)),
                  min(max(y2 * scale_y, 0.0), float(height))]
            sx1, sx2 = sorted((px[0], px[2]))
            sy1, sy2 = sorted((px[1], px[3]))
            o["suggested_pixel_bbox"] = [round(sx1), round(sy1), round(sx2), round(sy2)]

    if convention == "normalized_0_1":
        notes.append("检测到 bbox 越界（超出图像像素范围），且所有坐标均在 [0,1] 内 "
                     "→ 疑似 0–1 归一化坐标；换算: x_px = x*宽, y_px = y*高")
    elif convention == "normalized_0_1000":
        notes.append("检测到 bbox 越界（超出图像像素范围），且所有坐标均在 [0,1000] 内 "
                     "→ 疑似 0–1000 归一化坐标；换算: x_px = x/1000*宽, y_px = y/1000*高")
    elif convention == "mixed":
        notes.append("检测到 bbox 越界，且对象间疑似坐标约定不一致（0–1 与 0–1000 并存）")
    elif convention == "out_of_range_unknown":
        notes.append("检测到 bbox 越界，但坐标既不符合 0–1 也不符合 0–1000 归一化约定，"
                     "无法自动判断；请检查提示词/输出")
    elif convention == "no_objects":
        notes.append("objects 为空（模型未识别到物体）")
    if has_size and out_objs:
        notes.append("（提示：当图片宽高均 ≥ 1000 时，0–1000 归一化的小坐标可能恰好"
                     "落在像素范围内而无法与像素坐标区分）")

    suspected = None
    if convention in ("normalized_0_1", "suspected_normalized_0_1"):
        suspected = "0-1"
    elif convention == "normalized_0_1000":
        suspected = "0-1000"
    elif convention == "mixed":
        suspected = "mixed"

    return {
        "schema_ok": schema_ok,
        "schema_errors": schema_errors,
        "objects": objects,
        "out_of_range_count": out_of_range_count,
        "coordinate_convention": convention,
        "suspected_normalization": suspected,
        "width": width,
        "height": height,
        "tolerance_px": round(tol, 2) if tol is not None else None,
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------

def _http_detail(e):
    try:
        return e.read().decode("utf-8", "replace")[:500]
    except Exception:
        return ""


def _print_connection_hint(host):
    ollama = os.path.join(PROJECT_ROOT, "ollama", "bin", "ollama")
    models = os.path.join(PROJECT_ROOT, "models")
    print(f"[提示] 请确认 Ollama 用户级服务已启动：systemctl --user status ollama",
          file=sys.stderr)
    print(f"[提示] 查看服务日志：journalctl --user -u ollama -n 50 --no-pager",
          file=sys.stderr)
    print(f"[提示] 或临时前台启动：OLLAMA_MODELS={models} {ollama} serve",
          file=sys.stderr)


def _print_model_hint(model):
    ollama = os.path.join(PROJECT_ROOT, "ollama", "bin", "ollama")
    models = os.path.join(PROJECT_ROOT, "models")
    print(f"[提示] 模型可能尚未拉取：OLLAMA_MODELS={models} {ollama} pull {model}",
          file=sys.stderr)
    print(f"[提示] 查看已有模型：{ollama} list；查看服务中模型：{ollama} ps",
          file=sys.stderr)


def _post_with_fallback(host, payload, timeout, structured):
    """POST /api/chat；结构化 schema 被旧版 Ollama 拒绝（400/422）时降级为 format=json。

    返回 (resp, error)；error 为 None 或 (kind, http_code, detail)。
    kind: http / conn / timeout / net
    """
    try:
        return post_chat(host, payload, timeout), None
    except urllib.error.HTTPError as e:
        detail = _http_detail(e)
        if structured and e.code in (400, 422):
            print(f"[警告] 结构化输出被拒绝（HTTP {e.code}），改用 format=json 重试: "
                  f"{detail}", file=sys.stderr)
            payload["format"] = "json"
            try:
                return post_chat(host, payload, timeout), None
            except urllib.error.HTTPError as e2:
                return None, ("http", e2.code, _http_detail(e2))
            except urllib.error.URLError as e2:
                return None, ("conn", None, str(getattr(e2, "reason", e2)))
            except TimeoutError:
                return None, ("timeout", None, f"超过 {timeout}s 未返回")
            except (OSError, ValueError) as e2:
                return None, ("net", None, str(e2))
        return None, ("http", e.code, detail)
    except urllib.error.URLError as e:
        return None, ("conn", None, str(getattr(e, "reason", e)))
    except TimeoutError:
        return None, ("timeout", None, f"超过 {timeout}s 未返回")
    except (OSError, ValueError) as e:
        return None, ("net", None, str(e))


def _save_json(path, payload):
    """保存结果到文件；返回 None 或错误信息。"""
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            if isinstance(payload, str):
                f.write(payload)
                if not payload.endswith("\n"):
                    f.write("\n")
            else:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.write("\n")
        return None
    except OSError as e:
        return str(e)


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="用本地 Ollama Qwen3-VL-8B 识别图片中的物体（输出严格 JSON）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="输出约定: stdout 为 JSON；stderr 为耗时/速度/越界提示。\n"
               "退出码: 0 成功；1 读图/连接/HTTP/保存错误；2 输出不是合法 JSON 或结构不符。\n"
               "示例:\n"
               "  python3 scripts/qwen3vl_detect.py test_images/test1.jpg\n"
               "  python3 scripts/qwen3vl_detect.py test_images/test1.jpg --num-ctx 8192\n"
               "  python3 scripts/qwen3vl_detect.py test_images/test1.jpg --prompt \"图里有哪些物体？\"\n"
               "  python3 scripts/qwen3vl_detect.py test_images/test1.jpg --raw\n")
    ap.add_argument("image", help="图片路径（jpg/png），如 test_images/test1.jpg")
    ap.add_argument("--model", default=DEFAULT_MODEL,
                    help=f"Ollama 模型名（默认 {DEFAULT_MODEL}）")
    ap.add_argument("--host", default=DEFAULT_HOST,
                    help=f"Ollama 服务地址（默认 {DEFAULT_HOST}）")
    ap.add_argument("--prompt", default=None,
                    help="自定义提问；不指定则使用内置的物体识别 JSON 提示词（自由回答，不强制 JSON）")
    ap.add_argument("--raw", action="store_true",
                    help="不强制 JSON 输出（自由回答，配合 --prompt 使用）")
    ap.add_argument("--num-ctx", type=int, default=DEFAULT_NUM_CTX,
                    help=f"上下文长度（默认 {DEFAULT_NUM_CTX}；越大越占显存）")
    ap.add_argument("--temperature", type=float, default=DEFAULT_TEMPERATURE,
                    help="采样温度（默认 0.1，识别任务建议低温度）")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                    help=f"请求超时秒数（默认 {DEFAULT_TIMEOUT}，首次加载模型较慢）")
    ap.add_argument("--save-json", default=None, metavar="PATH",
                    help="把结果另存到 PATH（结构化模式存 JSON；--prompt/--raw 存原文）")
    ap.add_argument("--coord-mode", choices=("norm1000", "pixel"), default="norm1000",
                    help="模型 bbox 坐标约定: norm1000=模型输出 0–1000 归一化、脚本换算为像素（默认，适配 qwen3-vl:8b）；"
                         "pixel=模型直接输出像素坐标、原样保留")
    ap.add_argument("--no-think", action="store_true",
                    help="请求中设置 think=false（模型支持 thinking 时可减少思考耗时）")
    ap.add_argument("--json-only", action="store_true",
                    help="保留参数兼容性；stdout 默认就只输出解析后的 JSON")
    args = ap.parse_args(argv)

    host = normalize_host(args.host)
    try:
        with open(args.image, "rb") as f:
            image_bytes = f.read()
    except OSError as e:
        print(f"[错误] 读取图片失败: {e}", file=sys.stderr)
        return 1

    structured = (args.prompt is None) and (not args.raw)
    size = image_size(image_bytes)
    messages = build_messages(image_bytes, args.image, args.prompt,
                              args.num_ctx, args.temperature)
    payload = build_payload(messages, model=args.model, num_ctx=args.num_ctx,
                            temperature=args.temperature, structured=structured,
                            think=False if args.no_think else None)

    print(f"[信息] 图片: {args.image}  尺寸: {size if size else '未知'}  "
          f"模型: {args.model}  num_ctx: {args.num_ctx}  服务: {host}  "
          f"结构化: {'是' if structured else '否'}", file=sys.stderr)
    print("[信息] 正在请求 Ollama（首次加载模型可能需要几十秒）...", file=sys.stderr)

    t0 = time.time()
    resp, err = _post_with_fallback(host, payload, args.timeout, structured)
    elapsed = time.time() - t0

    if err is not None:
        kind, code, detail = err
        if kind == "http":
            print(f"[错误] 调用 Ollama 失败（HTTP {code}）: {detail}", file=sys.stderr)
            if code == 404 or "not found" in (detail or "").lower():
                _print_model_hint(args.model)
            else:
                print(f"[提示] 检查模型名是否正确、服务是否在运行：{host}", file=sys.stderr)
        elif kind == "conn":
            print(f"[错误] 无法连接 Ollama（{host}）: {detail}", file=sys.stderr)
            _print_connection_hint(host)
        elif kind == "timeout":
            print(f"[错误] 调用 Ollama 超时（{detail}）", file=sys.stderr)
            print("[提示] 首次加载模型较慢；可加大 --timeout，或先确认 `ollama ps`。",
                  file=sys.stderr)
        else:
            print(f"[错误] 调用 Ollama 失败: {detail}", file=sys.stderr)
            _print_connection_hint(host)
        return 1

    content = (resp.get("message") or {}).get("content", "") or ""
    thinking = (resp.get("message") or {}).get("thinking")
    if not isinstance(content, str):
        content = str(content)
    total_ns = resp.get("total_duration")
    load_ns = resp.get("load_duration")
    prompt_count = resp.get("prompt_eval_count")
    prompt_ns = resp.get("prompt_eval_duration")
    eval_count = resp.get("eval_count")
    eval_ns = resp.get("eval_duration")

    print(f"[信息] 总耗时: {elapsed:.2f}s | 服务端 total: {fmt_ns(total_ns)} | "
          f"加载模型: {fmt_ns(load_ns)}", file=sys.stderr)
    if eval_count and eval_ns:
        print(f"[信息] 生成: {eval_count} tokens, {eval_count / (eval_ns / 1e9):.2f} tok/s | "
              f"输入: {prompt_count} tokens ({fmt_ns(prompt_ns)})", file=sys.stderr)
    if thinking:
        print(f"[信息] 模型返回了 thinking 内容（{len(thinking)} 字符），未计入 stdout。",
              file=sys.stderr)

    if not structured:
        print(content)
        if args.save_json:
            werr = _save_json(args.save_json, content)
            if werr:
                print(f"[错误] 保存结果失败（{args.save_json}）: {werr}", file=sys.stderr)
                return 1
            print(f"[信息] 已保存原文到 {args.save_json}", file=sys.stderr)
        return 0

    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as e:
        print(f"[错误] 模型输出不是合法 JSON: {e}", file=sys.stderr)
        print("[原文]", file=sys.stderr)
        print(content, file=sys.stderr)
        return 2

    w, h = size if size else (None, None)
    # 实测 qwen3-vl:8b 返回 0–1000 归一化 bbox；默认换算为像素坐标（任务文档要求的输出约定）。
    if args.coord_mode == "norm1000" and isinstance(parsed, dict) and isinstance(parsed.get("objects"), list):
        if w and h:
            for o in parsed["objects"]:
                b = o.get("bbox") if isinstance(o, dict) else None
                if isinstance(b, list) and len(b) == 4 and all(_is_number(v) for v in b):
                    raw = [float(v) for v in b]
                    px = [int(round(max(0.0, min(float(w), v / 1000.0 * w)))) if i % 2 == 0
                          else int(round(max(0.0, min(float(h), v / 1000.0 * h))))
                          for i, v in enumerate(raw)]
                    o["bbox"] = px
                    print(f"[信息] bbox 0–1000 归一化→像素: {o.get('name', '?')} "
                          f"{raw} -> {px}", file=sys.stderr)
            print("[信息] 坐标约定: 模型按 0–1000 归一化返回，已换算为像素坐标；"
                  "如模型实际返回像素坐标，请加 --coord-mode pixel", file=sys.stderr)
        else:
            print("[警告] 无法读取图片尺寸，保留 0–1000 原始 bbox 未换算", file=sys.stderr)
    analysis = analyze_objects(parsed, w, h)
    if not analysis["schema_ok"]:
        print("[错误] 模型输出 JSON 不符合约定结构 "
              '{"objects": [{"name": ..., "bbox": [x1,y1,x2,y2], "confidence": ...}]}:',
              file=sys.stderr)
        for msg in analysis["schema_errors"]:
            print(f"  - {msg}", file=sys.stderr)
        print("[原文]", file=sys.stderr)
        print(content, file=sys.stderr)
        return 2

    objects = analysis["objects"]
    print(f"[信息] 识别到 {len(objects)} 个物体:", file=sys.stderr)
    for o in objects:
        print(f"  - {o['name']}  bbox={o['bbox']}  conf={o['confidence']}"
              + (f"  [疑似 {o['suspected_normalized']} 归一化]"
                 if o["suspected_normalized"] else ""), file=sys.stderr)
    for o in objects:
        for issue in o["issues"]:
            print(f"[警告] objects[{o['index']}] {o['name']}: {issue}", file=sys.stderr)
        if o["suggested_pixel_bbox"]:
            print(f"[提示] objects[{o['index']}] {o['name']} 按 "
                  f"{o['suspected_normalized']} 归一化换算后像素 bbox ≈ "
                  f"{o['suggested_pixel_bbox']}", file=sys.stderr)
    if analysis["out_of_range_count"] or analysis["coordinate_convention"] in (
            "suspected_normalized_0_1",):
        print(f"[警告] bbox 坐标校验: {CONVENTION_LABELS.get(analysis['coordinate_convention'], analysis['coordinate_convention'])}",
              file=sys.stderr)
        for note in analysis["notes"]:
            print(f"[提示] {note}", file=sys.stderr)

    if args.save_json:
        werr = _save_json(args.save_json, parsed)
        if werr:
            print(f"[错误] 保存结果失败（{args.save_json}）: {werr}", file=sys.stderr)
            return 1
        print(f"[信息] 已保存 JSON 到 {args.save_json}", file=sys.stderr)

    print(json.dumps(parsed, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
