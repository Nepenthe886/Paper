#!/usr/bin/env python3
"""Ollama + Qwen3-VL-8B 验收脚本（纯 Python 标准库，无第三方依赖）。

用途：模型就绪后运行一次，自动完成 T1–T4 验收并生成 JSON + Markdown 报告：
  1. 服务与模型：/api/version、/api/tags、/api/ps、`ollama --version`、`ollama show`；
  2. 文本对话：POST /api/chat（非流式），记录回复、总耗时、生成 tok/s；
  3. 图片识别：对 test_images/test*.jpg 逐张做物体识别（与 scripts/qwen3vl_detect.py
     相同的提示词 / JSON schema / 参数，直接 import 复用），校验：
       - 输出是否合法 JSON、是否符合 {"objects":[{name,bbox,confidence?}]} 结构；
       - bbox 是否在图像像素范围内；若越界，检测是否疑似归一化坐标（0–1 或 0–1000），
         并在报告中标注及给出换算后的像素 bbox；
  4. GPU / 显存：推理期间采样 nvidia-smi（显存与计算进程），并调用 `ollama ps`
     获取 PROCESSOR、`ollama list`、/api/ps 的 size_vram/size；
  5. 结果写入 results/acceptance_<YYYYmmdd-HHMMSS>.json 与同名 .md，stdout 打印摘要。

用法（在项目根目录 /home/nepenthe/zmf/Paper/paper_ws/src/multimodal_models 下）:
    python3 scripts/run_acceptance.py
    python3 scripts/run_acceptance.py --skip-text
    python3 scripts/run_acceptance.py --images test1.jpg test2.jpg
    python3 scripts/run_acceptance.py --images test1.jpg,test2.jpg
    python3 scripts/run_acceptance.py --host http://127.0.0.1:11434 --model qwen3-vl:8b
    python3 scripts/run_acceptance.py --ollama-bin ollama/bin/ollama --nvidia-smi nvidia-smi
    python3 scripts/run_acceptance.py --no-think          # 可选：请求中带 think=false

退出码:
    0  全部检查通过（允许 WARN：可用但需关注，例如 bbox 疑似归一化已识别并标注）
    1  存在 FAIL 检查项（如识别失败、输出非法、GPU 未生效、缺少测试图片等）
    2  无法执行验收（Ollama 服务未启动 / 模型未拉取 / 报告无法写入 / 脚本异常）

说明:
  * 服务未启动或模型未拉取时会给出明确的排查/拉取命令提示（见 README.md），
    仍会尽量写出一份带错误信息的验收报告。
  * 推理期间 nvidia-smi / `ollama ps` 由后台线程周期采样；nvidia-smi 不可用时
    不会中断脚本，GPU 判定会降级为 WARN 并说明（改以 /api/ps + PROCESSOR 为准）。
  * 脚本不会自动拉取模型、不会修改任何系统配置；仅读图片、请求本地 Ollama、
    执行 ollama CLI 与 nvidia-smi 只读查询，并写 results/ 下的报告。
"""

import argparse
import datetime
import getpass
import glob
import http.client
import json
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.dont_write_bytecode = True  # 不在目标 scripts/ 下生成 __pycache__
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import qwen3vl_detect as detector  # noqa: E402

DEFAULT_MODEL = detector.DEFAULT_MODEL
DEFAULT_HOST = detector.DEFAULT_HOST
DEFAULT_NUM_CTX = detector.DEFAULT_NUM_CTX
DEFAULT_TEMPERATURE = detector.DEFAULT_TEMPERATURE
DEFAULT_TIMEOUT = detector.DEFAULT_TIMEOUT
MIN_OLLAMA_VERSION = "0.12.7"
TEXT_PROMPT = "用一句话介绍你自己"
GPU_SAMPLE_INTERVAL = 1.0

STATUS_RANK = {"SKIP": -1, "PASS": 0, "WARN": 1, "FAIL": 2}
STATUS_BADGE = {"PASS": "✅ PASS", "WARN": "⚠️ WARN", "FAIL": "❌ FAIL", "SKIP": "⏭️ SKIP"}


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------

def short(text, limit=200):
    s = "" if text is None else str(text)
    s = " ".join(s.split())
    return s if len(s) <= limit else s[:limit - 1] + "…"


def fmt_num(v, nd=2):
    if v is None:
        return "-"
    try:
        return f"{float(v):.{nd}f}"
    except (TypeError, ValueError):
        return str(v)


def fmt_bytes(n):
    if n is None:
        return "-"
    try:
        n = float(n)
    except (TypeError, ValueError):
        return str(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024.0 or unit == "TB":
            return f"{n:.2f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return f"{n:.2f} TB"


def merge_status(a, b):
    return a if STATUS_RANK.get(a, 0) >= STATUS_RANK.get(b, 0) else b


def parse_version(text):
    """从 '0.40.24' / 'ollama version is 0.40.24' 提取 (major, minor, patch)。"""
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", str(text or ""))
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def min_version_tuple():
    return parse_version(MIN_OLLAMA_VERSION) or (0, 12, 7)


def model_matches(name, model):
    if not isinstance(name, str) or not name:
        return False
    if name == model:
        return True
    if ":" not in model and name == model + ":latest":
        return True
    if ":" not in name and model == name + ":latest":
        return True
    return False


def md_cell(v):
    s = "" if v is None else str(v)
    return s.replace("|", "\\|").replace("\n", "<br>")


def status_badge(st):
    return STATUS_BADGE.get(st, st or "-")


def conv_label(conv):
    return detector.CONVENTION_LABELS.get(conv, conv or "-")


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def http_request(host, path, payload=None, timeout=10):
    """GET（payload=None）或 POST JSON；永不抛异常，返回结构化结果。"""
    url = host.rstrip("/") + path
    headers = {"Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    method = "POST" if payload is not None else "GET"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    out = {"url": url, "ok": False, "status": None, "data": None,
           "error": None, "elapsed_s": None}
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            out["status"] = getattr(resp, "status", None)
    except urllib.error.HTTPError as e:
        out["status"] = e.code
        try:
            body = e.read()
        except Exception:
            body = b""
        text = body.decode("utf-8", "replace")
        try:
            out["data"] = json.loads(text)
        except Exception:
            pass
        out["error"] = f"HTTP {e.code}: {short(text, 400)}"
        out["elapsed_s"] = round(time.time() - t0, 3)
        return out
    except (urllib.error.URLError, TimeoutError, OSError,
            http.client.HTTPException, ValueError) as e:
        reason = getattr(e, "reason", None) or e
        out["error"] = f"连接失败/超时: {reason}"
        out["elapsed_s"] = round(time.time() - t0, 3)
        return out
    out["elapsed_s"] = round(time.time() - t0, 3)
    try:
        out["data"] = json.loads(body.decode("utf-8"))
        out["ok"] = True
    except (ValueError, UnicodeDecodeError) as e:
        out["error"] = f"响应不是合法 JSON: {e}"
    return out


def extract_metrics(data, client_elapsed):
    """从 /api/chat 响应提取耗时 / token / tok/s 指标。"""
    data = data or {}
    total_ns = data.get("total_duration")
    load_ns = data.get("load_duration")
    prompt_count = data.get("prompt_eval_count")
    prompt_ns = data.get("prompt_eval_duration")
    eval_count = data.get("eval_count")
    eval_ns = data.get("eval_duration")
    tps = None
    tps_client = None
    if isinstance(eval_count, (int, float)) and isinstance(eval_ns, (int, float)) and eval_ns > 0:
        tps = eval_count / (eval_ns / 1e9)
    if isinstance(eval_count, (int, float)) and client_elapsed and client_elapsed > 0:
        tps_client = eval_count / client_elapsed
    return {
        "client_elapsed_s": round(float(client_elapsed), 3),
        "server_total_s": round(total_ns / 1e9, 3) if isinstance(total_ns, (int, float)) else None,
        "load_s": round(load_ns / 1e9, 3) if isinstance(load_ns, (int, float)) else None,
        "prompt_tokens": prompt_count,
        "prompt_eval_s": round(prompt_ns / 1e9, 3) if isinstance(prompt_ns, (int, float)) else None,
        "eval_tokens": eval_count,
        "eval_s": round(eval_ns / 1e9, 3) if isinstance(eval_ns, (int, float)) else None,
        "tokens_per_sec": round(tps, 2) if tps is not None else None,
        "tokens_per_sec_client": round(tps_client, 2) if tps_client is not None else None,
        "done_reason": data.get("done_reason"),
    }


# ---------------------------------------------------------------------------
# 命令 / 路径解析
# ---------------------------------------------------------------------------

def run_cmd(cmd, timeout=20, env_extra=None):
    """执行只读命令，返回 {ok, returncode, stdout, stderr, error, cmd}；永不抛异常。"""
    out = {"cmd": list(cmd) if cmd else [], "ok": False, "returncode": None,
           "stdout": "", "stderr": "", "error": None}
    if not cmd:
        out["error"] = "命令未配置"
        return out
    env = os.environ.copy()
    if env_extra:
        env.update({k: str(v) for k, v in env_extra.items()})
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           env=env, errors="replace")
        out["returncode"] = p.returncode
        out["stdout"] = (p.stdout or "").strip()
        out["stderr"] = (p.stderr or "").strip()
        out["ok"] = p.returncode == 0
        if not out["ok"] and not out["stderr"]:
            out["error"] = f"退出码 {p.returncode}"
    except FileNotFoundError:
        out["error"] = f"找不到命令: {cmd[0]}"
    except subprocess.TimeoutExpired:
        out["error"] = f"命令超时（{timeout}s）: {' '.join(cmd[:2])}"
    except OSError as e:
        out["error"] = str(e)
    return out


def resolve_ollama_bin(value):
    """定位 ollama CLI：显式 --ollama-bin > <项目>/ollama/bin/ollama > PATH。"""
    if value is not None:
        v = value.strip()
        if v.lower() in ("none", "off", "-"):
            return {"cmd": None, "path": None, "source": "disabled",
                    "note": "已按 --ollama-bin none 跳过 CLI 检查"}
        if os.path.sep in v or v.startswith("."):
            if os.path.isfile(v) and os.access(v, os.X_OK):
                return {"cmd": [os.path.abspath(v)], "path": os.path.abspath(v),
                        "source": "explicit", "note": None}
            return {"cmd": None, "path": v, "source": "not-executable",
                    "note": f"指定的 ollama CLI 不存在或不可执行: {v}"}
        found = shutil.which(v)
        if found:
            return {"cmd": [found], "path": found, "source": "explicit", "note": None}
        return {"cmd": None, "path": None, "source": "not-found",
                "note": f"PATH 中找不到指定的 ollama CLI: {v}"}
    target = os.path.join(BASE, "ollama", "bin", "ollama")
    if os.path.isfile(target):
        if os.access(target, os.X_OK):
            return {"cmd": [target], "path": target, "source": "target", "note": None}
        return {"cmd": None, "path": target, "source": "not-executable",
                "note": f"目标运行时 CLI 不可执行（权限?）: {target}"}
    found = shutil.which("ollama")
    if found:
        return {"cmd": [found], "path": found, "source": "PATH", "note": None}
    return {"cmd": None, "path": None, "source": "not-found",
            "note": f"未找到 ollama CLI（{target} 不存在，PATH 中也没有）"}


