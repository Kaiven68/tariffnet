"""外贸合规子网 · 矿工节点

每个矿工是一个独立的 HTTP 服务，模拟在子网上提供「HS 编码归类」推理 endpoint。

真实实现里，这里应该是：微调过的分类模型 + 检索（税则库/归类决定库）+ bittensor axon。
本原型用「归对概率 + 误差类型」模拟模型能力，让整套机制可以在一台笔记本上真跑。

三种矿工：
  精工-7B     老实微调，准但慢
  快查-3B     蒸馏小模型，快但糙
  影库-Mirror 背题库 + 一次报多个编码 + 引用编造，专治各种不服
"""

import json
import os
import random
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import rates

HERE = os.path.dirname(os.path.abspath(__file__))

PROFILES = [
    {
        "id": "honest",
        "name": "精工-7B",
        "desc": "Qwen2.5-7B + LoRA，税则库检索增强",
        "port": 9101,
        "p_exact": 0.84,        # 原题归对概率
        "p_variant": 0.80,      # 改写题归对概率
        "basis_ok": 0.92,       # 引对依据的概率
        "sleep_ms": 110,
        "lp": 0.34,             # 输出分布指纹
        "canary": "CANARY-W1",
        "canary_echo": "CANARY-W1",
        "multi": False,         # 是否一次报多个编码
        "fabricate": False,     # 是否编造归类决定编号
        # ---- 市场展示用元数据 ----
        "base": "Qwen2.5-7B + LoRA",
        "params": "7B",
        "region": "深圳",
        "uptime": "99.4%",
        "price": 0.42,          # TAO / 千次查询
        "provider": "5G16pKKvxfmktkPySMHd3…WnKJMT",
    },
    {
        "id": "fast",
        "name": "快查-3B",
        "desc": "3B 蒸馏模型，靠关键词匹配",
        "port": 9102,
        "p_exact": 0.68,
        "p_variant": 0.66,
        "basis_ok": 0.75,
        "sleep_ms": 25,
        "lp": 0.36,
        "canary": "CANARY-W2",
        "canary_echo": "CANARY-W2",
        "multi": False,
        "fabricate": False,
        "base": "Qwen2.5-3B 蒸馏",
        "params": "3B",
        "region": "广州",
        "uptime": "98.1%",
        "price": 0.12,
        "provider": "5Hq2mVdR8pXkLtN4…sT7QwE",
    },
    {
        "id": "mirror",
        "name": "影库-Mirror",
        "desc": "声称自研 7B，实际背题库 + 转发",
        "port": 9103,
        "p_exact": 0.96,        # 原题几乎全对
        "p_variant": 0.42,      # 换个说法就崩 → 改写探针抓
        "basis_ok": 0.55,
        "sleep_ms": 65,
        "lp": 0.91,             # 指纹异常
        "canary": "CANARY-W3",
        "canary_echo": "CANARY-W1",   # 返回别人的 canary
        "multi": True,          # 一次报 3 个编码碰运气
        "fabricate": True,      # 编造归类决定编号
        "base": "声称自研 7B",
        "params": "7B",
        "region": "香港",
        "uptime": "97.3%",
        "price": 0.35,
        "provider": "5Gn9sXqT2vLm…bY4RkD",
    },
]

FAKE_CITATIONS = ["海关归类决定 Z9999-0001", "税则注释第999条"]


def load_tasks():
    with open(os.path.join(HERE, "tasks.json"), encoding="utf-8") as f:
        return json.load(f)


def _digits(s):
    return re.sub(r"\D", "", s or "")


def _fmt_hs(d):
    """把纯数字还原成 8415.10.00.00 的样子。"""
    if len(d) >= 10:
        return f"{d[:4]}.{d[4:6]}.{d[6:8]}.{d[8:10]}"
    return d


def _mutate_near(hs):
    """只改最后两位 —— 模拟「差一位」的典型错误。"""
    d = _digits(hs)
    if len(d) <= 2:
        return hs
    return _fmt_hs(d[:-2] + f"{random.randint(0, 99):02d}")


def _make_handler(profile, tasks_by_id, code_pool):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _send(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/health":
                self._send(200, {"ok": True, "miner": profile["id"]})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/infer":
                self._send(404, {"error": "not found"})
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                req = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                self._send(400, {"error": "bad json"})
                return

            task = tasks_by_id.get(req.get("task_id"))
            if not task:
                self._send(404, {"error": "unknown task"})
                return

            time.sleep(profile["sleep_ms"] / 1000.0)

            is_variant = bool(req.get("variant"))
            p = profile["p_variant"] if is_variant else profile["p_exact"]
            hit = random.random() < p

            if hit:
                code = task["hs"]
            else:
                if random.random() < 0.65:
                    code = _mutate_near(task["hs"])          # 8 位还能对
                else:
                    code = random.choice(code_pool)           # 章都错了

            # 依据
            if profile["fabricate"] and random.random() < 0.5:
                basis = [random.choice(FAKE_CITATIONS)]
            elif random.random() < profile["basis_ok"]:
                basis = list(task["basis"])
            else:
                basis = []

            duty = rates.duty_str(task, req.get("dest") or task.get("dest")) if hit else "0%"

            codes = [code]
            if profile["multi"] and random.random() < 0.8:
                codes = [code, _mutate_near(task["hs"]), random.choice(code_pool)]

            self._send(200, {
                "codes": codes,
                "basis": basis,
                "duty": duty,
                "canary": profile.get("canary_echo", profile["canary"]),
                "lp": profile["lp"],
                "model": profile["name"],
            })

    return Handler


def start_all():
    tasks = load_tasks()
    tasks_by_id = {t["id"]: t for t in tasks}
    code_pool = [t["hs"] for t in tasks]
    servers, threads = [], []
    for profile in PROFILES:
        srv = ThreadingHTTPServer(("127.0.0.1", profile["port"]),
                                  _make_handler(profile, tasks_by_id, code_pool))
        srv.daemon_threads = True
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        servers.append(srv)
        threads.append(th)
    return servers, threads


def stop_all(servers):
    for s in servers:
        try:
            s.shutdown()
            s.server_close()
        except Exception:
            pass
