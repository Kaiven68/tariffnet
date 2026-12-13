"""外贸合规子网 · 控制台

一条命令起全套（零依赖，只用 Python 标准库）：
    python app.py

  1. 9101/9102/9103 起三个矿工 endpoint（真实 HTTP 服务）
  2. 8000 起控制台（排行榜 + 一键跑一轮评测）
  3. 点按钮就跑真实的「出题 → 推理 → 按位打分 → 依据核验 → 分奖励」
"""

import json
import os
import sys
import threading
import traceback
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import miners
import rates
import validator

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
PORT = 8000

# Windows 控制台默认 GBK，中文会花屏，这里切成 UTF-8
if os.name == "nt":
    os.system("chcp 65001 >nul")
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

TASKS = miners.load_tasks()
STATE = {"results": None, "epoch": 0, "history": []}
_LOCK = threading.Lock()

# ---------------------------------------------------------------------------
# 运费与落地成本模型（演示数据）
# 真实版本应接货代报价 API 或历史成交价；这里用确定性公式，保证同样的输入同样的报价。
# ---------------------------------------------------------------------------
ROUTES = {
    "US": {"sea_base": 3200, "sea_per_ton": 780, "air_per_kg": 28.0,
           "sea_days": (26, 32), "air_days": (4, 6)},
    "CA": {"sea_base": 3400, "sea_per_ton": 800, "air_per_kg": 29.0,
           "sea_days": (28, 34), "air_days": (4, 6)},
    "MX": {"sea_base": 4200, "sea_per_ton": 900, "air_per_kg": 34.0,
           "sea_days": (30, 40), "air_days": (5, 8)},
    "BR": {"sea_base": 5200, "sea_per_ton": 1100, "air_per_kg": 38.0,
           "sea_days": (35, 45), "air_days": (6, 9)},
    "EU": {"sea_base": 3800, "sea_per_ton": 840, "air_per_kg": 31.0,
           "sea_days": (30, 38), "air_days": (5, 7)},
    "UK": {"sea_base": 3900, "sea_per_ton": 860, "air_per_kg": 32.0,
           "sea_days": (30, 38), "air_days": (5, 7)},
    "JP": {"sea_base": 1800, "sea_per_ton": 520, "air_per_kg": 22.0,
           "sea_days": (7, 12), "air_days": (2, 4)},
    "KR": {"sea_base": 1700, "sea_per_ton": 500, "air_per_kg": 21.0,
           "sea_days": (6, 10), "air_days": (2, 3)},
    "ASEAN": {"sea_base": 1500, "sea_per_ton": 460, "air_per_kg": 19.0,
              "sea_days": (6, 10), "air_days": (2, 3)},
    "IN": {"sea_base": 2800, "sea_per_ton": 680, "air_per_kg": 24.0,
           "sea_days": (14, 20), "air_days": (3, 5)},
    "AU": {"sea_base": 2600, "sea_per_ton": 620, "air_per_kg": 25.0,
           "sea_days": (12, 18), "air_days": (3, 5)},
    "ME": {"sea_base": 3000, "sea_per_ton": 700, "air_per_kg": 26.0,
           "sea_days": (18, 24), "air_days": (4, 6)},
    "ZA": {"sea_base": 4000, "sea_per_ton": 880, "air_per_kg": 33.0,
           "sea_days": (28, 36), "air_days": (5, 7)},
    "CN": {"sea_base": 800, "sea_per_ton": 200, "air_per_kg": 8.0,
           "sea_days": (3, 6), "air_days": (1, 2)},
}
CARRIERS = [
    {"name": "顺捷海运", "kind": "综合货代", "mult": 0.92, "customs": 300, "misc": 180,
     "reliability": 0.96, "note": "价格低，舱位要等", "offs": 3,
     "level": "V2", "license": "NVOCC MOC-NV 08712", "deposit": 50000,
     "ontime": 0.93, "complaints": 2},
    {"name": "泛亚国际", "kind": "一级货代", "mult": 1.00, "customs": 300, "misc": 220,
     "reliability": 0.98, "note": "基准价，走货稳定", "offs": 0,
     "level": "V3", "license": "NVOCC MOC-NV 03215", "deposit": 100000,
     "ontime": 0.97, "complaints": 0},
    {"name": "飞驰急运", "kind": "快线专供", "mult": 1.18, "customs": 350, "misc": 260,
     "reliability": 0.99, "note": "贵，但时效最快", "offs": -3,
     "level": "V2", "license": "货代备案 4403-1182", "deposit": 50000,
     "ontime": 0.99, "complaints": 1},
]