def resolve_nvidia_smi(value):
    v = (value if value is not None else "nvidia-smi").strip()
    if v.lower() in ("", "none", "off", "false", "no"):
        return {"cmd": None, "source": "disabled", "note": "已按 --nvidia-smi none 禁用"}
    try:
        parts = shlex.split(v)
    except ValueError as e:
        return {"cmd": None, "source": "invalid", "note": f"--nvidia-smi 参数无法解析: {e}"}
    if not parts:
        return {"cmd": None, "source": "disabled", "note": "已按 --nvidia-smi none 禁用"}
    exe = parts[0]
    if os.path.sep in exe or exe.startswith("."):
        if os.path.isfile(exe) and os.access(exe, os.X_OK):
            return {"cmd": [os.path.abspath(exe)] + parts[1:], "source": "explicit", "note": None}
        return {"cmd": None, "source": "not-executable",
                "note": f"nvidia-smi 不可执行或不存在: {exe}"}
    found = shutil.which(exe)
    if found:
        return {"cmd": [found] + parts[1:], "source": "PATH", "note": None}
    return {"cmd": None, "source": "not-found", "note": f"PATH 中找不到: {exe}"}


def resolve_images(base, spec):
    """解析待测图片：默认自动发现 test_images/test*.jpg(.jpeg/.png)；返回列表元素
    {"given": 原始输入, "path": 绝对路径或 None, "display": 显示名}。"""
    if not spec:
        found = set()
        for pat in ("test*.jpg", "test*.JPG", "test*.jpeg", "test*.JPEG",
                    "test*.png", "test*.PNG"):
            found.update(glob.glob(os.path.join(base, "test_images", pat)))
        return [{"given": os.path.basename(p), "path": os.path.abspath(p),
                 "display": os.path.basename(p)} for p in sorted(found)]
    result = []
    seen = set()
    for raw in spec:
        for token in str(raw).split(","):
            token = token.strip()
            if not token:
                continue
            candidates = []
            if os.path.isabs(token):
                candidates.append(token)
            else:
                candidates.append(os.path.abspath(token))
                candidates.append(os.path.join(base, token))
                candidates.append(os.path.join(base, "test_images", token))
                if not os.path.splitext(token)[1]:
                    for ext in (".jpg", ".jpeg", ".png", ".JPG", ".JPEG", ".PNG"):
                        candidates.append(os.path.join(base, "test_images", token + ext))
                        candidates.append(os.path.abspath(token + ext))
            chosen = next((os.path.abspath(c) for c in candidates if os.path.isfile(c)), None)
            if chosen:
                if chosen in seen:
                    continue
                seen.add(chosen)
            result.append({"given": token, "path": chosen,
                           "display": os.path.basename(chosen) if chosen else token})
    return result


# ---------------------------------------------------------------------------
# nvidia-smi / ollama CLI 查询与解析
# ---------------------------------------------------------------------------

def query_gpu_memory(cmd):
    r = run_cmd(cmd + ["--query-gpu=memory.used,memory.total,memory.free",
                       "--format=csv,noheader,nounits"], timeout=10)
    if not r["ok"]:
        return {"ok": False, "error": r["error"] or r["stderr"] or f"退出码 {r['returncode']}"}
    gpus = []
    for line in r["stdout"].splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            used, total, free = float(parts[0]), float(parts[1]), float(parts[2])
        except ValueError:
            continue
        gpus.append({"used_mb": used, "total_mb": total, "free_mb": free})
    if not gpus:
        return {"ok": False, "error": f"无法解析 nvidia-smi 输出: {short(r['stdout'], 160)}"}
    g0 = gpus[0]
    return {"ok": True, "gpus": gpus, "used_mb": g0["used_mb"],
            "total_mb": g0["total_mb"], "free_mb": g0["free_mb"], "raw": r["stdout"]}


def query_gpu_name(cmd):
    r = run_cmd(cmd + ["--query-gpu=name", "--format=csv,noheader"], timeout=10)
    if r["ok"] and r["stdout"].strip():
        return r["stdout"].splitlines()[0].strip()
    return None


def query_compute_apps(cmd):
    r = run_cmd(cmd + ["--query-compute-apps=pid,process_name,used_memory",
                       "--format=csv,noheader,nounits"], timeout=10)
    if not r["ok"]:
        return {"ok": False, "apps": [],
                "error": r["error"] or r["stderr"] or f"退出码 {r['returncode']}"}
    apps = []
    for line in r["stdout"].splitlines():
        line = line.strip()
        if not line or "no running processes" in line.lower():
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        try:
            mem = float(parts[2])
        except ValueError:
            mem = None
        apps.append({"pid": int(parts[0]), "process_name": parts[1],
                     "used_memory_mb": mem})
    return {"ok": True, "apps": apps, "error": None, "raw": r["stdout"]}


_PS_PROC_RE = re.compile(
    r"\d+(?:\.\d+)?%?\s*(?:GPU|CPU)(?:\s*/\s*\d+(?:\.\d+)?%?\s*(?:GPU|CPU))?")
_PS_SIZE_RE = re.compile(r"^\d+(?:\.\d+)?\s*(?:B|KB|MB|GB|TB)$")
_PS_SIZE_INLINE_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:B|KB|MB|GB|TB)\b")


def _parse_ps_line(s):
    parts = [p.strip() for p in re.split(r"\s{2,}", s) if p.strip()]
    tok = s.split()
    name = tok[0] if tok else (parts[0] if parts else "")
    processor = None
    if len(parts) > 1:
        processor = next((p for p in parts[1:] if re.search(r"GPU|CPU", p)), None)
    if processor is None:
        m = _PS_PROC_RE.search(s)
        processor = m.group(0) if m else None
    size = next((p for p in parts[1:] if _PS_SIZE_RE.match(p)), None)
    if size is None:
        m = _PS_SIZE_INLINE_RE.search(s)
        if m and m.group(0) != name:
            size = m.group(0)
    until = parts[-1] if len(parts) >= 3 and parts[-1] not in (name, processor, size) else None
    return {"name": name, "size": size, "processor": processor,
            "until": until, "raw": s}


def parse_ollama_ps(text):
    """解析 `ollama ps` 表格，返回 [{name, size, processor, until, raw}]。"""
    rows = []
    started = False
    lines = [ln.rstrip() for ln in (text or "").splitlines() if ln.strip()]
    for ln in lines:
        s = ln.strip()
        if not started:
            if s.upper().startswith("NAME"):
                started = True
            continue
        rows.append(_parse_ps_line(s))
    if not rows:  # 表头格式变化时的兜底：解析含 GPU/CPU 的行
        for ln in lines:
            s = ln.strip()
            if "PROCESSOR" in s.upper():
                continue
            if re.search(r"GPU|CPU", s):
                rows.append(_parse_ps_line(s))
    return rows


def parse_ollama_list(text):
    """解析 `ollama list` 的模型名列表。"""
    names = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s or s.upper().startswith("NAME"):
            continue
        names.append(s.split()[0])
    return names


# ---------------------------------------------------------------------------
# GPU 采样
# ---------------------------------------------------------------------------

class GpuSampler:
    """在推理请求进行期间由后台线程周期采样显存 / 计算进程 / ollama ps。"""

    def __init__(self, nvidia_smi_cmd, ollama_cmd, host, interval=GPU_SAMPLE_INTERVAL):
        self.nvidia_smi_cmd = nvidia_smi_cmd
        self.ollama_cmd = ollama_cmd
        self.host = host
        self.interval = interval
        self.enabled = bool(nvidia_smi_cmd or ollama_cmd)

    def gpu_memory(self):
        return query_gpu_memory(self.nvidia_smi_cmd) if self.nvidia_smi_cmd else None

    def compute_apps(self):
        return query_compute_apps(self.nvidia_smi_cmd) if self.nvidia_smi_cmd else None

    def ollama_ps(self):
        if not self.ollama_cmd:
            return None
        r = run_cmd(self.ollama_cmd + ["ps"], timeout=10,
                    env_extra={"OLLAMA_HOST": self.host})
        if not r["ok"]:
            return None
        return {"ok": True, "rows": parse_ollama_ps(r["stdout"]), "raw": r["stdout"]}


def sample_inference(fn, sampler):
    """执行 fn()，同时后台采样 GPU/ollama ps；返回 (fn 结果, 采样数据)。"""
    if sampler is None or not sampler.enabled:
        return fn(), {"enabled": False, "mem": [], "ps": [], "compute_apps": [],
                      "post_mem": None, "post_ps": None, "post_compute_apps": None}
    stop = threading.Event()
    t0 = time.time()
    samples = {"enabled": True, "mem": [], "ps": [], "compute_apps": [],
               "post_mem": None, "post_ps": None, "post_compute_apps": None}

    def loop():
        while not stop.wait(sampler.interval):
            t = round(time.time() - t0, 2)
            mem = sampler.gpu_memory()
            if mem and mem.get("ok"):
                samples["mem"].append({"elapsed_s": t, "used_mb": mem["used_mb"],
                                       "total_mb": mem["total_mb"],
                                       "free_mb": mem["free_mb"]})
                apps = sampler.compute_apps()
                if apps and apps.get("ok") and apps.get("apps"):
                    samples["compute_apps"].append({"elapsed_s": t, "apps": apps["apps"]})
            ps = sampler.ollama_ps()
            if ps and ps.get("ok"):
                samples["ps"].append({"elapsed_s": t, "rows": ps["rows"],
                                      "raw": ps["raw"]})

    th = threading.Thread(target=loop, daemon=True)
    th.start()
    try:
        result = fn()
    finally:
        stop.set()
        th.join(timeout=8)
    t_end = round(time.time() - t0, 2)
    mem = sampler.gpu_memory()
    if mem and mem.get("ok"):
        samples["post_mem"] = {"elapsed_s": t_end, "used_mb": mem["used_mb"],
                               "total_mb": mem["total_mb"], "free_mb": mem["free_mb"]}
    apps = sampler.compute_apps()
    if apps is not None:
        samples["post_compute_apps"] = {"elapsed_s": t_end, "ok": apps.get("ok"),
                                        "apps": apps.get("apps") or [],
                                        "error": apps.get("error")}
    ps = sampler.ollama_ps()
    if ps and ps.get("ok"):
        samples["post_ps"] = {"elapsed_s": t_end, "rows": ps["rows"], "raw": ps["raw"]}
    return result, samples


def summarize_samples(sample_sets):
    mem_samples = []
    ps_snapshots = []
    app_snapshots = []
    for s in sample_sets:
        if not isinstance(s, dict):
            continue
        mem_samples.extend(s.get("mem") or [])
        if s.get("post_mem"):
            mem_samples.append(s["post_mem"])
        ps_snapshots.extend(s.get("ps") or [])
        if s.get("post_ps"):
            ps_snapshots.append(s["post_ps"])
        app_snapshots.extend(s.get("compute_apps") or [])
        pa = s.get("post_compute_apps")
        if pa and pa.get("apps"):
            app_snapshots.append({"elapsed_s": pa.get("elapsed_s"), "apps": pa["apps"]})
    peak = max(mem_samples, key=lambda m: m["used_mb"]) if mem_samples else None
    min_free = min(mem_samples, key=lambda m: m["free_mb"]) if mem_samples else None
    return {"mem_samples": mem_samples, "ps_snapshots": ps_snapshots,
            "app_snapshots": app_snapshots, "peak": peak, "min_free": min_free}


