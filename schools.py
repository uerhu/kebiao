# -*- coding: utf-8 -*-
"""学校档案：教务平台、作息节次、校历起点。

内置档案只是“默认值 + 示例”，其他学校可以通过页面里的「设置 → 学校与作息」
改成自己的平台地址和作息，不需要改代码。自动抓取目前只实现青果教务；
其他教务系统仍可使用粘贴表格、源码或手工添加。
"""

import copy
import datetime
import json
import os
import re

# 河南大学郑州校区作息（来源：河南大学教务处「教学时间设置」2023-02-11）
HENU_ZHENGZHOU_PERIODS = [
    {"n": 1, "start": "08:30", "end": "09:15", "unit": "第一单元"},
    {"n": 2, "start": "09:25", "end": "10:10", "unit": "第一单元"},
    {"n": 3, "start": "10:20", "end": "11:05", "unit": "第二单元"},
    {"n": 4, "start": "11:15", "end": "12:00", "unit": "第二单元"},
    {"n": 5, "start": "12:00", "end": "12:45", "unit": "第二单元"},
    {"n": 6, "start": "13:30", "end": "14:15", "unit": "第三单元"},
    {"n": 7, "start": "14:25", "end": "15:10", "unit": "第三单元"},
    {"n": 8, "start": "15:20", "end": "16:05", "unit": "第三单元"},
    {"n": 9, "start": "16:15", "end": "17:00", "unit": "第四单元"},
    {"n": 10, "start": "17:00", "end": "17:45", "unit": "第四单元"},
    {"n": 11, "start": "18:10", "end": "18:55", "unit": "第五单元"},
    {"n": 12, "start": "19:05", "end": "19:50", "unit": "第五单元"},
    {"n": 13, "start": "19:55", "end": "20:40", "unit": "第五单元"},
]

HENU_ZHENGZHOU = {
    "id": "henu-zz",
    "school": "河南大学",
    "campus": "郑州校区",
    "platform": "https://xk.henu.edu.cn",
    "system": "qingguo",
    "loginApp": "喜鹊儿",
    "periods": HENU_ZHENGZHOU_PERIODS,
    "termStarts": {
        "2026-2027学年第一学期": "2026-08-31",
        "2026-2027学年第二学期": "2027-02-22",
    },
    "weeks": 18,
}

# 页面里可以直接选的预设；新增学校时在这里加一项即可。
PRESETS = [HENU_ZHENGZHOU]

SYSTEMS = {
    "qingguo": "青果（支持扫码/登录后抓取）",
    "generic": "其他系统（仅粘贴导入/手工添加）",
}

MAX_PERIODS = 20
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def default_profile():
    """默认学校档案；环境变量可以覆盖平台地址和校名。"""
    profile = copy.deepcopy(HENU_ZHENGZHOU)
    if os.environ.get("KEBIAO_SCHOOL"):
        profile["school"] = os.environ["KEBIAO_SCHOOL"].strip()
    if os.environ.get("KEBIAO_CAMPUS"):
        profile["campus"] = os.environ["KEBIAO_CAMPUS"].strip()
    if os.environ.get("KEBIAO_PLATFORM"):
        profile["platform"] = os.environ["KEBIAO_PLATFORM"].strip().rstrip("/")
    if os.environ.get("KEBIAO_LOGIN_APP"):
        profile["loginApp"] = os.environ["KEBIAO_LOGIN_APP"].strip()
    return profile


def preset_list():
    return [copy.deepcopy(p) for p in PRESETS]


def _clean_periods(raw, fallback):
    if not isinstance(raw, list):
        return copy.deepcopy(fallback)
    periods = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            n = int(item.get("n"))
        except (TypeError, ValueError):
            continue
        start = str(item.get("start") or "").strip()
        end = str(item.get("end") or "").strip()
        unit = str(item.get("unit") or "").strip()[:20]
        if not (1 <= n <= MAX_PERIODS) or not TIME_RE.match(start) or not TIME_RE.match(end):
            continue
        periods.append({"n": n, "start": start, "end": end, "unit": unit})
    periods.sort(key=lambda p: p["n"])
    # 节次必须从 1 开始连续，避免前端网格留空行
    cleaned = []
    for i, p in enumerate(periods, 1):
        cleaned.append({**p, "n": i})
    return cleaned if cleaned else copy.deepcopy(fallback)


def _clean_term_starts(raw, fallback):
    if not isinstance(raw, dict):
        return copy.deepcopy(fallback)
    out = {}
    for name, value in list(raw.items())[:60]:
        name = str(name or "").strip()[:60]
        value = str(value or "").strip()
        if not name or not value:
            continue
        try:
            datetime.date.fromisoformat(value)
        except ValueError:
            continue
        out[name] = value
    return out


def clean_profile(raw, fallback=None):
    """校验学校档案；坏字段回落，保证一定返回可用的结构。"""
    base = copy.deepcopy(fallback or default_profile())
    if not isinstance(raw, dict):
        return base

    def text(key, limit):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:limit]
        return base.get(key) or ""

    profile = {
        "id": text("id", 40) or "custom",
        "school": text("school", 60),
        "campus": (raw.get("campus").strip()[:60]
                   if isinstance(raw.get("campus"), str)
                   else (base.get("campus") or "")),
        "platform": (raw.get("platform").strip().rstrip("/")
                     if isinstance(raw.get("platform"), str)
                     else (base.get("platform") or "").rstrip("/")),
        "system": raw.get("system") if raw.get("system") in SYSTEMS else base.get("system", "qingguo"),
        "loginApp": text("loginApp", 30) or "喜鹊儿",
        "periods": _clean_periods(raw.get("periods"), base.get("periods")),
        "termStarts": _clean_term_starts(raw.get("termStarts"), base.get("termStarts")),
    }
    if profile["platform"] and not profile["platform"].lower().startswith(("http://", "https://")):
        profile["platform"] = "https://" + profile["platform"]
    if not profile["school"]:
        profile["school"] = "我的学校"
    try:
        weeks = int(raw.get("weeks", base.get("weeks", 18)))
    except (TypeError, ValueError):
        weeks = base.get("weeks", 18)
    profile["weeks"] = max(1, min(30, weeks))
    profile["id"] = re.sub(r"[^a-zA-Z0-9_-]+", "-", profile["id"])[:40] or "custom"
    return profile


def profile_to_json(profile):
    return json.dumps(profile, ensure_ascii=False, indent=2)
