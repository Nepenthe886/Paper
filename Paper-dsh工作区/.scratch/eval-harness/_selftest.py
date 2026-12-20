#!/usr/bin/env python3
"""离线自检：用 mock Ollama HTTP 服务 + 假 ollama/nvidia-smi CLI 验证两个脚本（不真正推理）。"""
import base64
import glob
import http.server
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import zlib

STAGE = os.path.dirname(os.path.abspath(__file__))
MOCK = "/tmp/eh-mock"
PROJECT = os.path.join(MOCK, "project")
SCRIPTS = os.path.join(PROJECT, "scripts")
TEST_IMAGES = os.path.join(PROJECT, "test_images")
RESULTS = os.path.join(PROJECT, "results")
FAILS = []


def check(cond, label, extra=""):
    if cond:
        print(f"  [ok] {label}")
    else:
        print(f"  [FAIL] {label} {extra}")
        FAILS.append(label + " " + str(extra))


def make_png(w, h):
    def chunk(typ, data):
        return (struct.pack(">I", len(data)) + typ + data
                + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


SCENARIOS = {
    640: {"objects": [{"name": "白色杯子", "bbox": [100, 120, 320, 400], "confidence": 0.93},
                      {"name": "红色盒子", "bbox": [350, 200, 600, 450], "confidence": 0.88}]},
    641: {"objects": [{"name": "杯子", "bbox": [200, 150, 800, 700], "confidence": 0.9}]},
    642: {"objects": [{"name": "杯子", "bbox": [0.1, 0.2, 0.5, 0.8], "confidence": 0.9}]},
    643: "这不是合法的 JSON",
    644: {"result": []},
    645: {"objects": [{"name": "x", "bbox": [1200, 100, 500, 200]}]},
    646: {"objects": []},
    647: {"objects": [{"name": "杯子", "bbox": [10, 20, 200, 300], "confidence": 1.5}]},
}


def png_width(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", data[16:24])[0]
    return None


class MockState:
    def __init__(self):
        self.model_present = True
        self.chat_count = 0
        self.requests = []


STATE = MockState()


class MockOllama(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/version":
            self._send(200, {"version": "0.40.24"})
        elif self.path == "/api/tags":
            models = []
            if STATE.model_present:
                models.append({
                    "name": "qwen3-vl:8b", "model": "qwen3-vl:8b",
                    "size": 6190971699, "digest": "sha256:mockdigest",
                    "modified_at": "2026-12-18T19:00:00+08:00",
                    "details": {"parent_model": "", "format": "gguf",
                                "family": "qwen3vl", "families": ["qwen3vl"],
                                "parameter_size": "8.19B",
                                "quantization_level": "Q4_K_M"}})
            else:
                models.append({"name": "qwen3-vl:4b", "model": "qwen3-vl:4b",
                               "size": 3000000000, "digest": "sha256:other",
                               "modified_at": "2026-12-18T19:00:00+08:00",
                               "details": {"family": "qwen3vl",
                                           "parameter_size": "4B",
                                           "quantization_level": "Q4_K_M"}})
            self._send(200, {"models": models})
        elif self.path == "/api/ps":
            if STATE.chat_count > 0 and STATE.model_present:
                self._send(200, {"models": [{
                    "name": "qwen3-vl:8b", "model": "qwen3-vl:8b",
                    "size": 8500000000, "size_vram": 8500000000,
                    "context_length": 8192,
                    "expires_at": "2026-12-18T20:00:00+08:00"}]})
            else:
                self._send(200, {"models": []})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/api/chat":
            self._send(404, {"error": "not found"})
            return
        n = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(n).decode("utf-8"))
        STATE.requests.append(body)
        STATE.chat_count += 1
        time.sleep(1.5)  # 让采样线程有机会采样
        msgs = body.get("messages") or []
        images = msgs[0].get("images") if msgs else None
        if not images:
            content = "我是 Qwen3-VL 系列视觉语言模型，可以理解图片并识别其中的物体。"
        else:
            img = base64.b64decode(images[0])
            w = png_width(img)
            scen = SCENARIOS.get(w)
            if isinstance(scen, str):
                content = scen
            elif scen is None:
                # 真实 JPEG 等未知图片：返回一个通用合法像素框
                content = json.dumps({"objects": [
                    {"name": "物体", "bbox": [20, 20, 220, 320], "confidence": 0.9}]},
                    ensure_ascii=False)
            else:
                content = json.dumps(scen, ensure_ascii=False)
        resp = {
            "model": body.get("model", "qwen3-vl:8b"),
            "created_at": "2026-12-18T19:30:00+08:00",
            "message": {"role": "assistant", "content": content},
            "done": True, "done_reason": "stop",
            "total_duration": 1_500_000_000,
            "load_duration": 200_000_000,
            "prompt_eval_count": 40, "prompt_eval_duration": 300_000_000,
            "eval_count": 25, "eval_duration": 1_000_000_000,
        }
        self._send(200, resp)


def write_mock_project():
    if os.path.isdir(MOCK):
        shutil.rmtree(MOCK)
    os.makedirs(SCRIPTS)
    os.makedirs(TEST_IMAGES)
    os.makedirs(RESULTS)
    os.makedirs(os.path.join(PROJECT, "ollama", "bin"))
    os.makedirs(os.path.join(PROJECT, "models", "blobs"))
    os.makedirs(os.path.join(MOCK, "bin"))
    for name in ("qwen3vl_detect.py", "run_acceptance.py"):
        shutil.copy2(os.path.join(STAGE, name), os.path.join(SCRIPTS, name))
    for i, w in enumerate(sorted(SCENARIOS), start=1):
        with open(os.path.join(TEST_IMAGES, f"test{i}.png"), "wb") as f:
            f.write(make_png(w, 480))

    # 假 ollama CLI
    ollama = os.path.join(PROJECT, "ollama", "bin", "ollama")
    with open(ollama, "w", encoding="utf-8") as f:
        f.write("""#!/usr/bin/env bash
case "$1" in
  --version) echo "ollama version is 0.40.24" ;;
  show) cat <<'EOF'
  Model
    architecture        qwen3vl
    parameters          8.19B
    context length      262144
    embedding length    4096
    quantization        Q4_K_M

  Capabilities
    completion
    vision
    tools
    thinking
EOF
  ;;
  ps) cat <<'EOF'
NAME          ID              SIZE      PROCESSOR    UNTIL
qwen3-vl:8b   ab12cd34ef56    8.2 GB    100% GPU     4 minutes from now
EOF
  ;;
  list) cat <<'EOF'
NAME            ID              SIZE      MODIFIED
qwen3-vl:8b     ab12cd34ef56    6.2 GB    2 minutes ago
EOF
  ;;
  *) echo "mock ollama: unknown args $*" >&2; exit 1 ;;
esac
""")
    os.chmod(ollama, 0o755)

    # 假 nvidia-smi（前两次调用为基线，之后显示模型已加载）
    counter = os.path.join(MOCK, "nv_counter")
    with open(counter, "w") as f:
        f.write("0")
    nv = os.path.join(MOCK, "bin", "nvidia-smi")
    with open(nv, "w", encoding="utf-8") as f:
        f.write(f"""#!/usr/bin/env bash
COUNTER={counter}
case "$*" in
  *--query-gpu=name,memory.used,memory.total,memory.free*)
    echo "NVIDIA GeForce RTX 5060 Ti, 1500, 16311, 14811" ;;
  *--query-gpu=memory.used,memory.total,memory.free*)
    n=$(cat "$COUNTER"); n=$((n+1)); echo "$n" > "$COUNTER"
    if [ "$n" -le 2 ]; then echo "1500, 16311, 14811"; else echo "8600, 16311, 7711"; fi ;;
  *--query-gpu=name*) echo "NVIDIA GeForce RTX 5060 Ti" ;;
  *--query-compute-apps*)
    echo "12345, /usr/local/bin/ollama, 7850" ;;
  *) echo "mock nvidia-smi: unknown args $*" >&2; exit 1 ;;
esac
""")
    os.chmod(nv, 0o755)
    return ollama, nv


def run(args, env_extra=None, timeout=120):
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if env_extra:
        env.update(env_extra)
    p = subprocess.run([sys.executable] + args, cwd=PROJECT, capture_output=True,
                       text=True, timeout=timeout, env=env, errors="replace")
    return p


def latest_report():
    js = sorted(f for f in os.listdir(RESULTS) if f.endswith(".json"))
    if not js:
        return None, None, None
    jp = os.path.join(RESULTS, js[-1])
    mp = jp[:-5] + ".md"
    with open(jp, encoding="utf-8") as f:
        data = json.load(f)
    md = open(mp, encoding="utf-8").read() if os.path.exists(mp) else None
    return jp, data, md


def clear_results():
    for f in os.listdir(RESULTS):
        os.remove(os.path.join(RESULTS, f))


def image_check_map(data):
    return {c["id"]: c["status"] for c in data["checks"] if c["id"].startswith("image:")}


def main():
    ollama, nv = write_mock_project()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockOllama)
    port = srv.server_address[1]
    host = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    print(f"mock ollama: {host}  project: {PROJECT}")

    # ============ 1) 单张合法图片全流程 ============
    print("\n[1] 全流程（仅 test1.png，像素坐标合法）")
    clear_results()
    p = run(["scripts/run_acceptance.py", "--host", host,
             "--images", "test1.png", "--nvidia-smi", nv])
    check(p.returncode == 0, "exit=0", f"rc={p.returncode}\n{p.stdout[-800:]}\n{p.stderr[-800:]}")
    jp, data, md = latest_report()
    check(data is not None and md is not None, "生成 json+md 报告")
    check(os.path.basename(jp).startswith("acceptance_") and jp.endswith(".json"), "报告命名")
    if data:
        check(data["overall"]["status"] == "PASS", "overall PASS", data["overall"])
        im = data["images"][0]
        check(im["status"] == "PASS" and im["coordinate_convention"] == "pixel", "图片 PASS/像素坐标", im.get("status"))
        check(im["width"] == 640 and im["height"] == 480, "图片尺寸 640x480")
        ck = image_check_map(data)
        check(ck.get("image:test1.png") == "PASS", "check image PASS", ck)
        check(any(c["id"] == "text" and c["status"] == "PASS" for c in data["checks"]), "text PASS")
        check(any(c["id"] == "gpu" and c["status"] == "PASS" for c in data["checks"]), "gpu PASS", [c for c in data["checks"] if c["id"] == "gpu"])
        check(any(c["id"] == "bbox" and c["status"] == "PASS" for c in data["checks"]), "bbox PASS")
        gpu = data["gpu"]
        check(gpu["nvidia_smi"]["available"] is True, "nvidia-smi 可用")
        check(gpu["nvidia_smi"]["peak"]["used_mb"] == 8600, "峰值显存 8600", gpu["nvidia_smi"]["peak"])
        check(gpu["nvidia_smi"]["peak_delta_mb"] == 7100, "峰值增量 7100", gpu["nvidia_smi"].get("peak_delta_mb"))
        check(gpu["ollama_ps"]["processor"] == "100% GPU", "PROCESSOR=100% GPU", gpu["ollama_ps"].get("processor"))
        check(gpu["compute_apps"]["ollama_process_found"] is True, "compute-apps 见 ollama 进程")
        check(gpu["api_ps"]["model"]["vram_ratio"] == 1.0, "/api/ps vram_ratio=1.0")
        check(gpu["ollama_list"]["model_listed"] is True, "ollama list 含模型")
        check(data["service"]["cli"]["version"] == "0.40.24", "CLI version")
        check("vision" in (data["service"]["show"]["capabilities"] or []), "show 含 vision")
        # 验证请求体：schema / 参数 / 图像
        img_reqs = [r for r in STATE.requests if (r.get("messages") or [{}])[0].get("images")]
        check(len(img_reqs) >= 1, "收到图片请求")
        r0 = img_reqs[-1]
        check(isinstance(r0.get("format"), dict) and "objects" in r0["format"].get("properties", {}), "format=SCHEMA")
        check(r0.get("stream") is False, "stream=False")
        check(r0["options"].get("num_ctx") == 8192 and r0["options"].get("temperature") == 0.1, "options num_ctx/temperature")
        check(r0["model"] == "qwen3-vl:8b", "model 默认 qwen3-vl:8b")
        prompt = r0["messages"][0]["content"]
        check("640 像素" in prompt and "480 像素" in prompt, "提示词含图片尺寸")
        check("think" not in r0, "默认不发送 think")
        print("  MD 片段: " + " / ".join(l.strip() for l in md.splitlines() if l.strip().startswith("**"))[:120])

    # ============ 2) bbox 0-1000 归一化 ============
    print("\n[2] test2.png（疑似 0–1000 归一化，越界）")
    clear_results()
    p = run(["scripts/run_acceptance.py", "--host", host, "--skip-text",
             "--images", "test2.png", "--nvidia-smi", nv])
    jp, data, md = latest_report()
    check(p.returncode == 0, "exit=0（WARN 不阻塞）", f"rc={p.returncode}\n{p.stdout[-500:]}\n{p.stderr[-500:]}")
    if data:
        im = data["images"][0]
        check(im["status"] == "WARN", "图片 WARN", im.get("status"))
        check(im["coordinate_convention"] == "normalized_0_1000", "convention normalized_0_1000", im.get("coordinate_convention"))
        check(im["suspected_normalization"] == "0-1000", "suspected 0-1000")
        check(im["out_of_range_count"] == 1, "越界 1 个")
        o = im["objects"][0]
        check(o["within_image"] is False and o["suspected_normalized"] == "0-1000", "对象越界+疑似 0-1000", o)
        check(o["suggested_pixel_bbox"] == [128, 72, 513, 336], "换算 bbox [128,72,513,336]", o.get("suggested_pixel_bbox"))
        check(data["overall"]["warn_count"] >= 2, "warn 计数 >=2", data["overall"])
        ck = image_check_map(data)
        check(ck.get("image:test2.png") == "WARN", "check image WARN", ck)
        check(any(c["id"] == "bbox" and c["status"] == "WARN" for c in data["checks"]), "bbox check WARN")
        check(md and "0–1000" in md and "bbox 越界" in md, "MD 标注 0–1000/bbox 越界")
        check("128" in md and "513" in md, "MD 含换算 bbox")
        check(any(c["id"] == "text" and c["status"] == "SKIP" for c in data["checks"]), "skip-text SKIP")
        check(any(c["id"] == "gpu" and c["status"] == "PASS" for c in data["checks"]), "跳过文本后仍能 GPU PASS", [c for c in data["checks"] if c["id"] == "gpu"])

    # ============ 3) bbox 0-1 疑似归一化 ============
    print("\n[3] test3.png（坐标全 ≤1，疑似 0–1 归一化）")
    clear_results()
    p = run(["scripts/run_acceptance.py", "--host", host, "--images", "test3.png",
             "--nvidia-smi", nv])
    jp, data, md = latest_report()
    check(p.returncode == 0, "exit=0", f"rc={p.returncode}")
    if data:
        im = data["images"][0]
        check(im["status"] == "WARN", "图片 WARN", im.get("status"))
        check(im["coordinate_convention"] == "suspected_normalized_0_1", "convention suspected_normalized_0_1", im.get("coordinate_convention"))
        check(im["suspected_normalization"] == "0-1", "suspected 0-1")
        o = im["objects"][0]
        check(o["suggested_pixel_bbox"] == [64, 96, 321, 384], "换算 bbox", o.get("suggested_pixel_bbox"))
        check(md and "0–1" in md and "疑似" in md, "MD 标注 0–1")
        check(any(c["id"] == "bbox" and c["status"] == "WARN" for c in data["checks"]), "bbox check WARN")

    # ============ 4) 非法 JSON / 结构错误 / 未知越界 / 空 objects / confidence 警告 ============
    print("\n[4] 失败与警告分支（test4..test8）")
    clear_results()
    p = run(["scripts/run_acceptance.py", "--host", host, "--skip-text",
             "--images", "test4.png", "test5.png", "test6.png", "test7.png", "test8.png",
             "--nvidia-smi", nv])
    jp, data, md = latest_report()
    check(p.returncode == 1, "存在 FAIL → exit=1", f"rc={p.returncode}")
    if data:
        ck = image_check_map(data)
        check(ck.get("image:test4.png") == "FAIL", "test4 非法 JSON FAIL", ck)
        check(ck.get("image:test5.png") == "FAIL", "test5 结构不符 FAIL", ck)
        check(ck.get("image:test6.png") == "FAIL", "test6 越界未知约定 FAIL", ck)
        check(ck.get("image:test7.png") == "WARN", "test7 objects 空 WARN", ck)
        check(ck.get("image:test8.png") == "WARN", "test8 confidence 警告 WARN", ck)
        by = {im["name"]: im for im in data["images"]}
        check(by["test4.png"]["json_valid"] is False, "test4 json_valid False")
        check(by["test5.png"]["json_valid"] is True and by["test5.png"]["schema_ok"] is False, "test5 schema_ok False")
        check(by["test6.png"]["coordinate_convention"] == "out_of_range_unknown", "test6 unknown", by["test6.png"]["coordinate_convention"])
        check(by["test7.png"]["coordinate_convention"] == "no_objects", "test7 no_objects")
        check(any(c["id"] == "bbox" and c["status"] == "FAIL" for c in data["checks"]), "bbox check FAIL")
        check(md and "这不是合法的 JSON" in md, "MD 显示原始输出/错误")
        check(data["overall"]["status"] == "FAIL" and data["overall"]["exit_code"] == 1, "overall FAIL/1")

    # ============ 5) 默认自动发现 test*.png（8 张） ============
    print("\n[5] 默认发现 test_images/test*.png（8 张）")
    clear_results()
    p = run(["scripts/run_acceptance.py", "--host", host, "--nvidia-smi", nv])
    jp, data, md = latest_report()
    check(p.returncode == 1, "exit=1（含失败图）", f"rc={p.returncode}")
    if data:
        check(len(data["images"]) == 8, "发现 8 张图", len(data["images"]))
        check(data["bbox_summary"]["json_valid"] == 7, "json 合法 7 张", data["bbox_summary"])
        check(data["bbox_summary"]["normalized_0_1000_images"] == 1, "0-1000 1 张")
        check(data["bbox_summary"]["suspected_normalized_0_1_images"] == 1, "0-1 1 张")
        check(data["bbox_summary"]["out_of_range_unknown_images"] == 1, "unknown 1 张")
        check(data["bbox_summary"]["no_objects_images"] == 1, "no_objects 1 张")
        check(data["bbox_summary"]["pixel_in_range_images"] == 2, "pixel 2 张", data["bbox_summary"]["pixel_in_range_images"])

    # ============ 6) nvidia-smi 不可用 → WARN 且继续 ============
    print("\n[6] nvidia-smi 不可用（模拟沙箱）→ GPU WARN 继续")
    clear_results()
    p = run(["scripts/run_acceptance.py", "--host", host, "--images", "test1.png",
             "--nvidia-smi", "/nonexistent/nvidia-smi"])
    check(p.returncode == 0, "exit=0", f"rc={p.returncode}\n{p.stdout[-800:]}\n{p.stderr[-400:]}")
    jp, data, md = latest_report()
    if data:
        gpu_ck = [c for c in data["checks"] if c["id"] == "gpu"]
        check(gpu_ck and gpu_ck[0]["status"] == "WARN", "GPU WARN", gpu_ck)
        check(data["gpu"]["nvidia_smi"]["available"] is False, "nvidia_smi available False")
        check(data["gpu"]["ollama_ps"]["processor"] == "100% GPU", "仍记录 PROCESSOR")
        check(data["gpu"]["api_ps"]["model"]["vram_ratio"] == 1.0, "仍记录 /api/ps")
        check(any("nvidia-smi 不可用" in n for n in data["gpu"]["notes"]), "notes 说明 nvidia-smi 不可用", data["gpu"]["notes"])

    # ============ 7) --nvidia-smi none / --ollama-bin none ============
    print("\n[7] --nvidia-smi none 与 --ollama-bin none")
    clear_results()
    p = run(["scripts/run_acceptance.py", "--host", host, "--images", "test1.png",
             "--nvidia-smi", "none", "--ollama-bin", "none"])
    jp, data, md = latest_report()
    check(p.returncode == 0, "exit=0", f"rc={p.returncode}\n{p.stdout[-800:]}")
    if data:
        ck = {c["id"]: c["status"] for c in data["checks"]}
        check(ck.get("cli.version") == "SKIP" and ck.get("cli.show") == "SKIP", "CLI checks SKIP", ck)
        check(ck.get("gpu") == "PASS", "gpu PASS（API 判定）", ck.get("gpu"))
        check(data["gpu"]["api_ps"]["model"]["vram_ratio"] == 1.0, "/api/ps 判定")

    # ============ 8) 模型未拉取 → exit 2 + 清晰报错 ============
    print("\n[8] 模型未拉取 → exit=2 清晰报错")
    STATE.model_present = False
    clear_results()
    p = run(["scripts/run_acceptance.py", "--host", host, "--images", "test1.png",
             "--nvidia-smi", nv])
    STATE.model_present = True
    jp, data, md = latest_report()
    check(p.returncode == 2, "exit=2", f"rc={p.returncode}")
    check("未拉取" in p.stderr and "pull qwen3-vl:8b" in p.stderr, "stderr 含拉取提示", p.stderr[-600:])
    check(data is not None and data["overall"]["exit_code"] == 2, "仍生成报告且 exit_code=2")
    if data:
        check(any(c["id"] == "model.present" and c["status"] == "FAIL" for c in data["checks"]), "model.present FAIL")
    check(md and "未拉取" in md, "MD 含未拉取说明")

    # ============ 9) 服务未启动 → exit 2 + 清晰报错 ============
    print("\n[9] 服务未启动 → exit=2 清晰报错")
    clear_results()
    tmp = socket.socket()
    tmp.bind(("127.0.0.1", 0))
    dead_port = tmp.getsockname()[1]
    tmp.close()
    dead_host = f"http://127.0.0.1:{dead_port}"
    p = run(["scripts/run_acceptance.py", "--host", dead_host, "--nvidia-smi", nv])
    jp, data, md = latest_report()
    check(p.returncode == 2, "exit=2", f"rc={p.returncode}")
    check("无法连接 Ollama" in p.stderr and "systemctl --user" in p.stderr, "stderr 含服务排查提示", p.stderr[-700:])
    check(data is not None and data["overall"]["exit_code"] == 2, "仍生成失败报告")
    if data:
        check(any(c["id"] == "service.version" and c["status"] == "FAIL" for c in data["checks"]), "service.version FAIL")
    check(md and "无法连接" in md, "MD 含无法连接说明")

    # ============ 10) 无图片 → exit=1 ============
    print("\n[10] 无图片（--images 不存在 / 空 test_images）→ exit=1")
    clear_results()
    p = run(["scripts/run_acceptance.py", "--host", host, "--images", "nope.png",
             "--nvidia-smi", nv])
    jp, data, md = latest_report()
    check(p.returncode == 1, "exit=1", f"rc={p.returncode}")
    if data:
        ck = {c["id"]: c["status"] for c in data["checks"]}
        check(ck.get("images.discovery") == "FAIL", "images.discovery FAIL", ck)
        check(ck.get("bbox") == "FAIL", "bbox FAIL", ck)
    # 恢复 test_images 再继续
    for i, w in enumerate(sorted(SCENARIOS), start=1):
        with open(os.path.join(TEST_IMAGES, f"test{i}.png"), "wb") as f:
            f.write(make_png(w, 480))

    # ============ 11) 识别脚本 qwen3vl_detect.py ============
    print("\n[11] qwen3vl_detect.py 行为")
    img1 = os.path.join(TEST_IMAGES, "test1.png")
    p = run(["scripts/qwen3vl_detect.py", img1, "--host", host])
    check(p.returncode == 0, "detect 正常 exit=0", f"rc={p.returncode}\n{p.stderr[-500:]}")
    try:
        out = json.loads(p.stdout)
        check(len(out.get("objects", [])) == 2, "stdout 为 JSON 且 2 个物体", out)
    except Exception as e:
        check(False, "stdout JSON 解析", f"{e}: {p.stdout[:200]}")
    check("总耗时" in p.stderr and "tok/s" in p.stderr, "stderr 含耗时/速度")
    saved = os.path.join(MOCK, "saved.json")
    p = run(["scripts/qwen3vl_detect.py", img1, "--host", host, "--save-json", saved])
    check(p.returncode == 0 and os.path.isfile(saved), "--save-json 写入")
    if os.path.isfile(saved):
        check(json.load(open(saved, encoding="utf-8"))["objects"][0]["name"] == "白色杯子", "保存内容正确")

    # 归一化 0-1000 图片：exit 0，但 stderr 提示越界/换算
    p = run(["scripts/qwen3vl_detect.py", os.path.join(TEST_IMAGES, "test2.png"), "--host", host])
    check(p.returncode == 0, "detect 0-1000 图 exit=0", f"rc={p.returncode}")
    check("bbox 越界" in p.stderr or "0–1000" in p.stderr, "stderr 提示越界/归一化", p.stderr[-500:])
    check("128" in p.stderr, "stderr 给出换算坐标")

    # 非法 JSON → exit 2
    p = run(["scripts/qwen3vl_detect.py", os.path.join(TEST_IMAGES, "test4.png"), "--host", host])
    check(p.returncode == 2, "detect 非法 JSON → exit=2", f"rc={p.returncode}")
    check("不是合法 JSON" in p.stderr, "stderr 说明非法 JSON")

    # 结构不符 → exit 2
    p = run(["scripts/qwen3vl_detect.py", os.path.join(TEST_IMAGES, "test5.png"), "--host", host])
    check(p.returncode == 2, "detect 结构不符 → exit=2", f"rc={p.returncode}")
    check("不符合约定结构" in p.stderr, "stderr 说明结构不符")

    # --raw / --prompt
    p = run(["scripts/qwen3vl_detect.py", img1, "--host", host, "--raw"])
    check(p.returncode == 0 and "白色杯子" in p.stdout and p.stdout.strip().startswith("{"), "--raw 输出原文", p.stdout[:100])
    p = run(["scripts/qwen3vl_detect.py", img1, "--host", host, "--prompt", "图里有哪些物体？"])
    check(p.returncode == 0 and "白色杯子" in p.stdout, "--prompt 自由回答")
    check(any("图里有哪些物体？" == (r.get("messages") or [{}])[0].get("content") for r in STATE.requests), "自定义 prompt 传入")

    # --no-think
    p = run(["scripts/qwen3vl_detect.py", img1, "--host", host, "--no-think"])
    check(p.returncode == 0, "--no-think exit=0")
    check(STATE.requests[-1].get("think") is False, "--no-think 发送 think=false")

    # 读图失败 → exit 1
    p = run(["scripts/qwen3vl_detect.py", "no_such_file.jpg", "--host", host])
    check(p.returncode == 1, "读图失败 → exit=1", f"rc={p.returncode}")
    # 连接失败 → exit 1
    p = run(["scripts/qwen3vl_detect.py", img1, "--host", dead_host])
    check(p.returncode == 1, "连接失败 → exit=1", f"rc={p.returncode}")
    check("无法连接 Ollama" in p.stderr and "systemctl --user" in p.stderr, "连接失败提示", p.stderr[-400:])
    # 相对路径脚本调用（cwd=PROJECT）
    p = run(["scripts/qwen3vl_detect.py", "test_images/test1.png", "--host", host])
    check(p.returncode == 0, "相对路径调用 scripts/qwen3vl_detect.py test_images/...", f"rc={p.returncode}")

    # ============ 12) analyze_objects 单元测试 ============
    print("\n[12] analyze_objects / image_size 单元测试")
    sys.path.insert(0, SCRIPTS)
    sys.dont_write_bytecode = True
    import qwen3vl_detect as d
    a = d.analyze_objects({"objects": [{"name": "a", "bbox": [10, 10, 20, 20]}]}, 100, 100)
    check(a["schema_ok"] and a["coordinate_convention"] == "pixel" and a["out_of_range_count"] == 0, "像素坐标")
    a = d.analyze_objects({"objects": [{"name": "a", "bbox": [10, 10, 20, 200]}]}, 100, 100)
    check(a["coordinate_convention"] == "normalized_0_1000" and a["out_of_range_count"] == 1, "0-1000（单轴越界）")
    a = d.analyze_objects({"objects": [{"name": "a", "bbox": [-5, 10, 20, 20]}]}, 100, 100)
    check(a["coordinate_convention"] == "out_of_range_unknown", "负坐标 → unknown")
    a = d.analyze_objects({"objects": [{"name": "a", "bbox": [0.2, 0.2, 0.8, 0.8]}]}, 1000, 1000)
    check(a["coordinate_convention"] == "suspected_normalized_0_1", "大图全 ≤1 疑似 0-1")
    a = d.analyze_objects({"objects": [{"name": "a", "bbox": [0.2, 0.2, 0.8, 0.8]}]}, None, None)
    check(a["coordinate_convention"] == "unknown_size", "尺寸未知")
    a = d.analyze_objects({"objects": [{"name": "a", "bbox": [10, 10, 20, 20]}, {"name": "b", "bbox": [1, 2, 3]}]}, 100, 100)
    check(not a["schema_ok"] and "bbox 长度应为 4" in "".join(a["schema_errors"]), "bbox 长度错误")
    a = d.analyze_objects({"objects": [{"name": "a", "bbox": [50, 50, 10, 10]}]}, 100, 100)
    check(any("顺序异常" in i for i in a["objects"][0]["issues"]), "顺序异常 warning")
    a = d.analyze_objects([1, 2], 100, 100)
    check(not a["schema_ok"] and a["coordinate_convention"] == "invalid", "顶层非对象")
    a = d.analyze_objects({"objects": [{"name": "a", "bbox": [98, 10, 102, 20]}]}, 100, 100)
    check(a["objects"][0]["within_image"] is True and any("轻微越界" in i for i in a["objects"][0]["issues"]), "容差内轻微越界")
    check(d.image_size(make_png(321, 123)) == (321, 123), "image_size PNG")
    # 真实 JPEG 头（SOF0）：造一个最小 JFIF 头
    jpg = (b"\xff\xd8" + b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
           + b"\xff\xc0" + struct.pack(">H", 17) + b"\x08" + struct.pack(">HH", 720, 1280) + b"\x03\x01\x11\x00\x02\x11\x01\x03\x11\x01"
           + b"\xff\xd9")
    check(d.image_size(jpg) == (1280, 720), "image_size JPEG", d.image_size(jpg))
    import run_acceptance as ra
    rows = ra.parse_ollama_ps("NAME  ID  SIZE  PROCESSOR  UNTIL\nqwen3-vl:8b abcd 8.2 GB 100% GPU 4 minutes from now")
    check(rows and rows[0]["name"] == "qwen3-vl:8b" and rows[0]["processor"] == "100% GPU",
          "ollama ps 单空格兜底", rows)
    rows = ra.parse_ollama_ps("qwen3-vl:8b  abcd  8.2 GB  100% GPU  4 minutes from now")
    check(rows and rows[0]["processor"] == "100% GPU", "ollama ps 无表头兜底", rows)
    rows = ra.parse_ollama_ps("NAME ID SIZE PROCESSOR UNTIL\nqwen3-vl:8b abcd 8.2 GB 100% CPU 4 minutes from now")
    check(rows and rows[0]["processor"] == "100% CPU", "ollama ps 100% CPU 解析", rows)
    check(ra.parse_ollama_list("NAME ID SIZE MODIFIED\nqwen3-vl:8b abcd 6.2 GB just now") == ["qwen3-vl:8b"], "ollama list 单空格")

    # ============ 13) 真实 test_images/test*.jpg（JPEG 尺寸解析 + 默认发现） ============
    print("\n[13] 真实 test_images/test*.jpg（若已就绪）")
    real_dir = "/home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models/test_images"
    real_jpgs = sorted(glob.glob(os.path.join(real_dir, "test*.jpg")))
    if real_jpgs:
        for f in os.listdir(TEST_IMAGES):
            os.remove(os.path.join(TEST_IMAGES, f))
        for f in real_jpgs:
            shutil.copy2(f, TEST_IMAGES)
        clear_results()
        p = run(["scripts/run_acceptance.py", "--host", host, "--nvidia-smi", nv])
        jp, data, md = latest_report()
        check(p.returncode == 0, "真实 jpg 默认发现 → exit=0",
              f"rc={p.returncode}\n{p.stdout[-900:]}\n{p.stderr[-400:]}")
        if data:
            check(len(data["images"]) == 4, "发现 4 张 jpg", len(data["images"]))
            sizes = {im["name"]: [im["width"], im["height"]] for im in data["images"]}
            check(sizes.get("test1.jpg") == [1270, 956], "test1 尺寸 1270×956", sizes)
            check(sizes.get("test2.jpg") == [1280, 960], "test2 尺寸 1280×960", sizes)
            check(sizes.get("test3.jpg") == [1280, 823], "test3 尺寸 1280×823（progressive JPEG）", sizes)
            check(sizes.get("test4.jpg") == [1280, 960], "test4 尺寸 1280×960", sizes)
            check(all(im["coordinate_convention"] == "pixel" and im["status"] == "PASS"
                      for im in data["images"]), "真实图全部 PASS / 像素坐标",
                  [(im["name"], im["status"], im["coordinate_convention"]) for im in data["images"]])
            check(data["overall"]["status"] == "PASS", "overall PASS", data["overall"])
            check(md and "1270×956" in md, "MD 含真实尺寸")
    else:
        print("  (跳过：真实 test_images 尚未就绪)")

    srv.shutdown()
    print("\n" + "=" * 60)
    if FAILS:
        print(f"自检失败 {len(FAILS)} 项:")
        for f in FAILS:
            print("  -", f)
        return 1
    print("全部自检通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