# ---------------------------------------------------------------------------
# 报告骨架 / 检查项
# ---------------------------------------------------------------------------

def add_check(report, cid, title, status, detail):
    report["checks"].append({"id": cid, "title": title, "status": status,
                             "detail": detail})


def new_report(args, host, ollama_info, nvidia_info):
    now = datetime.datetime.now().astimezone()
    return {
        "schema_version": 1,
        "timestamp": now.strftime("%Y%m%d-%H%M%S"),
        "generated_at": now.isoformat(timespec="seconds"),
        "project_root": BASE,
        "system": {
            "hostname": socket.gethostname(),
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "user": getpass.getuser(),
            "cpu_count": os.cpu_count(),
        },
        "config": {
            "host": host,
            "model": args.model,
            "num_ctx": args.num_ctx,
            "temperature": args.temperature,
            "timeout": args.timeout,
            "skip_text": bool(args.skip_text),
            "images_arg": args.images,
            "nvidia_smi": args.nvidia_smi,
            "ollama_bin": ollama_info.get("path"),
            "ollama_bin_source": ollama_info.get("source"),
            "no_think": bool(args.no_think),
            "nvidia_smi_source": nvidia_info.get("source"),
        },
        "overall": {"status": "FAIL", "exit_code": 2, "pass_count": 0,
                    "warn_count": 0, "fail_count": 0, "skip_count": 0,
                    "summary": "未完成"},
        "checks": [],
        "service": {
            "base_url": host,
            "api_version": None,
            "api_version_ok": None,
            "min_required_version": MIN_OLLAMA_VERSION,
            "cli": {"path": ollama_info.get("path"),
                    "source": ollama_info.get("source"),
                    "note": ollama_info.get("note"),
                    "version_raw": None, "version": None, "version_ok": None,
                    "version_error": None},
            "show": {"ok": None, "raw": None, "error": None, "capabilities": []},
            "tags": {"ok": None, "error": None, "models": []},
            "model_found": None,
            "model_entry": None,
            "model_ps_initial": None,
        },
        "text": None,
        "images": [],
        "bbox_summary": None,
        "gpu": {
            "nvidia_smi": {"configured": None, "available": None, "error": None,
                           "gpu_name": None, "baseline": None, "peak": None,
                           "min_free": None, "final": None, "peak_delta_mb": None,
                           "sample_count": 0, "mem_samples": []},
            "compute_apps": {"ok": None, "error": None, "apps": [],
                             "ollama_process_found": None},
            "api_ps": {"ok": None, "error": None, "models": [], "model": None},
            "ollama_ps": {"ok": None, "error": None, "raw": None, "rows": [],
                          "processor": None, "size": None, "model_row": None},
            "ollama_list": {"ok": None, "error": None, "raw": None,
                            "model_listed": None},
            "status": "SKIP",
            "notes": [],
        },
        "errors": [],
        "warnings": [],
        "report_files": None,
    }


def new_image_entry(display, path):
    return {
        "name": display,
        "path": path,
        "file_size_bytes": None,
        "width": None,
        "height": None,
        "status": "FAIL",
        "error": None,
        "reasons": [],
        "json_valid": False,
        "schema_ok": False,
        "schema_errors": [],
        "objects": [],
        "coordinate_convention": None,
        "suspected_normalization": None,
        "out_of_range_count": None,
        "bbox_out_of_range": None,
        "bbox_in_range": None,
        "tolerance_px": None,
        "notes": [],
        "issues": [],
        "raw_content": None,
        "thinking": None,
        "metrics": {},
        "gpu_samples": None,
    }


# ---------------------------------------------------------------------------
# 图片校验状态判定
# ---------------------------------------------------------------------------

def judge_image_entry(entry, analysis, has_size):
    """根据 analyze_objects 结果判定图片识别状态，填充 entry，返回 (status, reasons)。"""
    reasons = []
    conv = analysis["coordinate_convention"]
    if not analysis["schema_ok"]:
        status = "FAIL"
        reasons.append("JSON 结构不符合约定: " + "；".join(analysis["schema_errors"]))
    elif not analysis["objects"]:
        status = "WARN"
        reasons.append("objects 为空（未识别到物体）")
    elif not has_size:
        status = "WARN"
        reasons.append("图片尺寸未知（仅支持 JPEG/PNG），无法校验 bbox 是否在像素范围内")
    elif analysis["out_of_range_count"] > 0:
        if conv in ("normalized_0_1", "normalized_0_1000"):
            status = "WARN"
            short_conv = "0–1" if conv == "normalized_0_1" else "0–1000"
            reasons.append(f"bbox 越界 {analysis['out_of_range_count']} 个，"
                           f"疑似 {short_conv} 归一化坐标（需换算）")
        elif conv == "mixed":
            status = "FAIL"
            reasons.append("bbox 越界且对象间坐标约定混合，无法自动换算")
        else:
            status = "FAIL"
            reasons.append(f"bbox 越界 {analysis['out_of_range_count']} 个且无法判断坐标约定")
    elif conv == "suspected_normalized_0_1":
        status = "WARN"
        reasons.append("bbox 未越界但所有坐标 ≤1，疑似 0–1 归一化坐标")
    else:
        status = "PASS"
    # 非致命的字段警告（顺序、confidence 范围、轻微越界）
    field_issues = []
    for o in analysis["objects"]:
        for msg in o.get("issues") or []:
            field_issues.append(f"objects[{o['index']}] {msg}")
    if status != "FAIL" and field_issues:
        if status == "PASS":
            status = "WARN"
        reasons.append("字段警告: " + "；".join(field_issues))
    return status, reasons


# ---------------------------------------------------------------------------
# 报告写出（JSON + Markdown）与 stdout 摘要
# ---------------------------------------------------------------------------

