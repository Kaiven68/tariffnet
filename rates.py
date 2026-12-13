"""目的国税率与航线系数（演示数据）

同一 HS 编码在不同目的国的税率不同：MFN、附加税、自贸协定优惠、碳关税都会影响。
真实项目应接各国税则库；原型用「基准税率 × 目的国系数」模拟，保证同样的输入给出同样的结果。

系数含义：相对基准税率的倍数。东盟 0.30 表示可享 RCEP 协定税率，
巴西 1.40 表示叠加了较高的进口环节税负。
"""

DESTS = {
    "US":    {"label": "美国",     "factor": 1.00, "note": "MFN + 301 附加税"},
    "CA":    {"label": "加拿大",   "factor": 0.95, "note": "MFN"},
    "MX":    {"label": "墨西哥",   "factor": 0.90, "note": "MFN + IGI"},
    "BR":    {"label": "巴西",     "factor": 1.40, "note": "MFN + 州税，税负偏高"},
    "EU":    {"label": "欧盟",     "factor": 0.85, "note": "MFN + CBAM（部分品类）"},
    "UK":    {"label": "英国",     "factor": 0.85, "note": "UKGT"},
    "JP":    {"label": "日本",     "factor": 0.70, "note": "MFN，可申请 EPA 优惠"},
    "KR":    {"label": "韩国",     "factor": 0.75, "note": "MFN + 中韩 FTA"},
    "ASEAN": {"label": "东盟",     "factor": 0.30, "note": "RCEP 协定税率"},
    "IN":    {"label": "印度",     "factor": 1.30, "note": "MFN + 附加税"},
    "AU":    {"label": "澳大利亚", "factor": 0.60, "note": "MFN + ChAFTA"},
    "ME":    {"label": "中东",     "factor": 0.50, "note": "GCC 统一关税 5%"},
    "ZA":    {"label": "南非",     "factor": 0.80, "note": "MFN + 南部非洲关税同盟"},
    "CN":    {"label": "中国",     "factor": 0.90, "note": "进口关税 + 13% 增值税"},
}

# 发出地：影响头程运费与本地费用
ORIGINS = {
    "SZ": {"label": "深圳", "mult": 1.00, "local": 800, "note": "盐田 / 蛇口"},
    "GZ": {"label": "广州", "mult": 1.01, "local": 820, "note": "南沙港"},
    "NB": {"label": "宁波", "mult": 0.98, "local": 850, "note": "宁波舟山港"},
    "SH": {"label": "上海", "mult": 1.05, "local": 900, "note": "洋山港"},
    "QD": {"label": "青岛", "mult": 1.02, "local": 820, "note": "青岛港"},
    "TJ": {"label": "天津", "mult": 1.03, "local": 840, "note": "天津港"},
}

DEFAULT_ORIGIN = "SZ"

DEFAULT_DEST = "US"


def parse_rate(duty_str):
    try:
        return float(str(duty_str).strip().rstrip("%")) / 100.0
    except Exception:
        return 0.0


def dest_meta(dest):
    return DESTS.get(dest, DESTS[DEFAULT_DEST])


def rate_for(task, dest):
    """某商品在某目的国的税率。"""
    base = parse_rate(task.get("duty", "0%"))
    return round(base * dest_meta(dest)["factor"], 6)


def duty_str(task, dest):
    return f"{rate_for(task, dest) * 100:.1f}%"