def parse_rate(duty_str):
    """'16.5%' -> 0.165"""
    try:
        return float(str(duty_str).strip().rstrip("%")) / 100.0
    except Exception:
        return 0.0


def build_quote(task, qty, weight_kg, volume_m3, value_rmb, mode="sea", hs_info=None, dest=None, origin=None):
    dest = dest or task.get("dest") or rates.DEFAULT_DEST
    origin = origin or rates.DEFAULT_ORIGIN
    route = ROUTES.get(dest, ROUTES["US"])
    o = rates.ORIGINS.get(origin, rates.ORIGINS[rates.DEFAULT_ORIGIN])
    # 计费吨：海运按「重量吨 / 体积吨」取大；空运按体积重 167kg/m³
    if mode == "air":
        chargeable = max(weight_kg, volume_m3 * 167.0)
        unit = "kg"
        base = 600.0
        per = route["air_per_kg"]
        days = route["air_days"]
    else:
        chargeable = max(weight_kg / 1000.0, volume_m3)
        unit = "计费吨"
        base = route["sea_base"]
        per = route["sea_per_ton"]
        days = route["sea_days"]

    duty_rate = rates.rate_for(task, dest)
    duty = round(value_rmb * duty_rate, 2)

    carriers = []
    for c in CARRIERS:
        freight = round((base + per * chargeable) * c["mult"] * o["mult"] + o["local"], 2)
        total = round(freight + c["customs"] + c["misc"] + duty, 2)
        lo = max(1, days[0] + c.get("offs", 0))
        hi = max(lo + 1, days[1] + c.get("offs", 0))
        carriers.append({
            "name": c["name"],
            "kind": c["kind"],
            "note": c["note"],
            "eta": f"{lo}-{hi} 天",
            "freight": freight,
            "customs": c["customs"],
            "misc": c["misc"],
            "duty": duty,
            "total": total,
            "reliability": f"{c['reliability'] * 100:.0f}%",
            "per_kg": round(total / max(weight_kg, 1), 2),
            "level": c.get("level", "V1"),
            "license": c.get("license", ""),
            "deposit": c.get("deposit", 0),
            "ontime": c.get("ontime", 0.9),
            "complaints": c.get("complaints", 0),
        })
    carriers.sort(key=lambda x: x["total"])

    return {
        "task": {"id": task["id"], "product": task["product"], "spec": task["spec"],
                 "dest": dest, "variant": task["variant"]},
        "dest": {"code": dest, "label": rates.dest_meta(dest)["label"],
                 "note": rates.dest_meta(dest)["note"]},
        "origin": {"code": origin, "label": o["label"], "note": o["note"]},
        "input": {"qty": qty, "weight_kg": weight_kg, "volume_m3": volume_m3,
                  "value_rmb": value_rmb, "mode": mode},
        "hs": hs_info or {},
        "duty_rate": duty_rate,
        "duty": duty,
        "chargeable": round(chargeable, 2),
        "chargeable_unit": unit,
        "carriers": carriers,
        "best": carriers[0]["name"] if carriers else None,
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, obj)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            try:
                with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except FileNotFoundError:
                self._send(404, "dashboard not found", "text/plain; charset=utf-8")
        elif path == "/api/state":
            self._json({
                "epoch": STATE["epoch"],
                "n_tasks": len(TASKS),
                "tasks": [{"id": t["id"], "product": t["product"], "dest": t["dest"], "hs": t["hs"]} for t in TASKS],
                "miners": [
                    {
                        "id": p["id"], "name": p["name"], "desc": p["desc"], "port": p["port"],
                        "base": p.get("base", ""), "params": p.get("params", ""),
                        "region": p.get("region", ""), "uptime": p.get("uptime", ""),
                        "price": p.get("price", 0), "provider": p.get("provider", ""),
                    }
                    for p in miners.PROFILES
                ],
                "results": STATE["results"],
                "history": STATE["history"][-8:],
            })
        elif path == "/api/health":
            self._json({"ok": True})
        elif path == "/api/classify":
            qs = parse_qs(urlparse(self.path).query)
            tid = qs.get("task", [""])[0]
            query = qs.get("q", [""])[0].strip()
            variant = qs.get("variant", ["0"])[0] in ("1", "true")
            dest = qs.get("dest", [""])[0] or None

            task, similarity, exact = None, 1.0, True
            if tid:
                task = next((t for t in TASKS if t["id"] == tid), None)
            elif query:
                task, similarity = validator.match_task(TASKS, query)
                exact = similarity >= 0.999
            if not task:
                self._json({"error": "没找到匹配的商品"}, 404)
                return
            dest = dest or task.get("dest") or rates.DEFAULT_DEST

            try:
                results = validator.classify_once(miners.PROFILES, task, variant=variant, dest=dest)
            except Exception:
                traceback.print_exc()
                self._json({"error": traceback.format_exc()}, 500)
                return
            self._json({
                "task": {
                    "id": task["id"], "product": task["product"], "spec": task["spec"],
                    "dest": dest, "hs": task["hs"], "basis": task["basis"],
                    "duty": rates.duty_str(task, dest), "variant": task["variant"],
                },
                "dest": {"code": dest, "label": rates.dest_meta(dest)["label"],
                         "note": rates.dest_meta(dest)["note"]},
                "match": {"query": query, "similarity": round(similarity, 3), "exact": exact},
                "variant_asked": variant,
                "results": results,
            })
        elif path == "/api/quote":
            qs = parse_qs(urlparse(self.path).query)
            tid = qs.get("task", [""])[0]
            task = next((t for t in TASKS if t["id"] == tid), None)
            if not task:
                self._json({"error": "unknown task"}, 404)
                return

            def f(name, default):
                try:
                    return float(qs.get(name, [str(default)])[0])
                except Exception:
                    return default

            qty = f("qty", 1000)
            weight = f("weight", 500)
            volume = f("volume", 3)
            value = f("value", 200000)
            mode = qs.get("mode", ["sea"])[0]
            dest = qs.get("dest", [""])[0] or task.get("dest") or rates.DEFAULT_DEST
            origin = qs.get("origin", [""])[0] or rates.DEFAULT_ORIGIN

            # HS 编码由三家节点竞争给出，取多数票
            results = validator.classify_once(miners.PROFILES, task, dest=dest)
            codes = [r["codes"][0] for r in results if r.get("codes")]
            top = Counter(codes).most_common(1)[0] if codes else ("", 0)
            hs_info = {
                "code": top[0],
                "votes": f"{top[1]}/{len(results)}",
                "correct": top[0] == task["hs"],
                "truth": task["hs"],
            }
            self._json(build_quote(task, qty, weight, volume, value, mode, hs_info, dest, origin))
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        url = urlparse(self.path)
        qs = parse_qs(url.query)
        if url.path == "/api/run":
            exclude = [x for x in qs.get("exclude", [""])[0].split(",") if x]
            with _LOCK:
                try:
                    res = validator.run_epoch(miners.PROFILES, TASKS, exclude=exclude)
                except Exception:
                    traceback.print_exc()
                    self._json({"error": traceback.format_exc()}, 500)
                    return
                STATE["epoch"] += 1
                res["epoch"] = STATE["epoch"]
                STATE["results"] = res
                STATE["history"].append({
                    "epoch": res["epoch"],
                    "rewards": {m["id"]: round(m.get("reward", 0), 2) for m in res["miners"]},
                })
            self._json(res)
        elif url.path == "/api/reset":
            with _LOCK:
                STATE["results"] = None
                STATE["epoch"] = 0
                STATE["history"] = []
            self._json({"ok": True})
        else:
            self._send(404, {"error": "not found"})


def main():
    servers, _ = miners.start_all()
    app = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    app.daemon_threads = True

    print("=" * 62)
    print("  外贸合规子网 · TariffNet（本地原型）")
    print("=" * 62)
    print(f"  控制台      http://127.0.0.1:{PORT}")
    for p in miners.PROFILES:
        print(f"  矿工 {p['name']:<12} http://127.0.0.1:{p['port']}  {p['desc']}")
    print(f"  题库        {len(TASKS)} 个商品（含改写题，用于探针检测）")
    print("=" * 62)
    print("  Ctrl+C 退出")
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.shutdown()
        miners.stop_all(servers)


if __name__ == "__main__":
    main()