def write_reports(report, json_path, md_path):
    errs = []
    try:
        parent = os.path.dirname(json_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
            f.write("\n")
    except (OSError, TypeError, ValueError) as e:
        errs.append(f"写 JSON 报告失败（{json_path}）: {e}")
    try:
        md = render_markdown(report, json_path)
        parent = os.path.dirname(md_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(md)
    except Exception as e:  # Markdown 渲染失败不应丢掉 JSON 报告
        errs.append(f"写 Markdown 报告失败（{md_path}）: {e}")
    for e in errs:
        print(f"[错误] {e}", file=sys.stderr)
    return errs


def print_summary(report):
    cfg = report.get("config") or {}
    ov = report.get("overall") or {}
    print("")
    print("=" * 78)
    print(f"Ollama + Qwen3-VL-8B 验收摘要  |  {report.get('generated_at')}")
    print(f"服务: {cfg.get('host')}   模型: {cfg.get('model')}   num_ctx: {cfg.get('num_ctx')}")
    print("=" * 78)
    for c in report.get("checks") or []:
        print(f"[{c.get('status', '?'):<4}] {c.get('title')}")
        print(f"       {c.get('detail')}")
    print("-" * 78)
    print(f"总体: {ov.get('status')}  ({ov.get('summary')})   退出码: {ov.get('exit_code')}")
    files = report.get("report_files") or {}
    print(f"JSON 报告: {files.get('json')}")
    print(f"MD   报告: {files.get('md')}")
    print("")


def render_markdown(report, json_path=None):
    cfg = report.get("config") or {}
    ov = report.get("overall") or {}
    sysi = report.get("system") or {}
    svc = report.get("service") or {}
    gpu = report.get("gpu") or {}
    lines = []
    A = lines.append

    A("# Ollama + Qwen3-VL-8B 验收报告")
    A("")
    A(f"- 生成时间：{report.get('generated_at')}")
    A(f"- 项目目录：`{report.get('project_root')}`")
    A(f"- 服务地址：`{cfg.get('host')}`")
    A(f"- 模型：`{cfg.get('model')}`（num_ctx={cfg.get('num_ctx')}, "
      f"temperature={cfg.get('temperature')}, timeout={cfg.get('timeout')}s）")
    A(f"- 运行环境：{sysi.get('hostname')} / {sysi.get('platform')} / "
      f"Python {sysi.get('python')} / 用户 {sysi.get('user')}")
    if json_path:
        A(f"- JSON 报告：`{json_path}`")
    A("")
    A("## 总体结论")
    A("")
    A(f"**{ov.get('status')}** — {ov.get('summary')}（退出码 {ov.get('exit_code')}）")
    A("")
    A("> 判定：`FAIL` 表示验收项失败；`WARN` 表示可用但需关注（不阻塞通过，如 bbox "
      "疑似归一化已识别并标注、nvidia-smi 不可用等）；`SKIP` 表示按参数跳过。")
    A("")

    # 1. 检查项汇总
    A("## 1. 检查项汇总")
    A("")
    A("| 检查项 | 状态 | 说明 |")
    A("|---|---|---|")
    for c in report.get("checks") or []:
        A(f"| {md_cell(c.get('title'))} | {status_badge(c.get('status'))} | "
          f"{md_cell(c.get('detail'))} |")
    A("")

    # 2. 服务与模型
    A("## 2. 服务与模型")
    A("")
    A("| 项目 | 值 |")
    A("|---|---|")
    A(f"| /api/version | {md_cell(svc.get('api_version'))}（要求 ≥ "
      f"{md_cell(svc.get('min_required_version'))}） |")
    cli = svc.get("cli") or {}
    A(f"| ollama CLI | {md_cell(cli.get('path') or '未找到')}（来源: "
      f"{md_cell(cli.get('source'))}） |")
    A(f"| ollama --version | {md_cell(cli.get('version_raw') or cli.get('version_error') or '-')} |")
    show = svc.get("show") or {}
    if show.get("ok") is True:
        A(f"| ollama show 能力 | {md_cell(', '.join(show.get('capabilities') or []) or '未解析到')} |")
    elif show.get("ok") is False:
        A(f"| ollama show | 失败: {md_cell(short(str(show.get('error')), 200))} |")
    else:
        A("| ollama show | - |")
    tags = svc.get("tags") or {}
    if tags.get("ok"):
        A(f"| /api/tags | 成功（{len(tags.get('models') or [])} 个模型） |")
    elif tags.get("ok") is False:
        A(f"| /api/tags | 失败: {md_cell(short(str(tags.get('error')), 200))} |")
    else:
        A("| /api/tags | - |")
    me = svc.get("model_entry")
    if me:
        det = me.get("details") or {}
        A(f"| 模型条目 | `{md_cell(me.get('name'))}`，大小 {fmt_bytes(me.get('size'))}"
          f"（{me.get('size')} bytes），修改时间 {md_cell(me.get('modified_at'))} |")
        A(f"| 模型详情 | 架构 {md_cell(det.get('family'))} / 参数 "
          f"{md_cell(det.get('parameter_size'))} / 量化 "
          f"{md_cell(det.get('quantization_level'))} |")
        A(f"| digest | `{md_cell(me.get('digest'))}` |")
    else:
        A("| 模型条目 | 未在 /api/tags 中找到 |")
    mps0 = svc.get("model_ps_initial")
    if isinstance(mps0, dict):
        if mps0.get("ok"):
            names = [str(m.get("name") or m.get("model")) for m in (mps0.get("models") or [])]
            A(f"| 推理前 /api/ps | {md_cell(', '.join(names) if names else '无模型驻留')} |")
        else:
            A(f"| 推理前 /api/ps | 失败: {md_cell(short(str(mps0.get('error')), 160))} |")
    A("")
    if tags.get("models"):
        A("已安装模型（/api/tags）：")
        A("")
        A("| 名称 | 大小 | 参数量 | 量化 |")
        A("|---|---|---|---|")
        for m in tags["models"]:
            d = m.get("details") or {}
            A(f"| {md_cell(m.get('name'))} | {fmt_bytes(m.get('size'))} | "
              f"{md_cell(d.get('parameter_size'))} | {md_cell(d.get('quantization_level'))} |")
        A("")
    if show.get("raw"):
        A("<details><summary>ollama show 原始输出</summary>")
        A("")
        A("```")
        A(show["raw"])
        A("```")
        A("")
        A("</details>")
        A("")

    # 3. 文本对话
    A("## 3. 文本对话测试")
    A("")
    text = report.get("text")
    if text is None:
        A("（未执行）")
        A("")
    elif text.get("status") == "SKIP":
        A("已按 `--skip-text` 跳过。")
        A("")
    else:
        A(f"- 状态：**{status_badge(text.get('status'))}**")
        A(f"- 提示词：`{md_cell(text.get('prompt'))}`")
        if text.get("error"):
            A(f"- 错误：{md_cell(text.get('error'))}")
        if text.get("reply") is not None:
            A("- 回复：")
            A("")
            A("  > " + str(text.get("reply")).replace("\n", "\n  > "))
            A("")
        if text.get("thinking"):
            A(f"- 模型同时返回了 thinking 内容（{len(text['thinking'])} 字符；原文仅存于 JSON 报告）")
        mt = text.get("metrics") or {}
        A(f"- 耗时：客户端 {fmt_num(text.get('client_elapsed_s'))} s；服务端 total "
          f"{fmt_num(mt.get('server_total_s'))} s；加载模型 {fmt_num(mt.get('load_s'))} s")
        A(f"- 速度：生成 {mt.get('eval_tokens')} tokens，"
          f"{fmt_num(mt.get('tokens_per_sec'))} tok/s（服务端 eval_duration）；"
          f"输入 {mt.get('prompt_tokens')} tokens")
        A("")

    # 4. 图片识别
    A("## 4. 图片识别测试")
    A("")
    images = report.get("images") or []
    bs = report.get("bbox_summary") or {}
    if not images:
        A("未执行图片识别（未找到 `test_images/test*.jpg` 或 `--images` 为空）。")
        A("")
    else:
        A("### 4.1 汇总")
        A("")
        A("| 图片 | 尺寸(px) | 状态 | 物体数 | JSON 合法 | bbox 越界对象 | 坐标约定判定 | 总耗时(s) | 生成 tok/s |")
        A("|---|---|---|---|---|---|---|---|---|")
        for im in images:
            w, h = im.get("width"), im.get("height")
            size_txt = f"{w}×{h}" if w and h else "-"
            if not im.get("json_valid"):
                n_obj, out_txt = "-", "-"
            else:
                n_obj = len(im.get("objects") or [])
                outn = im.get("out_of_range_count") or 0
                out_txt = f"是（{outn} 个）" if outn else "否"
            mt = im.get("metrics") or {}
            A(f"| {md_cell(im.get('name'))} | {size_txt} | {status_badge(im.get('status'))} | "
              f"{n_obj} | {'是' if im.get('json_valid') else '否'} | {out_txt} | "
              f"{md_cell(conv_label(im.get('coordinate_convention')))} | "
              f"{fmt_num(mt.get('client_elapsed_s'))} | {fmt_num(mt.get('tokens_per_sec'))} |")
        A("")
        if bs:
            A("bbox 校验汇总：")
            A("")
            A(f"- 图片 {bs.get('images_total')} 张；JSON 合法 {bs.get('json_valid')} 张；"
              f"结构合法 {bs.get('schema_ok')} 张")
            A(f"- 像素坐标且在范围内 {bs.get('pixel_in_range_images')} 张；bbox 越界 "
              f"{bs.get('bbox_out_of_range_images')} 张；objects 为空 {bs.get('no_objects_images')} 张")
            A(f"- 越界中疑似 0–1 归一化 {bs.get('normalized_0_1_images')} 张；疑似 0–1000 归一化 "
              f"{bs.get('normalized_0_1000_images')} 张；未越界但疑似 0–1 "
              f"{bs.get('suspected_normalized_0_1_images')} 张；混合 "
              f"{bs.get('mixed_images')} 张；越界且无法判断 "
              f"{bs.get('out_of_range_unknown_images')} 张")
            A(f"- 对象总数 {bs.get('objects_total')} 个，其中越界 {bs.get('objects_out_of_range')} 个")
            A("")
        A("### 4.2 明细")
        A("")
        for im in images:
            render_image_detail(A, im)

    # 5. GPU
    A("## 5. GPU / 显存 / 性能")
    A("")
    nv = gpu.get("nvidia_smi") or {}
    A("### 5.1 nvidia-smi")
    A("")
    if nv.get("configured") is None:
        A("- 未执行（验收在预检阶段终止）。")
    elif not nv.get("configured"):
        A(f"- 未启用：{md_cell(nv.get('error') or '--nvidia-smi none')}")
    elif not nv.get("available"):
        A(f"- 不可用：{md_cell(short(str(nv.get('error')), 300))}")
    else:
        A(f"- GPU：{md_cell(nv.get('gpu_name') or '-')}")
        base = nv.get("baseline") or {}
        peak = nv.get("peak") or {}
        minf = nv.get("min_free") or {}
        A(f"- 推理前基线显存：used {fmt_num(base.get('used_mb'), 0)} MiB / total "
          f"{fmt_num(base.get('total_mb'), 0)} MiB / free {fmt_num(base.get('free_mb'), 0)} MiB")
        A(f"- 推理期间峰值显存：used {fmt_num(peak.get('used_mb'), 0)} MiB（free 最低 "
          f"{fmt_num(minf.get('free_mb'), 0)} MiB）；采样 {nv.get('sample_count')} 次")
        if nv.get("peak_delta_mb") is not None:
            A(f"- 峰值相对基线增加：{fmt_num(nv.get('peak_delta_mb'), 0)} MiB")
        if nv.get("final"):
            A(f"- 收尾时显存：used {fmt_num(nv['final'].get('used_mb'), 0)} MiB / free "
              f"{fmt_num(nv['final'].get('free_mb'), 0)} MiB")
        samples = nv.get("mem_samples") or []
        if samples:
            A("")
            A("| 时间(s) | used(MiB) | total(MiB) | free(MiB) |")
            A("|---|---|---|---|")
            for s in samples:
                A(f"| {fmt_num(s.get('elapsed_s'), 2)} | {fmt_num(s.get('used_mb'), 0)} | "
                  f"{fmt_num(s.get('total_mb'), 0)} | {fmt_num(s.get('free_mb'), 0)} |")
    A("")
    A("### 5.2 nvidia-smi --query-compute-apps")
    A("")
    ca = gpu.get("compute_apps") or {}
    if ca.get("apps"):
        A("| PID | 进程 | 显存(MiB) |")
        A("|---|---|---|")
        for a in ca["apps"]:
            A(f"| {a.get('pid')} | {md_cell(a.get('process_name'))} | "
              f"{fmt_num(a.get('used_memory_mb'), 0)} |")
    elif ca.get("ok") is None:
        A("未执行（验收在预检阶段终止）。")
    elif ca.get("ok"):
        A("采样期间未看到计算进程（可能模型尚未加载完成、已卸载，或采样错过）。")
    else:
        A(f"未取到：{md_cell(short(str(ca.get('error')), 200))}")
    A("")
    A("### 5.3 /api/ps（推理后模型驻留）")
    A("")
    api_ps = gpu.get("api_ps") or {}
    if api_ps.get("ok") is None:
        A("未执行（验收在预检阶段终止）。")
    elif api_ps.get("ok"):
        m = api_ps.get("model")
        if m:
            ratio = m.get("vram_ratio")
            ratio_txt = f"{ratio * 100:.1f}%" if isinstance(ratio, (int, float)) else "-"
            A("| 模型 | size | size_vram | vram 占比 | context_length | expires_at |")
            A("|---|---|---|---|---|---|")
            A(f"| {md_cell(m.get('name'))} | {fmt_bytes(m.get('size'))} | "
              f"{fmt_bytes(m.get('size_vram'))} | {ratio_txt} | "
              f"{md_cell(m.get('context_length'))} | {md_cell(m.get('expires_at'))} |")
        else:
            A("推理后 /api/ps 中未找到该模型（可能已卸载 / keep_alive 到期）。")
            if api_ps.get("models"):
                A("")
                names = [str(x.get('name') or x.get('model')) for x in api_ps["models"]]
                A("当前驻留模型：" + ", ".join(names))
    else:
        A(f"请求失败：{md_cell(short(str(api_ps.get('error')), 200))}")
    A("")
    A("### 5.4 ollama ps / ollama list")
    A("")
    o_ps = gpu.get("ollama_ps") or {}
    o_list = gpu.get("ollama_list") or {}
    if o_ps.get("ok") is None and o_list.get("ok") is None:
        A("未执行（验收在预检阶段终止）。")
    elif o_ps.get("ok"):
        txt = f"- `ollama ps` PROCESSOR：**{md_cell(o_ps.get('processor') or '未解析到')}**"
        if o_ps.get("size"):
            txt += f"（SIZE {md_cell(o_ps.get('size'))}）"
        A(txt)
        A("")
        A("```")
        A(o_ps.get("raw") or "")
        A("```")
    else:
        A(f"- `ollama ps` 不可用/失败：{md_cell(short(str(o_ps.get('error')), 200))}")
    A("")
    if o_list.get("ok") is None and o_ps.get("ok") is not None:
        A("- `ollama list`：未执行。")
    elif o_list.get("ok"):
        if o_list.get("model_listed"):
            A(f"- `ollama list`：包含模型 `{md_cell(cfg.get('model'))}`")
        else:
            A(f"- `ollama list`：未包含模型 `{md_cell(cfg.get('model'))}`")
        A("")
        A("```")
        A(o_list.get("raw") or "")
        A("```")
    else:
        A(f"- `ollama list` 不可用/失败：{md_cell(short(str(o_list.get('error')), 200))}")
    A("")
    notes = gpu.get("notes") or []
    if notes:
        A("GPU 判定说明：")
        A("")
        for note in notes:
            A(f"- {note}")
        A("")

    # 6. 结论与建议
    A("## 6. 结论与后续建议")
    A("")
    if images and bs:
        pixel_n = bs.get("pixel_in_range_images", 0)
        n01 = bs.get("normalized_0_1_images", 0)
        n1000 = bs.get("normalized_0_1000_images", 0)
        sus01 = bs.get("suspected_normalized_0_1_images", 0)
        if n01 or n1000 or sus01:
            A(f"- **bbox 坐标约定**：{len(images)} 张图中 {pixel_n} 张为像素坐标；检测到疑似归一化："
              f"0–1 越界 {n01} 张 / 未越界但坐标 ≤1 {sus01} 张，0–1000 越界 {n1000} 张。"
              "后续抓取流程需按报告换算（见 4.2 明细的“换算后像素 bbox”列），"
              "或在提示词中明确要求像素坐标后复测。")
        elif bs.get("mixed_images") or bs.get("out_of_range_unknown_images") or bs.get("invalid_images"):
            A("- **bbox 坐标约定**：存在无法自动判断 / 非法的输出，见 4.2 明细；"
              "建议先用 `scripts/qwen3vl_detect.py --raw` 查看模型原文或调整提示词后复测。")
        elif bs.get("json_valid"):
            A(f"- **bbox 坐标约定**：{pixel_n} 张图片的 bbox 均落在图像像素范围内，可直接按像素坐标使用。")
        else:
            A("- **bbox 坐标约定**：没有图片得到合法 JSON 输出，无法判断，请检查模型与服务。")
    gpu_ok = gpu.get("status")
    A(f"- **GPU / 性能**：GPU 检查结论为 {gpu_ok}；"
      f"文本生成 {fmt_num(((report.get('text') or {}).get('metrics') or {}).get('tokens_per_sec'))} tok/s；"
      f"图片识别耗时见 4.1 表。")
    A("")
    if report.get("errors"):
        A("### 失败 / 错误")
        A("")
        for e in report["errors"]:
            A(f"- {e}")
        A("")
    if report.get("warnings"):
        A("### 警告（WARN）")
        A("")
        for w in report["warnings"]:
            A(f"- {w}")
        A("")
    A("---")
    A("")
    A("_本报告由 `scripts/run_acceptance.py` 自动生成；JSON 版本包含完整原始输出与采样数据。_")
    A("")
    return "\n".join(lines)


def render_image_detail(A, im):
    A(f"#### {im.get('name')}")
    A("")
    A(f"- 路径：`{im.get('path')}`" if im.get("path") else "- 路径：-")
    w, h = im.get("width"), im.get("height")
    if w and h:
        A(f"- 尺寸：{w}×{h} px；文件 {fmt_bytes(im.get('file_size_bytes'))}")
    elif im.get("file_size_bytes") is not None:
        A(f"- 尺寸：未知（非 JPEG/PNG 或读取失败）；文件 {fmt_bytes(im.get('file_size_bytes'))}")
    A(f"- 状态：**{status_badge(im.get('status'))}**")
    if im.get("error"):
        A(f"- 错误：{md_cell(im.get('error'))}")
    if im.get("json_valid"):
        A(f"- JSON 合法：是；结构合法：{'是' if im.get('schema_ok') else '否'}；"
          f"坐标约定判定：**{conv_label(im.get('coordinate_convention'))}**")
        outn = im.get("out_of_range_count") or 0
        if w and h and im.get("tolerance_px") is not None:
            A(f"- bbox 越界对象：{outn} 个（越界容差 ±{im.get('tolerance_px')} px）")
        if im.get("suspected_normalization"):
            A(f"- 疑似归一化：**{im.get('suspected_normalization')}**")
        mt = im.get("metrics") or {}
        A(f"- 耗时：客户端 {fmt_num(mt.get('client_elapsed_s'))} s；服务端 total "
          f"{fmt_num(mt.get('server_total_s'))} s；加载模型 {fmt_num(mt.get('load_s'))} s")
        A(f"- 速度：生成 {mt.get('eval_tokens')} tokens，"
          f"{fmt_num(mt.get('tokens_per_sec'))} tok/s；输入 {mt.get('prompt_tokens')} tokens")
    if im.get("thinking"):
        A(f"- 模型同时返回了 thinking 内容（{len(im['thinking'])} 字符；原文仅存于 JSON 报告）")
    if im.get("schema_errors"):
        A("- 结构错误：")
        for msg in im["schema_errors"]:
            A(f"  - {md_cell(msg)}")
    objects = im.get("objects") or []
    if objects:
        A("")
        A("| # | 名称 | bbox | confidence | 在图像范围内 | 疑似归一化 | 换算后像素 bbox | 问题 |")
        A("|---|---|---|---|---|---|---|---|")
        for o in objects:
            within = o.get("within_image")
            within_txt = "-" if within is None else ("是" if within else "否")
            sug = o.get("suggested_pixel_bbox")
            issues = list(o.get("errors") or []) + list(o.get("issues") or [])
            conf = o.get("confidence")
            A(f"| {o.get('index')} | {md_cell(o.get('name'))} | {md_cell(o.get('bbox'))} | "
              f"{md_cell(conf if conf is not None else '-')} | {within_txt} | "
              f"{md_cell(o.get('suspected_normalized') or '-')} | "
              f"{md_cell(str(sug) if sug else '-')} | "
              f"{md_cell('；'.join(issues) if issues else '-')} |")
        A("")
    conv = im.get("coordinate_convention")
    if im.get("json_valid") and (im.get("out_of_range_count") or im.get("suspected_normalization")):
        tag = "bbox 越界/归一化标注" if im.get("out_of_range_count") else "bbox 归一化标注"
        A(f"> ⚠️ **{tag}**：{conv_label(conv)}。")
        if im.get("suspected_normalization") == "0-1":
            A("> 换算建议：`x_px = x*宽`、`y_px = y*高`（见上表“换算后像素 bbox”列）。")
        elif im.get("suspected_normalization") == "0-1000":
            A("> 换算建议：`x_px = x/1000*宽`、`y_px = y/1000*高`（见上表“换算后像素 bbox”列）。")
        A("")
    if im.get("notes"):
        A("- 说明：")
        for note in im["notes"]:
            A(f"  - {note}")
        A("")
    if im.get("raw_content") is not None and (not im.get("json_valid") or not im.get("schema_ok")):
        A("模型原始输出：")
        A("")
        A("```")
        A(short(im["raw_content"], 3000))
        A("```")
        A("")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def build_arg_parser():
    ap = argparse.ArgumentParser(
        description="Ollama + Qwen3-VL-8B 验收脚本（纯 Python 标准库）：服务/模型、文本对话、"
                    "图片物体识别与 bbox 越界/归一化检测、GPU/显存/PROCESSOR，输出 JSON+Markdown 报告。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例:\n"
               "  python3 scripts/run_acceptance.py\n"
               "  python3 scripts/run_acceptance.py --skip-text\n"
               "  python3 scripts/run_acceptance.py --images test1.jpg test2.jpg\n"
               "  python3 scripts/run_acceptance.py --images test1.jpg,test2.jpg\n"
               "  python3 scripts/run_acceptance.py --ollama-bin ollama/bin/ollama --nvidia-smi nvidia-smi\n"
               "  python3 scripts/run_acceptance.py --host http://127.0.0.1:11434 --model qwen3-vl:8b --num-ctx 8192\n"
               "\n"
               "输出: results/acceptance_<YYYYmmdd-HHMMSS>.json 与同名 .md（自动创建 results/）。\n"
               "退出码: 0 通过（允许 WARN）；1 有 FAIL；2 无法执行（服务不可达/模型未拉取/报告写入失败）。\n")
    ap.add_argument("--host", default=DEFAULT_HOST,
                    help=f"Ollama 服务地址（默认 {DEFAULT_HOST}）")
    ap.add_argument("--model", default=DEFAULT_MODEL,
                    help=f"模型名（默认 {DEFAULT_MODEL}）")
    ap.add_argument("--num-ctx", type=int, default=DEFAULT_NUM_CTX,
                    help=f"上下文长度（默认 {DEFAULT_NUM_CTX}）")
    ap.add_argument("--temperature", type=float, default=DEFAULT_TEMPERATURE,
                    help=f"采样温度（默认 {DEFAULT_TEMPERATURE}，识别任务建议低温度）")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                    help=f"单次模型请求超时秒数（默认 {DEFAULT_TIMEOUT}，首次加载模型较慢）")
    ap.add_argument("--skip-text", action="store_true",
                    help="跳过文本对话测试，只做图片识别与 GPU 检查")
    ap.add_argument("--images", action="extend", nargs="+", default=None, metavar="IMAGE",
                    help="只测试指定图片（支持文件名/相对路径/绝对路径/逗号分隔，可多个）；"
                         "默认自动发现 test_images/test*.jpg（含 .jpeg/.png）")
    ap.add_argument("--nvidia-smi", default="nvidia-smi", metavar="CMD",
                    help="nvidia-smi 命令或路径（默认 nvidia-smi；传 none 可关闭 GPU 采样）")
    ap.add_argument("--ollama-bin", default=None, metavar="PATH",
                    help="ollama CLI 路径（默认优先 <项目>/ollama/bin/ollama，其次 PATH；"
                         "传 none 可跳过 CLI 检查）")
    ap.add_argument("--results-dir", default=os.path.join(BASE, "results"),
                    help="报告输出目录（默认 <项目>/results，不存在时自动创建）")
    ap.add_argument("--no-think", action="store_true",
                    help="请求中设置 think=false（模型支持 thinking 时可减少思考耗时）")
    return ap


def ollama_hint_path(ollama_info):
    return (ollama_info or {}).get("path") or os.path.join(BASE, "ollama", "bin", "ollama")


def finish(report, json_path, md_path, forced_exit=None):
    """汇总状态、写报告、打印摘要，返回退出码。"""
    checks = report.get("checks") or []
    counts = {k: sum(1 for c in checks if c.get("status") == k)
              for k in ("PASS", "WARN", "FAIL", "SKIP")}
    if forced_exit is not None:
        exit_code = forced_exit
    else:
        exit_code = 1 if counts["FAIL"] else 0
    overall_status = "PASS" if exit_code == 0 else "FAIL"
    report["overall"] = {
        "status": overall_status,
        "exit_code": exit_code,
        "pass_count": counts["PASS"],
        "warn_count": counts["WARN"],
        "fail_count": counts["FAIL"],
        "skip_count": counts["SKIP"],
        "summary": (f"PASS {counts['PASS']} 项 / WARN {counts['WARN']} 项 / "
                    f"FAIL {counts['FAIL']} 项 / SKIP {counts['SKIP']} 项"),
    }
    errs = write_reports(report, json_path, md_path)
    if errs and exit_code == 0:
        exit_code = 2
        report["overall"]["status"] = "FAIL"
        report["overall"]["exit_code"] = 2
    print_summary(report)
    return exit_code


def run(args, report, host, ollama_info, nvidia_info, json_path, md_path):
    model = args.model
    models_dir = os.path.join(BASE, "models")
    cli_path = ollama_hint_path(ollama_info)
    svc = report["service"]
    gpu = report["gpu"]

    # ---------------- 1. 服务 / API 版本 ----------------
    ver_res = http_request(host, "/api/version", timeout=10)
    if not ver_res["ok"]:
        msg = (f"无法连接 Ollama 服务（{host}）: {ver_res['error']}")
        report["errors"].append(msg)
        add_check(report, "service.version", "Ollama 服务 /api/version", "FAIL",
                  f"无法连接 {host}: {short(str(ver_res['error']), 140)}")
        print(f"[错误] {msg}", file=sys.stderr)
        print("[提示] 请确认用户级 Ollama 服务已启动：", file=sys.stderr)
        print("        systemctl --user enable --now ollama", file=sys.stderr)
        print("        systemctl --user status ollama", file=sys.stderr)
        print("        journalctl --user -u ollama -n 50 --no-pager", file=sys.stderr)
        print(f"[提示] 或临时前台启动：OLLAMA_MODELS={models_dir} {cli_path} serve",
              file=sys.stderr)
        print("[提示] 在受限沙箱/非登录 shell 中 systemctl --user 可能无法连接用户总线，"
              "请在普通终端执行；详见 README.md。", file=sys.stderr)
        return finish(report, json_path, md_path, 2)

    api_version = (ver_res.get("data") or {}).get("version")
    svc["api_version"] = api_version
    pv = parse_version(api_version)
    if pv is None:
        svc["api_version_ok"] = None
        add_check(report, "service.version", "Ollama 服务 /api/version", "WARN",
                  f"版本无法解析: {api_version!r}")
    elif pv < min_version_tuple():
        svc["api_version_ok"] = False
        add_check(report, "service.version", "Ollama 服务 /api/version", "FAIL",
                  f"version={api_version}（低于 qwen3-vl 要求的 {MIN_OLLAMA_VERSION}）")
    else:
        svc["api_version_ok"] = True
        add_check(report, "service.version", "Ollama 服务 /api/version", "PASS",
                  f"version={api_version}（要求 ≥ {MIN_OLLAMA_VERSION}）")

    # ---------------- 2. /api/tags 与模型 ----------------
    tags_res = http_request(host, "/api/tags", timeout=15)
    tags = svc["tags"]
    tags["ok"] = tags_res["ok"]
    tags["error"] = tags_res["error"]
    model_entry = None
    if tags_res["ok"]:
        models = (tags_res.get("data") or {}).get("models") or []
        tags["models"] = models
        model_entry = next(
            (m for m in models if model_matches(m.get("name"), model)
             or model_matches(m.get("model"), model)), None)
        svc["model_found"] = model_entry is not None
        svc["model_entry"] = model_entry
        if model_entry:
            det = model_entry.get("details") or {}
            add_check(report, "model.present", f"模型 {model} 已拉取（/api/tags）", "PASS",
                      f"size={fmt_bytes(model_entry.get('size'))}（{model_entry.get('size')} bytes），"
                      f"架构 {det.get('family')} / {det.get('parameter_size')} / "
                      f"{det.get('quantization_level')}")
        else:
            names = [str(m.get("name")) for m in models]
            add_check(report, "model.present", f"模型 {model} 已拉取（/api/tags）", "FAIL",
                      f"未找到；已安装: {', '.join(names) if names else '无'}")
            msg = f"模型 {model} 未拉取：/api/tags 中只有 {names or '空'}"
            report["errors"].append(msg)
            print(f"[错误] {msg}", file=sys.stderr)
            print(f"[提示] 请先拉取模型：OLLAMA_MODELS={models_dir} {cli_path} pull {model}",
                  file=sys.stderr)
            print("[提示] 若已用 scripts/download_model_blobs.py 预取 blobs，pull 会复用已校验的 "
                  "blob；查看已有模型："
                  f"{cli_path} list", file=sys.stderr)
            return finish(report, json_path, md_path, 2)
    else:
        svc["model_found"] = None
        add_check(report, "model.present", f"模型 {model} 已拉取（/api/tags）", "FAIL",
                  f"/api/tags 请求失败: {short(str(tags_res['error']), 140)}")
        report["errors"].append(f"/api/tags 请求失败: {tags_res['error']}")

    # ---------------- 3. CLI: --version / show ----------------
    cli = svc["cli"]
    cli_cmd = ollama_info.get("cmd")
    if cli_cmd:
        vr = run_cmd(cli_cmd + ["--version"], timeout=15)
        if vr["ok"]:
            raw = vr["stdout"] or vr["stderr"]
            cli["version_raw"] = raw
            v = parse_version(raw)
            cli["version"] = "%d.%d.%d" % v if v else None
            if v is None:
                cli["version_ok"] = None
                add_check(report, "cli.version", "ollama --version（CLI）", "WARN",
                          f"版本无法解析: {short(raw, 120)}")
            elif v < min_version_tuple():
                cli["version_ok"] = False
                add_check(report, "cli.version", "ollama --version（CLI）", "FAIL",
                          f"{short(raw, 100)}（低于 {MIN_OLLAMA_VERSION}）")
            else:
                cli["version_ok"] = True
                add_check(report, "cli.version", "ollama --version（CLI）", "PASS",
                          f"{short(raw, 100)}（来源: {ollama_info.get('source')}）")
        else:
            cli["version_error"] = vr["error"] or vr["stderr"] or f"退出码 {vr['returncode']}"
            add_check(report, "cli.version", "ollama --version（CLI）", "WARN",
                      f"执行失败: {short(str(cli['version_error']), 140)}")
            report["warnings"].append(f"ollama --version 执行失败: {cli['version_error']}")
        show = svc["show"]
        sr = run_cmd(cli_cmd + ["show", model], timeout=20)
        if sr["ok"]:
            raw = sr["stdout"]
            caps = []
            for ln in raw.splitlines():
                s = ln.strip()
                if s in ("vision", "tools", "thinking", "completion", "embedding"):
                    caps.append(s)
            if not caps and "vision" in raw.lower():
                caps = ["vision"]
            show.update({"ok": True, "raw": raw, "error": None, "capabilities": caps})
            if "vision" in caps or "vision" in raw.lower():
                add_check(report, "cli.show", "模型能力（ollama show）", "PASS",
                          "capabilities: " + (", ".join(caps) if caps else "vision"))
            else:
                add_check(report, "cli.show", "模型能力（ollama show）", "WARN",
                          "未在 ollama show 输出中看到 vision 能力")
                report["warnings"].append("ollama show 未显示 vision 能力")
        else:
            show.update({"ok": False, "raw": None,
                         "error": sr["error"] or sr["stderr"] or f"退出码 {sr['returncode']}"})
            add_check(report, "cli.show", "模型能力（ollama show）", "WARN",
                      f"执行失败: {short(str(show['error']), 140)}")
            report["warnings"].append(f"ollama show 失败: {show['error']}")
    else:
        note = ollama_info.get("note") or "未找到 ollama CLI"
        if ollama_info.get("source") == "disabled":
            add_check(report, "cli.version", "ollama --version（CLI）", "SKIP", note)
            add_check(report, "cli.show", "模型能力（ollama show）", "SKIP", note)
        else:
            add_check(report, "cli.version", "ollama --version（CLI）", "WARN", note)
            add_check(report, "cli.show", "模型能力（ollama show）", "WARN", note)
            report["warnings"].append(note)
        cli["version_error"] = note

    # 推理前 /api/ps（记录是否已有模型驻留）
    ps0 = http_request(host, "/api/ps", timeout=10)
    if ps0["ok"]:
        ms = (ps0.get("data") or {}).get("models") or []
        svc["model_ps_initial"] = {"ok": True, "error": None, "models": ms}
    else:
        svc["model_ps_initial"] = {"ok": False, "error": ps0.get("error"), "models": []}

    # ---------------- 4. GPU 基线 ----------------
    nv = gpu["nvidia_smi"]
    nv["configured"] = nvidia_info.get("source") != "disabled"
    if nvidia_info.get("cmd"):
        mem0 = query_gpu_memory(nvidia_info["cmd"])
        if mem0.get("ok"):
            nv["available"] = True
            nv["gpu_name"] = query_gpu_name(nvidia_info["cmd"])
            nv["baseline"] = {"used_mb": mem0["used_mb"],
                              "total_mb": mem0["total_mb"],
                              "free_mb": mem0["free_mb"]}
        else:
            nv["available"] = False
            nv["error"] = mem0.get("error")
    else:
        nv["available"] = False
        nv["error"] = nvidia_info.get("note") or "nvidia-smi 未启用"

    sampler = GpuSampler(nvidia_info["cmd"] if nv["available"] else None,
                         ollama_info.get("cmd"), host)

    # ---------------- 5. 文本对话测试 ----------------
    text_attempted = False
    text_ok = False
    if args.skip_text:
        report["text"] = {"status": "SKIP", "prompt": TEXT_PROMPT,
                          "reason": "--skip-text"}
        add_check(report, "text", "文本对话（/api/chat）", "SKIP", "已按 --skip-text 跳过")
    else:
        text_attempted = True
        payload = detector.build_payload(
            [{"role": "user", "content": TEXT_PROMPT}], model=model,
            num_ctx=args.num_ctx, temperature=args.temperature, structured=False,
            think=False if args.no_think else None)
        t0 = time.time()
        res, samples = sample_inference(
            lambda: http_request(host, "/api/chat", payload, timeout=args.timeout), sampler)
        elapsed = round(time.time() - t0, 3)
        entry = {"status": "FAIL", "prompt": TEXT_PROMPT, "reply": None,
                 "thinking": None, "error": None, "metrics": {},
                 "client_elapsed_s": elapsed, "gpu_samples": samples}
        if not res["ok"]:
            entry["error"] = res["error"]
            report["errors"].append(f"文本对话请求失败: {res['error']}")
            add_check(report, "text", "文本对话（/api/chat）", "FAIL",
                      f"请求失败: {short(str(res['error']), 160)}")
            print(f"[错误] 文本对话请求失败: {res['error']}", file=sys.stderr)
        else:
            data = res["data"] or {}
            msg = data.get("message") or {}
            content = msg.get("content") or ""
            thinking = msg.get("thinking") or ""
            if not isinstance(content, str):
                content = str(content)
            metrics = extract_metrics(data, elapsed)
            entry.update({"reply": content, "thinking": thinking or None,
                          "metrics": metrics})
            if content.strip():
                entry["status"] = "PASS"
                text_ok = True
                add_check(report, "text", "文本对话（/api/chat）", "PASS",
                          f"回复 {len(content)} 字符；总耗时 {elapsed:.2f}s；"
                          f"生成 {metrics.get('eval_tokens')} tokens，"
                          f"{fmt_num(metrics.get('tokens_per_sec'))} tok/s")
            else:
                entry["status"] = "FAIL"
                report["errors"].append("文本对话返回空内容")
                add_check(report, "text", "文本对话（/api/chat）", "FAIL",
                          "模型返回空内容" + (f"（thinking {len(thinking)} 字符）" if thinking else ""))
        report["text"] = entry

    # ---------------- 6. 图片识别测试 ----------------
    image_specs = resolve_images(BASE, args.images)
    image_attempted = False
    image_ok = False
    if not image_specs:
        if args.images:
            detail = "指定的 --images 均不存在: " + ", ".join(str(x) for x in args.images)
        else:
            detail = "未找到 test_images/test*.jpg（或 .jpeg/.png）；请放入测试图"
        add_check(report, "images.discovery", "测试图片发现", "FAIL", detail)
        report["errors"].append(detail)
        print(f"[错误] {detail}", file=sys.stderr)
    else:
        missing = [s["display"] for s in image_specs if s["path"] is None]
        if missing:
            detail = "以下图片不存在: " + ", ".join(missing)
            add_check(report, "images.discovery", "测试图片发现", "FAIL", detail)
            report["errors"].append(detail)
            print(f"[错误] {detail}", file=sys.stderr)
        else:
            add_check(report, "images.discovery", "测试图片发现", "PASS",
                      f"共 {len(image_specs)} 张: "
                      + ", ".join(s["display"] for s in image_specs))

    for spec in image_specs:
        display = spec["display"]
        entry = new_image_entry(display, spec["path"])
        if spec["path"] is None:
            entry["error"] = "图片不存在"
            entry["reasons"] = [f"图片不存在: {spec['given']}"]
            report["errors"].append(f"{display}: 图片不存在（{spec['given']}）")
            add_check(report, f"image:{display}", f"图片识别: {display}", "FAIL",
                      f"图片不存在: {spec['given']}")
            report["images"].append(entry)
            continue
        try:
            with open(spec["path"], "rb") as f:
                image_bytes = f.read()
        except OSError as e:
            entry["error"] = f"读取图片失败: {e}"
            entry["reasons"] = [entry["error"]]
            report["errors"].append(f"{display}: {entry['error']}")
            add_check(report, f"image:{display}", f"图片识别: {display}", "FAIL",
                      short(entry["error"], 160))
            report["images"].append(entry)
            continue

        entry["file_size_bytes"] = len(image_bytes)
        size = detector.image_size(image_bytes)
        w, h = size if size else (None, None)
        entry["width"], entry["height"] = w, h
        messages = detector.build_messages(image_bytes, spec["path"], None,
                                           args.num_ctx, args.temperature)
        payload = detector.build_payload(
            messages, model=model, num_ctx=args.num_ctx,
            temperature=args.temperature, structured=True,
            think=False if args.no_think else None)

        image_attempted = True
        t0 = time.time()
        res, samples = sample_inference(
            lambda: http_request(host, "/api/chat", payload, timeout=args.timeout), sampler)
        elapsed = round(time.time() - t0, 3)
        entry["gpu_samples"] = samples
        if not res["ok"]:
            entry["status"] = "FAIL"
            entry["error"] = res["error"]
            entry["reasons"] = [f"请求失败: {res['error']}"]
            report["errors"].append(f"{display}: 请求失败: {res['error']}")
            add_check(report, f"image:{display}", f"图片识别: {display}", "FAIL",
                      f"请求失败: {short(str(res['error']), 140)}")
            print(f"[错误] {display}: 请求失败: {res['error']}", file=sys.stderr)
            report["images"].append(entry)
            continue

        data = res["data"] or {}
        msg = data.get("message") or {}
        content = msg.get("content") or ""
        thinking = msg.get("thinking") or ""
        if not isinstance(content, str):
            content = str(content)
        entry["raw_content"] = content
        entry["thinking"] = thinking or None
        entry["metrics"] = extract_metrics(data, elapsed)

        try:
            parsed = json.loads(content)
            parse_err = None
        except (json.JSONDecodeError, TypeError) as e:
            parsed = None
            parse_err = str(e)
        if parse_err is not None:
            entry["json_valid"] = False
            entry["status"] = "FAIL"
            entry["error"] = f"输出不是合法 JSON: {parse_err}"
            entry["reasons"] = [entry["error"]]
            report["errors"].append(f"{display}: {entry['error']}")
            add_check(report, f"image:{display}", f"图片识别: {display}", "FAIL",
                      f"输出不是合法 JSON: {short(parse_err, 120)}")
            print(f"[错误] {display}: 输出不是合法 JSON: {parse_err}", file=sys.stderr)
            report["images"].append(entry)
            continue

        entry["json_valid"] = True
        analysis = detector.analyze_objects(parsed, w, h)
        entry["objects"] = analysis["objects"]
        entry["schema_ok"] = analysis["schema_ok"]
        entry["schema_errors"] = analysis["schema_errors"]
        entry["coordinate_convention"] = analysis["coordinate_convention"]
        entry["suspected_normalization"] = analysis["suspected_normalization"]
        entry["out_of_range_count"] = analysis["out_of_range_count"]
        entry["tolerance_px"] = analysis["tolerance_px"]
        entry["notes"] = analysis["notes"]
        has_size = bool(w and h)
        entry["bbox_out_of_range"] = (analysis["out_of_range_count"] > 0) if has_size else None
        entry["bbox_in_range"] = (analysis["out_of_range_count"] == 0) if has_size else None
        field_issues = []
        for o in analysis["objects"]:
            for m in o.get("errors") or []:
                field_issues.append(f"objects[{o['index']}] {m}")
            for m in o.get("issues") or []:
                field_issues.append(f"objects[{o['index']}] {m}")
        entry["issues"] = field_issues

        status, reasons = judge_image_entry(entry, analysis, has_size)
        entry["status"] = status
        entry["reasons"] = reasons
        if status == "FAIL":
            report["errors"].append(f"{display}: " + "；".join(reasons))
            add_check(report, f"image:{display}", f"图片识别: {display}", "FAIL",
                      "；".join(reasons))
            print(f"[错误] {display}: " + "；".join(reasons), file=sys.stderr)
        elif status == "WARN":
            image_ok = True
            report["warnings"].append(f"{display}: " + "；".join(reasons))
            add_check(report, f"image:{display}", f"图片识别: {display}", "WARN",
                      "；".join(reasons))
            print(f"[警告] {display}: " + "；".join(reasons), file=sys.stderr)
        else:
            image_ok = True
            n_obj = len(analysis["objects"])
            mt = entry["metrics"]
            add_check(report, f"image:{display}", f"图片识别: {display}", "PASS",
                      f"{n_obj} 个物体，bbox 均在 {w}×{h} 像素范围内；"
                      f"耗时 {elapsed:.2f}s，{fmt_num(mt.get('tokens_per_sec'))} tok/s")
        report["images"].append(entry)

    # ---------------- 7. GPU / 显存 / PROCESSOR 汇总 ----------------
    ps_res = http_request(host, "/api/ps", timeout=15)
    api_ps = gpu["api_ps"]
    api_ps["ok"] = ps_res["ok"]
    api_ps["error"] = ps_res["error"]
    if ps_res["ok"]:
        models_ps = (ps_res.get("data") or {}).get("models") or []
        api_ps["models"] = models_ps
        mps = next((m for m in models_ps
                    if model_matches(m.get("name"), model)
                    or model_matches(m.get("model"), model)), None)
        if mps:
            size = mps.get("size")
            vram = mps.get("size_vram")
            ratio = None
            if (isinstance(size, (int, float)) and isinstance(vram, (int, float))
                    and size > 0):
                ratio = round(vram / size, 4)
            api_ps["model"] = {
                "name": mps.get("name") or mps.get("model"),
                "size": size,
                "size_vram": vram,
                "vram_ratio": ratio,
                "context_length": mps.get("context_length"),
                "expires_at": mps.get("expires_at"),
            }

    sample_sets = []
    if isinstance(report.get("text"), dict):
        sample_sets.append(report["text"].get("gpu_samples"))
    for im in report["images"]:
        sample_sets.append(im.get("gpu_samples"))
    agg = summarize_samples(sample_sets)
    nv["sample_count"] = len(agg["mem_samples"])
    nv["mem_samples"] = agg["mem_samples"]
    nv["peak"] = agg["peak"]
    nv["min_free"] = agg["min_free"]

    # 收尾时再取一次 nvidia-smi / 计算进程 / ollama ps、list
    if nv.get("available"):
        fm = query_gpu_memory(nvidia_info["cmd"])
        if fm.get("ok"):
            nv["final"] = {"used_mb": fm["used_mb"], "total_mb": fm["total_mb"],
                           "free_mb": fm["free_mb"]}
            if (not nv["peak"]) or fm["used_mb"] > nv["peak"]["used_mb"]:
                nv["peak"] = {"elapsed_s": None, "used_mb": fm["used_mb"],
                              "total_mb": fm["total_mb"], "free_mb": fm["free_mb"]}
                if nv["min_free"] is None or fm["free_mb"] < nv["min_free"]["free_mb"]:
                    nv["min_free"] = {"elapsed_s": None, "used_mb": fm["used_mb"],
                                      "total_mb": fm["total_mb"],
                                      "free_mb": fm["free_mb"]}
        apps_final = query_compute_apps(nvidia_info["cmd"])
    else:
        apps_final = {"ok": False, "apps": [],
                      "error": nv.get("error") or "nvidia-smi 不可用"}
        fm = None

    apps_union = []
    seen_apps = set()
    for snap in agg["app_snapshots"]:
        for a in snap.get("apps") or []:
            key = (a.get("pid"), a.get("process_name"), a.get("used_memory_mb"))
            if key not in seen_apps:
                seen_apps.add(key)
                apps_union.append(a)
    for a in apps_final.get("apps") or []:
        key = (a.get("pid"), a.get("process_name"), a.get("used_memory_mb"))
        if key not in seen_apps:
            seen_apps.add(key)
            apps_union.append(a)
    gpu["compute_apps"] = {
        "ok": apps_final.get("ok"),
        "error": apps_final.get("error"),
        "apps": apps_union,
        "final_apps": apps_final.get("apps") or [],
        "ollama_process_found": any("ollama" in (a.get("process_name") or "").lower()
                                    for a in apps_union),
    }
    if nv.get("baseline") and nv.get("peak"):
        nv["peak_delta_mb"] = round(nv["peak"]["used_mb"] - nv["baseline"]["used_mb"], 1)

    cli_cmd = ollama_info.get("cmd")
    if cli_cmd:
        pr = run_cmd(cli_cmd + ["ps"], timeout=20,
                     env_extra={"OLLAMA_HOST": host})
        o_ps = {"ok": pr["ok"],
                "error": None if pr["ok"] else (pr["error"] or pr["stderr"]
                                                or f"退出码 {pr['returncode']}"),
                "raw": pr["stdout"] if pr["ok"] else None,
                "rows": [], "processor": None, "size": None, "model_row": None}
        if pr["ok"]:
            rows = parse_ollama_ps(pr["stdout"])
            o_ps["rows"] = rows
            row = next((r for r in rows if model_matches(r.get("name"), model)), None)
            if row:
                o_ps["model_row"] = row
                o_ps["processor"] = row.get("processor")
                o_ps["size"] = row.get("size")
        gpu["ollama_ps"] = o_ps
        lr = run_cmd(cli_cmd + ["list"], timeout=20,
                     env_extra={"OLLAMA_HOST": host})
        o_list = {"ok": lr["ok"],
                  "error": None if lr["ok"] else (lr["error"] or lr["stderr"]
                                                  or f"退出码 {lr['returncode']}"),
                  "raw": lr["stdout"] if lr["ok"] else None,
                  "model_listed": None}
        if lr["ok"]:
            names = parse_ollama_list(lr["stdout"])
            o_list["model_listed"] = any(model_matches(n, model) for n in names)
        gpu["ollama_list"] = o_list
    else:
        note = ollama_info.get("note") or "未找到 ollama CLI"
        gpu["ollama_ps"] = {"ok": False, "error": note, "raw": None, "rows": [],
                            "processor": None, "size": None, "model_row": None}
        gpu["ollama_list"] = {"ok": False, "error": note, "raw": None,
                              "model_listed": None}

    inference_attempted = text_attempted or image_attempted
    inference_ok = text_ok or image_ok
    gpu_status, gpu_notes = evaluate_gpu(gpu, model, inference_attempted,
                                         inference_ok, nv.get("configured"))
    gpu["status"] = gpu_status
    gpu["notes"] = gpu_notes
    gpu_detail = build_gpu_detail(gpu)
    if gpu_status == "PASS":
        add_check(report, "gpu", "GPU / 显存 / PROCESSOR", "PASS", gpu_detail)
    elif gpu_status == "WARN":
        report["warnings"].append("GPU 检查: " + (gpu_notes[0] if gpu_notes else gpu_detail))
        add_check(report, "gpu", "GPU / 显存 / PROCESSOR", "WARN", gpu_detail)
    elif gpu_status == "FAIL":
        report["errors"].append("GPU 检查: " + (gpu_notes[0] if gpu_notes else gpu_detail))
        add_check(report, "gpu", "GPU / 显存 / PROCESSOR", "FAIL", gpu_detail)
    else:
        add_check(report, "gpu", "GPU / 显存 / PROCESSOR", "SKIP", gpu_detail)

    # ---------------- 8. bbox 汇总检查 ----------------
    bbox_summary, bbox_status, bbox_detail = summarize_bbox(report["images"])
    report["bbox_summary"] = bbox_summary
    if bbox_status == "PASS":
        add_check(report, "bbox", "bbox 坐标校验（越界 / 归一化检测）", "PASS", bbox_detail)
    elif bbox_status == "WARN":
        report["warnings"].append("bbox 校验: " + bbox_detail)
        add_check(report, "bbox", "bbox 坐标校验（越界 / 归一化检测）", "WARN", bbox_detail)
    elif bbox_status == "FAIL":
        report["errors"].append("bbox 校验: " + bbox_detail)
        add_check(report, "bbox", "bbox 坐标校验（越界 / 归一化检测）", "FAIL", bbox_detail)
    else:
        add_check(report, "bbox", "bbox 坐标校验（越界 / 归一化检测）", "SKIP", bbox_detail)

    return finish(report, json_path, md_path)


def evaluate_gpu(gpu, model, inference_attempted, inference_ok, nv_configured):
    notes = []
    status = "PASS"
    api = gpu["api_ps"]
    if not api.get("ok"):
        status = merge_status(status, "WARN")
        notes.append("GET /api/ps 失败: " + short(str(api.get("error")), 160))
    else:
        m = api.get("model")
        if m is None:
            if inference_ok:
                status = merge_status(status, "WARN")
                notes.append("/api/ps 中未找到模型（可能已卸载或 keep_alive 到期；"
                             "Ollama 默认保活 5 分钟）")
            else:
                notes.append("/api/ps 中未找到模型（尚无成功推理）")
        else:
            vram = m.get("size_vram")
            size = m.get("size")
            if not isinstance(vram, (int, float)):
                status = merge_status(status, "WARN")
                notes.append("/api/ps 未返回 size_vram，无法确认模型是否驻留显存")
            elif vram <= 0:
                status = merge_status(status, "FAIL")
                notes.append("size_vram=0：模型未驻留显存（可能在 CPU 上运行）")
            elif isinstance(size, (int, float)) and size > 0:
                ratio = vram / size
                if ratio < 0.9:
                    status = merge_status(status, "WARN")
                    notes.append(f"仅 {ratio * 100:.0f}% 模型驻留显存（size_vram/size）")

    ps = gpu["ollama_ps"]
    proc = ps.get("processor") if ps.get("ok") else None
    if not ps.get("ok"):
        err = str(ps.get("error") or "")
        if "未找到 ollama CLI" in err or "ollama-bin none" in err or "跳过 CLI" in err:
            notes.append("ollama CLI 不可用，跳过 `ollama ps` 的 PROCESSOR 检查")
        else:
            status = merge_status(status, "WARN")
            notes.append("`ollama ps` 失败: " + short(err, 160))
    elif proc:
        if "GPU" in proc:
            if not re.search(r"100\s*%\s*GPU", proc):
                status = merge_status(status, "WARN")
                notes.append(f"`ollama ps` PROCESSOR={proc}（非 100% GPU，部分计算在 CPU）")
        else:
            status = merge_status(status, "FAIL")
            notes.append(f"`ollama ps` PROCESSOR={proc}：未显示 GPU")
    elif inference_ok:
        status = merge_status(status, "WARN")
        notes.append("`ollama ps` 中未解析到模型行/PROCESSOR（模型可能已卸载）")

    nv = gpu["nvidia_smi"]
    ca = gpu["compute_apps"]
    if nv_configured and nv.get("available"):
        apps = ca.get("apps") or []
        base = nv.get("baseline") or {}
        peak = nv.get("peak") or {}
        delta = None
        if base.get("used_mb") is not None and peak.get("used_mb") is not None:
            delta = peak["used_mb"] - base["used_mb"]
        if not ca.get("ollama_process_found") and (delta is None or delta < 2000):
            status = merge_status(status, "WARN")
            notes.append("nvidia-smi 未看到 ollama runner 进程，显存峰值也未明显上升"
                         "（采样可能错过，或模型未加载到 GPU）")
        if ca.get("ok") is False:
            status = merge_status(status, "WARN")
            notes.append("nvidia-smi --query-compute-apps 失败: "
                         + short(str(ca.get("error")), 120))
    elif nv_configured and not nv.get("available"):
        status = merge_status(status, "WARN")
        notes.append("nvidia-smi 不可用，无法直接核对显存/进程: "
                     + short(str(nv.get("error")), 160))
        notes.append("（注：若在 bwrap/容器等受限 shell 中运行，/dev/nvidia* 可能未挂载，"
                     "导致 nvidia-smi 失败；请在主机终端确认）")
    else:
        notes.append("nvidia-smi 已禁用（--nvidia-smi none），仅依据 Ollama API/CLI 判断")

    if not inference_attempted:
        return "SKIP", notes + ["未执行任何推理请求，GPU 检查跳过"]
    if not inference_ok:
        return merge_status(status, "WARN"), notes + ["没有成功的推理请求，GPU 驻留情况仅供参考"]
    return status, notes


def build_gpu_detail(gpu):
    parts = []
    nv = gpu["nvidia_smi"]
    if nv.get("available"):
        name = nv.get("gpu_name") or "GPU"
        base = nv.get("baseline") or {}
        peak = nv.get("peak") or {}
        s = f"{name} 显存基线 {fmt_num(base.get('used_mb'), 0)} MiB → 峰值 " \
            f"{fmt_num(peak.get('used_mb'), 0)} MiB"
        apps = gpu["compute_apps"].get("apps") or []
        ollama_apps = [a for a in apps if "ollama" in (a.get("process_name") or "").lower()]
        if ollama_apps:
            s += "；nvidia-smi 可见 ollama 进程"
        parts.append(s)
    elif nv.get("configured"):
        parts.append("nvidia-smi 不可用")
    ps = gpu["ollama_ps"]
    if ps.get("ok") and ps.get("processor"):
        parts.append(f"PROCESSOR={ps.get('processor')}")
    api = gpu["api_ps"]
    m = api.get("model") if api.get("ok") else None
    if m:
        ratio = m.get("vram_ratio")
        ratio_txt = f"{ratio * 100:.1f}%" if isinstance(ratio, (int, float)) else "-"
        parts.append(f"size_vram={fmt_bytes(m.get('size_vram'))}/"
                     f"{fmt_bytes(m.get('size'))}（{ratio_txt}）")
    if not parts:
        notes = gpu.get("notes") or []
        parts.append(notes[0] if notes else "无 GPU 信息")
    return "；".join(parts)


def summarize_bbox(images):
    cons = [im.get("coordinate_convention") for im in images]
    s = {
        "images_total": len(images),
        "json_valid": sum(1 for im in images if im.get("json_valid")),
        "schema_ok": sum(1 for im in images if im.get("schema_ok")),
        "pixel_in_range_images": sum(
            1 for im in images
            if im.get("json_valid") and im.get("schema_ok")
            and im.get("coordinate_convention") == "pixel"),
        "bbox_out_of_range_images": sum(
            1 for im in images if (im.get("out_of_range_count") or 0) > 0),
        "normalized_0_1_images": sum(1 for c in cons if c == "normalized_0_1"),
        "normalized_0_1000_images": sum(1 for c in cons if c == "normalized_0_1000"),
        "suspected_normalized_0_1_images": sum(
            1 for c in cons if c == "suspected_normalized_0_1"),
        "mixed_images": sum(1 for c in cons if c == "mixed"),
        "out_of_range_unknown_images": sum(
            1 for c in cons if c == "out_of_range_unknown"),
        "no_objects_images": sum(1 for c in cons if c == "no_objects"),
        "size_unknown_images": sum(1 for c in cons if c == "unknown_size"),
        "invalid_images": sum(1 for c in cons if c == "invalid"),
        "objects_total": sum(len(im.get("objects") or []) for im in images),
        "objects_out_of_range": sum(int(im.get("out_of_range_count") or 0)
                                    for im in images),
    }
    s["conventions"] = cons
    if not images:
        return s, "FAIL", "没有测试图片，无法校验 bbox"
    if (s["invalid_images"] or s["out_of_range_unknown_images"] or s["mixed_images"]):
        detail = (f"越界且无法判断/混合/非法: invalid {s['invalid_images']} 张，"
                  f"越界未知约定 {s['out_of_range_unknown_images']} 张，"
                  f"混合约定 {s['mixed_images']} 张")
        return s, "FAIL", detail
    if s["normalized_0_1_images"] or s["normalized_0_1000_images"]:
        detail = (f"检测到 bbox 越界，疑似归一化坐标：0–1 {s['normalized_0_1_images']} 张、"
                  f"0–1000 {s['normalized_0_1000_images']} 张；已在报告标注并给出换算 bbox")
        return s, "WARN", detail
    if s["suspected_normalized_0_1_images"]:
        detail = (f"{s['suspected_normalized_0_1_images']} 张 bbox 未越界但所有坐标 ≤1，"
                  "疑似 0–1 归一化坐标")
        return s, "WARN", detail
    if s["json_valid"] == 0:
        return s, "FAIL", f"{len(images)} 张图片均未得到合法 JSON 输出"
    if s["bbox_out_of_range_images"]:
        return s, "FAIL", f"{s['bbox_out_of_range_images']} 张图片 bbox 越界"
    detail = (f"{s['objects_total']} 个对象 bbox 均在像素范围内"
              f"（{s['json_valid']}/{len(images)} 张 JSON 合法，"
              f"objects 为空 {s['no_objects_images']} 张）")
    return s, "PASS", detail


def main(argv=None):
    args = build_arg_parser().parse_args(argv)
    host = detector.normalize_host(args.host)
    ollama_info = resolve_ollama_bin(args.ollama_bin)
    nvidia_info = resolve_nvidia_smi(args.nvidia_smi)
    report = new_report(args, host, ollama_info, nvidia_info)

    results_dir = os.path.abspath(args.results_dir)
    json_path = os.path.join(results_dir, f"acceptance_{report['timestamp']}.json")
    md_path = os.path.join(results_dir, f"acceptance_{report['timestamp']}.md")
    report["report_files"] = {"json": json_path, "md": md_path}

    try:
        os.makedirs(results_dir, exist_ok=True)
    except OSError as e:
        print(f"[错误] 无法创建结果目录 {results_dir}: {e}", file=sys.stderr)
        return 2

    try:
        return run(args, report, host, ollama_info, nvidia_info, json_path, md_path)
    except KeyboardInterrupt:
        print("\n[中断] 用户取消", file=sys.stderr)
        return 130
    except Exception as e:  # 兜底：尽量写出一份带异常信息的报告
        import traceback
        tb = traceback.format_exc()
        report["errors"].append(f"脚本未捕获异常: {e}")
        add_check(report, "internal", "脚本执行", "FAIL",
                  f"未捕获异常: {short(str(e), 160)}")
        print(f"[错误] 脚本未捕获异常: {e}", file=sys.stderr)
        print(tb, file=sys.stderr)
        report["traceback"] = tb
        return finish(report, json_path, md_path, 2)


if __name__ == "__main__":
    sys.exit(main())
