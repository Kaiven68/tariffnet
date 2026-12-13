"""自检：确认三个矿工和控制台都活着，并跑一拍评测。

用法（控制台已启动的情况下，另开一个终端）：
    python smoke_test.py
"""

import json
import os
import sys
import urllib.request

if os.name == "nt":
    os.system("chcp 65001 >nul")
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE = "http://127.0.0.1:8000"


def main():
    state = json.load(urllib.request.urlopen(BASE + "/api/state", timeout=5))
    print(f"[1] 控制台在线：{state['n_tasks']} 个商品，{len(state['miners'])} 个矿工")
    for m in state["miners"]:
        try:
            r = json.load(urllib.request.urlopen(f"http://127.0.0.1:{m['port']}/health", timeout=3))
            print(f"    - {m['name']:<12} :{m['port']} {'OK' if r.get('ok') else 'FAIL'}")
        except Exception as e:
            print(f"    - {m['name']:<12} :{m['port']} 不可达：{e}")

    req = urllib.request.Request(BASE + "/api/run", data=b"", method="POST")
    res = json.load(urllib.request.urlopen(req, timeout=180))
    print(f"\n[2] 第 {res['epoch']} 拍完成，发出 {res['reward_sum']} TAO\n")

    head = f"{'矿工':<14}{'编码':>7}{'依据':>7}{'税费':>7}{'原题':>7}{'改写':>7}{'Q分':>8}{'奖励':>8}  状态"
    print(head)
    print("-" * 92)
    for m in sorted(res["miners"], key=lambda x: -(x.get("Q") or 0)):
        if m.get("excluded"):
            print(f"{m['name']:<14}  已排除")
            continue
        flags = [f["code"] for f in m.get("flags", [])]
        status = "被抓：" + ",".join(flags) if flags else "通过"
        print(
            f"{m['name']:<14}"
            f"{m['code'] * 100:>6.0f}%"
            f"{m['basis'] * 100:>6.0f}%"
            f"{m['duty'] * 100:>6.0f}%"
            f"{m['orig_acc'] * 100:>6.0f}%"
            f"{m['var_acc'] * 100:>6.0f}%"
            f"{m['Q']:>8.1f}"
            f"{m['reward']:>8.1f}"
            f"  {status}"
        )


if __name__ == "__main__":
    main()
