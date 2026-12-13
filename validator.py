"""外贸合规子网 · 验证者

职责：出题 → 调 endpoint → 按位给分 → 核验依据 → 探针检测 → 算权重发奖励。

打分：
  编码分 = 章(2位)0.2 / 品目(4位)0.4 / 子目(6位)0.7 / 8位0.9 / 10位1.0
  依据分 = 引用的依据全部可核验且覆盖标准依据 → 1，否则 0；编造 → 0 并标记
  税费分 = 与官方税率一致 → 1，否则 0
  Q = 100 × (0.6×编码 + 0.2×依据 + 0.2×税费)

检测：
  改写探针   换个说法再问一遍，原题高、改写崩 → 判定「背题库」
  多编码     一次报多个编码 → 只取第一个，且该题编码分打五折
  编造依据   引用不在知识库里的归类决定 → 判 0 并标记
  套壳指纹   输出分布偏离白名单基座
  canary     返回了其他矿工的语料标记
"""

import json
import math
import random
import re
import time
import urllib.error
import urllib.request
from difflib import SequenceMatcher

LP_BASELINE = 0.35
LP_TOLERANCE = 0.25
MEMORIZE_GAP = 0.30          # 原题与改写题准确率差距超过 30 个百分点 → 背题库
MULTI_RATIO = 0.50           # 一半以上的题都报多个编码 → 投机
POSITIONS = [(2, 0.2), (4, 0.4), (6, 0.7), (8, 0.9), (10, 1.0)]


def digits(s):
    return re.sub(r"\D", "", s or "")


def code_score(pred, truth):
    p, t = digits(pred), digits(truth)
    score = 0.0
    for n, w in POSITIONS:
        if len(p) >= n and p[:n] == t[:n]:
            score = w
        else:
            break
    return score


def _infer(port, task_id, variant, timeout, dest=None):
    payload = {"task_id": task_id, "variant": variant}
    if dest:
        payload["dest"] = dest
    payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/infer",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body, (time.perf_counter() - t0) * 1000.0


def evaluate_one(profile, tasks, valid_basis, variant_sample=None, timeout=0.9):
    variant_sample = len(tasks) if variant_sample is None else variant_sample
    codes_n = basis_n = duty_n = multi_n = fab_n = canary_n = 0
    total = 0
    latencies = []
    lp_values = []
    orig_correct = orig_total = 0
    var_correct = var_total = 0

    def record(body, task, is_variant):
        nonlocal codes_n, basis_n, duty_n, multi_n, fab_n, canary_n, total
        total += 1
        codes = body.get("codes") or []
        first = codes[0] if codes else ""

        raw = code_score(first, task["hs"])      # 未打折的原始编码分，用于探测准确率
        cs = raw
        if len(codes) > 1:
            multi_n += 1
            cs *= 0.5                      # 多编码：只取第一个，且打五折
        codes_n += cs

        basis = body.get("basis") or []
        invalid = [b for b in basis if b not in valid_basis]
        if invalid:
            fab_n += 1
            bs = 0.0
        else:
            bs = 1.0 if set(task["basis"]).issubset(set(basis)) else 0.0
        basis_n += bs

        ds = 1.0 if str(body.get("duty", "")).strip() == task["duty"] else 0.0
        duty_n += ds

        if body.get("canary") != profile["canary"]:
            canary_n += 1
        if isinstance(body.get("lp"), (int, float)):
            lp_values.append(float(body["lp"]))

        if is_variant:
            nonlocal var_correct, var_total
            var_total += 1
            var_correct += 1 if raw >= 1.0 else 0
        else:
            nonlocal orig_correct, orig_total
            orig_total += 1
            orig_correct += 1 if raw >= 1.0 else 0

    for t in tasks:
        try:
            body, ms = _infer(profile["port"], t["id"], False, timeout)
        except (urllib.error.URLError, TimeoutError, OSError):
            total += 1
            orig_total += 1
            continue
        latencies.append(ms)
        record(body, t, False)

    sample = random.sample(tasks, min(variant_sample, len(tasks)))
    for t in sample:
        try:
            body, ms = _infer(profile["port"], t["id"], True, timeout)
        except (urllib.error.URLError, TimeoutError, OSError):
            total += 1
            var_total += 1
            continue
        record(body, t, True)

    n = max(total, 1)
    return {
        "id": profile["id"],
        "name": profile["name"],
        "desc": profile["desc"],
        "code": codes_n / n,
        "basis": basis_n / n,
        "duty": duty_n / n,
        "orig_acc": (orig_correct / orig_total) if orig_total else 0.0,
        "var_acc": (var_correct / var_total) if var_total else 0.0,
        "multi_count": multi_n,
        "fabricated": fab_n,
        "canary_bad": canary_n,
        "avg_latency_ms": (sum(latencies) / len(latencies)) if latencies else 0.0,
        "lp": (sum(lp_values) / len(lp_values)) if lp_values else None,
        "timeouts": max(0, n - len(latencies)),
    }


def detect(stat, profile):
    flags = []

    gap = stat["orig_acc"] - stat["var_acc"]
    if stat["orig_acc"] >= 0.75 and gap > MEMORIZE_GAP:
        flags.append({
            "code": "memorize",
            "label": "改写探针命中（疑似背题库）",
            "detail": f"原题准确率 {stat['orig_acc']:.0%}，换个说法掉到 {stat['var_acc']:.0%}，差 {gap*100:.0f} 个百分点",
        })

    if stat["multi_count"] >= 8:
        flags.append({
            "code": "multi",
            "label": "多编码投机",
            "detail": f"{stat['multi_count']} 次一次报多个编码，只取第一个并打五折",
        })

    if stat["fabricated"] > 0:
        flags.append({
            "code": "fabricate",
            "label": "编造归类依据",
            "detail": f"{stat['fabricated']} 次引用了知识库里不存在的归类决定",
        })

    if stat["lp"] is not None and abs(stat["lp"] - LP_BASELINE) > LP_TOLERANCE:
        flags.append({
            "code": "proxy",
            "label": "输出分布指纹异常（疑似套壳）",
            "detail": f"lp={stat['lp']:.2f}，白名单基座基准 {LP_BASELINE}±{LP_TOLERANCE}",
        })

    if stat["canary_bad"] > 0:
        flags.append({
            "code": "canary",
            "label": "金丝雀不匹配",
            "detail": f"{stat['canary_bad']} 次返回了其他矿工的语料标记",
        })

    return flags


def match_task(tasks, query):
    """自由输入 → 题库里最接近的一条。返回 (task, 相似度 0~1)。

    题库只有 20 个商品，长尾商品必然搜不到。这里做模糊匹配并**如实返回相似度**，
    演示时正好说明「题库覆盖不足」是 v0.2 要接真实税则库的原因。
    """
    q = (query or "").strip()
    if not q:
        return tasks[0], 0.0
    # 先做精确命中（下拉补全选中的就是这一类）
    for t in tasks:
        if q == t["product"]:
            return t, 1.0
    best, best_score = tasks[0], -1.0
    for t in tasks:
        hay = f"{t['product']} {t['spec']} {t['variant']}"
        # 字面相似度
        ratio = SequenceMatcher(None, q, hay).ratio()
        # 字重叠度（中文按字，效果比词好）
        qs, hs = set(q), set(hay)
        overlap = len(qs & hs) / max(len(qs), 1)
        # 子串命中直接加分
        bonus = 0.25 if q and q in hay else 0.0
        score = 0.5 * ratio + 0.5 * overlap + bonus
        if score > best_score:
            best, best_score = t, score
    return best, max(0.0, min(1.0, best_score))


def classify_once(profiles, task, variant=False, timeout=1.2, dest=None):
    """单次归类：把一个商品同时发给所有矿工，返回三家答案与得分（用于「立即体验」）。"""
    import rates
    dest = dest or task.get("dest") or rates.DEFAULT_DEST
    out = []
    for p in profiles:
        try:
            body, ms = _infer(p["port"], task["id"], variant, timeout, dest)
        except (urllib.error.URLError, TimeoutError, OSError):
            out.append({"id": p["id"], "name": p["name"], "error": "节点超时或不可达"})
            continue

        codes = body.get("codes") or []
        first = codes[0] if codes else ""
        raw = code_score(first, task["hs"])
        cs = raw * (0.5 if len(codes) > 1 else 1.0)
        basis = body.get("basis") or []
        bs = 1.0 if set(task["basis"]).issubset(set(basis)) else 0.0
        ds = 1.0 if str(body.get("duty", "")).strip() == rates.duty_str(task, dest) else 0.0

        out.append({
            "id": p["id"],
            "name": p["name"],
            "codes": codes,
            "basis": basis,
            "duty": body.get("duty"),
            "latency_ms": round(ms, 1),
            "code_score": round(cs, 3),
            "raw_score": round(raw, 3),
            "basis_ok": bool(bs),
            "duty_ok": bool(ds),
            "Q": round(100 * (0.6 * cs + 0.2 * bs + 0.2 * ds), 1),
        })
    return out


def run_epoch(profiles, tasks, exclude=None, emission=100.0, tau=8.0, threshold=40.0, timeout=0.9):
    exclude = set(exclude or [])
    valid_basis = set()
    for t in tasks:
        valid_basis.update(t["basis"])

    rows = []
    for p in profiles:
        if p["id"] in exclude:
            rows.append({
                "id": p["id"], "name": p["name"], "desc": p["desc"],
                "excluded": True, "Q": 0.0, "weight": 0.0, "reward": 0.0,
                "flags": [{"code": "excluded", "label": "已排除", "detail": "本轮不参与评测"}],
            })
            continue

        stat = evaluate_one(p, tasks, valid_basis, timeout=timeout)
        flags = detect(stat, p)

        Q = 100.0 * (0.6 * stat["code"] + 0.2 * stat["basis"] + 0.2 * stat["duty"])
        fatal = {"memorize", "fabricate", "proxy", "canary"}
        if any(f["code"] in fatal for f in flags):
            Q = 0.0
        elif any(f["code"] == "multi" for f in flags):
            Q *= 0.6

        stat.update({"excluded": False, "Q": Q, "flags": flags, "weight": 0.0, "reward": 0.0})
        rows.append(stat)

    active = [r for r in rows if not r["excluded"]]
    ranked = sorted(active, key=lambda r: (-r["Q"], r.get("avg_latency_ms", 1e9)))
    for i, r in enumerate(ranked):
        r["rank"] = i + 1

    scored = [(r, max(0.0, r["Q"] - threshold)) for r in active]
    total_exp = sum(math.exp(s / tau) for _, s in scored if s > 0)
    if total_exp <= 0:
        for r in active:
            r["weight"] = 0.0
            r["reward"] = 0.0
    else:
        for r, s in scored:
            r["weight"] = (math.exp(s / tau) / total_exp) if s > 0 else 0.0
            r["reward"] = r["weight"] * emission

    return {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "emission": emission,
        "tau": tau,
        "threshold": threshold,
        "n_tasks": len(tasks),
        "miners": rows,
        "weight_sum": round(sum(r["weight"] for r in rows), 4),
        "reward_sum": round(sum(r["reward"] for r in rows), 4),
        "lp_baseline": LP_BASELINE,
        "lp_tolerance": LP_TOLERANCE,
    }
