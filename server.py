#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""课表记录 —— 本地网页应用（仅标准库，无第三方依赖）。

启动：python3 server.py [端口]
默认 http://127.0.0.1:8765
"""

import argparse
import base64
import datetime
import hmac
import html
import http.cookiejar
import json
import os
import random
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_NAME = "kebiao"
APP_VERSION = "1.4.1"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
# 数据目录可用环境变量 KEBIAO_DATA_DIR 指定，默认放在项目下的 data/
DATA_DIR = os.path.abspath(os.environ.get("KEBIAO_DATA_DIR") or os.path.join(BASE_DIR, "data"))
DATA_FILE = os.path.join(DATA_DIR, "courses.json")
# 可选访问密码（Basic Auth）；不设置时不做校验
ACCESS_PASSWORD = os.environ.get("KEBIAO_PASSWORD", "")

# 二维码库以 git submodule 放在 vendor/segno（上游 heuer/segno，BSD 许可）。
# 子模块目录是上游仓库根，真正的包在 vendor/segno/segno；没装子模块时
# 退回 site-packages 里 pip 安装的 segno。
sys.path.insert(0, os.path.join(BASE_DIR, "vendor", "segno"))
try:
    import segno
except Exception:  # noqa: BLE001
    segno = None

# 学校档案：平台地址、作息节次、校历起点。默认河南大学郑州校区，
# 其他学校可以在页面「设置 → 学校与作息」里改，或改 schools.py 的 PRESETS。
import schools  # noqa: E402

ACTIVE_PROFILE = schools.default_profile()
PERIODS = ACTIVE_PROFILE["periods"]
TERM_STARTS = ACTIVE_PROFILE["termStarts"]
MAX_PERIODS = schools.MAX_PERIODS
DAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
DAY_INDEX = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7,
             "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7}


def apply_profile(profile):
    """切换当前学校档案；影响后续的抓取、ICS 和默认校区。"""
    global ACTIVE_PROFILE, PERIODS, TERM_STARTS, PLATFORM
    ACTIVE_PROFILE = schools.clean_profile(profile)
    PERIODS = ACTIVE_PROFILE["periods"]
    TERM_STARTS = ACTIVE_PROFILE["termStarts"]
    PLATFORM = (ACTIVE_PROFILE.get("platform") or "").rstrip("/")
    return ACTIVE_PROFILE


def term_start_for(name):
    return (ACTIVE_PROFILE.get("termStarts") or {}).get(name)


def _monday_of_week(day):
    return day - datetime.timedelta(days=day.weekday())


def guess_semester(today=None, profile=None):
    """按当前日期给一个合理的默认学期；日期是估算，页面里可以改。"""
    profile = profile or ACTIVE_PROFILE
    today = today or datetime.date.today()
    year = today.year
    if today.month >= 8:
        name = f"{year}-{year + 1}学年第一学期"
        start = _monday_of_week(datetime.date(year, 9, 1))
    elif today.month == 1:
        name = f"{year - 1}-{year}学年第一学期"
        start = _monday_of_week(datetime.date(year - 1, 9, 1))
    else:
        name = f"{year - 1}-{year}学年第二学期"
        # 2 月最后一个周一，接近春季学期开学
        last_feb = datetime.date(year, 3, 1) - datetime.timedelta(days=1)
        start = last_feb - datetime.timedelta(days=last_feb.weekday())
    name = os.environ.get("KEBIAO_TERM_NAME") or name
    starts = profile.get("termStarts") or {}
    start_text = (os.environ.get("KEBIAO_TERM_START")
                  or starts.get(name)
                  or start.isoformat())
    try:
        datetime.date.fromisoformat(start_text)
    except ValueError:
        start_text = start.isoformat()
    return {
        "name": name,
        "start": start_text,  # 第 1 周周一；可在页面修改
        "weeks": int(profile.get("weeks") or 18),
        "note": "默认按当前月份推算，请按学校校历核对第 1 周周一。",
    }


DEFAULT_SETTINGS = {
    "school": schools.default_profile(),
    "ics": {
        "calendarName": "",      # 留空则用「学期名 课表」
        "reminderMinutes": 10,   # 0 = 不提醒
        "reminderText": "该上课了",
        "onlyConfirmed": False,
    },
}


def default_settings():
    return json.loads(json.dumps(DEFAULT_SETTINGS))


def clean_settings(raw):
    """校验设置；坏字段回落到默认值。"""
    out = default_settings()
    if not isinstance(raw, dict):
        return out
    out["school"] = schools.clean_profile(raw.get("school"), out["school"])
    ics = raw.get("ics")
    if not isinstance(ics, dict):
        return out
    name = ics.get("calendarName")
    if isinstance(name, str):
        out["ics"]["calendarName"] = name.strip()[:80]
    text = ics.get("reminderText")
    if isinstance(text, str):
        out["ics"]["reminderText"] = text.strip()[:60]
    try:
        minutes = int(ics.get("reminderMinutes", out["ics"]["reminderMinutes"]))
    except (TypeError, ValueError):
        minutes = out["ics"]["reminderMinutes"]
    out["ics"]["reminderMinutes"] = max(0, min(1440, minutes))
    out["ics"]["onlyConfirmed"] = bool(ics.get("onlyConfirmed"))
    return out


DEFAULT_STATE = {
    "semester": guess_semester(),
    "settings": default_settings(),
    "courses": [],
}


# ---------------------------------------------------------------- 数据读写

def load_state():
    os.makedirs(DATA_DIR, exist_ok=True)
    if not os.path.exists(DATA_FILE):
        save_state(DEFAULT_STATE)
        return json.loads(json.dumps(DEFAULT_STATE))
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError) as e:
        # 文件坏了也不要让服务起不来：先挪到旁边留证，再回到默认状态
        broken = DATA_FILE + ".broken-" + datetime.datetime.now().strftime("%Y%m%d%H%M%S")
        try:
            os.replace(DATA_FILE, broken)
            print(f"课表数据读取失败（{e}），已备份到 {broken}", file=sys.stderr)
        except OSError:
            pass
        save_state(DEFAULT_STATE)
        return json.loads(json.dumps(DEFAULT_STATE))
    if not isinstance(state, dict):
        state = {}
    state.setdefault("semester", dict(DEFAULT_STATE["semester"]))
    state.setdefault("courses", [])
    state["settings"] = clean_settings(state.get("settings"))
    return state


def save_state(state):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)


# ---------------------------------------------------------------- 文本解析

def parse_weeks(text):
    """'1-18周' / '第3周' / '1-18' / '4-6,8-12,14-18周' -> 周次列表。"""
    text = (text or "").strip()
    if not text:
        return [1]
    odd = "单" in text
    even = "双" in text
    weeks = set()
    has_zhou = "周" in text
    # 没有“周”但出现“节”时，数字范围是节次，不能当周次
    allow_bare = has_zhou or "节" not in text
    for part in re.split(r"[,，、;；/]+", text):
        if not part.strip():
            continue
        if allow_bare:
            for m in re.finditer(r"(\d{1,2})\s*[-~—至]\s*(\d{1,2})", part):
                if has_zhou and part[m.end():m.end() + 1] == "节":
                    continue  # “第3-4节”是节次，不是周次
                a, b = int(m.group(1)), int(m.group(2))
                if 1 <= a <= 30 and 1 <= b <= 30 and a <= b:
                    weeks.update(range(a, b + 1))
        for n in re.findall(r"(?:第\s*)?(\d{1,2})\s*周", part):
            n = int(n)
            if 1 <= n <= 30:
                weeks.add(n)
    if not weeks and allow_bare:
        # 只有“4”这种裸数字（课表网格常见）也按单周处理
        for n in re.findall(r"\d{1,2}", text):
            n = int(n)
            if 1 <= n <= 30:
                weeks.add(n)
    if not weeks:
        return [1]
    weeks = sorted(weeks)
    if odd:
        weeks = [w for w in weeks if w % 2 == 1]
    if even:
        weeks = [w for w in weeks if w % 2 == 0]
    return weeks or [1]


def parse_day(text):
    m = re.search(r"(?:星期|周)\s*(?:[（(][^）)]*[）)])?\s*([一二三四五六日天1-7])", text)
    if m:
        return DAY_INDEX.get(m.group(1), 1)
    return None


def parse_periods(text):
    """返回 (from, to)，识别 第3-4节 / 3~4节 / 第5节。"""
    m = re.search(r"(?:第\s*)?(\d{1,2})\s*[-~—至]\s*(\d{1,2})\s*节", text)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        return (min(a, b), max(a, b))
    m = re.search(r"(?:第\s*)?(\d{1,2})\s*节", text)
    if m:
        n = int(m.group(1))
        return (n, n)
    return None


def parse_time_cell(text):
    """把一个“上课时间”单元格拆成若干 {day, from, to, weeks}。

    支持 '1-18周 一(7-8节)'、'星期一第3-4节{1-18周}'、'周三 5-6节 1-16周'、
    '1-18周 一(1-2节)/三(5-6节)'，多个时间段可用 '/'、'；'、换行分隔。
    """
    text = (text or "").replace("\u00a0", " ").strip()
    if not text:
        return []
    default_weeks = parse_weeks(text)
    parts = [p for p in re.split(r"[/;\n]+", text) if p.strip()]
    slots = []
    for part in parts:
        day = parse_day(part)
        if day is None:
            # 省略“周/星期”的写法：三(5-6节)
            m = re.match(r"^\s*([一二三四五六日天])\s*(?:[（(]|\d)", part)
            if m:
                day = DAY_INDEX.get(m.group(1))
        per = parse_periods(part)
        weeks = parse_weeks(part) if re.search(r"周|单|双", part) else list(default_weeks)
        if day and per:
            slots.append({"day": day, "from": per[0], "to": per[1], "weeks": weeks})
    if not slots:
        # 整格只有星期和节次，周次另列的情况
        day = parse_day(text)
        per = parse_periods(text)
        if day and per:
            slots.append({"day": day, "from": per[0], "to": per[1], "weeks": default_weeks})
    return slots


HEADER_KEYS = [
    ("name", ["课程名称", "课程名", "名称"]),
    ("code", ["课程编号", "课程号", "课程代码", "课程编码"]),
    ("teacher", ["任课教师", "教师", "授课教师", "老师"]),
    ("location", ["上课地点", "地点", "教室", "上课教室"]),
    ("time", ["上课时间", "时间", "节次", "上课节次"]),
    ("credit", ["学分"]),
    ("type", ["课程性质", "性质", "课程类型", "类型"]),
    ("classno", ["教学班", "上课班", "班级", "班号"]),
    ("campus", ["校区", "开课校区"]),
]


def map_headers(headers):
    idx = {}
    for field, keys in HEADER_KEYS:
        for i, h in enumerate(headers):
            h = (h or "").strip()
            if any(k in h for k in keys):
                idx[field] = i
                break
    return idx


def rows_to_courses(rows):
    if not rows:
        return []
    # 找表头行：包含“课程”或“名称”或“教师”
    header_row = None
    for i, row in enumerate(rows[:5]):
        joined = "".join(row)
        if ("课程" in joined or "名称" in joined) and ("教师" in joined or "时间" in joined or "地点" in joined or "学分" in joined):
            header_row = i
            break
    if header_row is None:
        return []
    headers = rows[header_row]
    idx = map_headers(headers)
    if "name" not in idx:
        return []
    courses = []
    for row in rows[header_row + 1:]:
        def cell(field, row=row):
            i = idx.get(field)
            if i is None or i >= len(row):
                return ""
            return (row[i] or "").strip()

        name = cell("name")
        if not name or name in ("合计", "小计") or name.startswith("备注"):
            continue
        time_text = cell("time")
        slots = parse_time_cell(time_text)
        courses.append({
            "id": uuid.uuid4().hex[:12],
            "name": name,
            "code": cell("code"),
            "teacher": cell("teacher"),
            "location": cell("location"),
            "credit": cell("credit"),
            "type": cell("type"),
            "classno": cell("classno"),
            "campus": cell("campus") or ACTIVE_PROFILE.get("campus") or "",
            "weeksText": time_text,
            "slots": slots,
            "status": "pending",  # 抽签阶段：导入一律先标记“待选”
            "note": "",
        })
    return courses


class TableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self._stack = []
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._stack.append([])
        elif tag == "tr" and self._stack:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = {"text": [], "colspan": 1}
            for k, v in attrs:
                if k == "colspan":
                    try:
                        self._cell["colspan"] = max(1, int(v))
                    except (TypeError, ValueError):
                        pass
        elif tag == "br" and self._cell is not None:
            self._cell["text"].append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            text = re.sub(r"\s+", " ", "".join(self._cell["text"])).strip()
            for _ in range(self._cell["colspan"]):
                self._row.append(text)
            self._cell = None
        elif tag == "tr" and self._row is not None and self._stack:
            if any(c.strip() for c in self._row):
                self._stack[-1].append(self._row)
            self._row = None
        elif tag == "table" and self._stack:
            self.tables.append(self._stack.pop())

    def handle_data(self, data):
        if self._cell is not None:
            self._cell["text"].append(data)


def parse_html_tables(html):
    p = TableParser()
    p.feed(html)
    courses = []
    for table in p.tables:
        courses.extend(rows_to_courses(table))
    return courses


def parse_tsv(text):
    lines = [ln for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if ln.strip()]
    rows = []
    for ln in lines:
        if "\t" in ln:
            rows.append([c.strip() for c in ln.split("\t")])
        else:
            # 没有制表符时按 2 个以上空格切分
            rows.append([c.strip() for c in re.split(r"\s{2,}", ln)])
    return rows_to_courses(rows)


def parse_any(text):
    text = (text or "").strip()
    if not text:
        return []
    if text.lstrip().startswith("<"):
        return parse_html_tables(text)
    return parse_tsv(text) or parse_html_tables(text)


# ---------------------------------------------------------------- 教务平台抓取

PLATFORM = (ACTIVE_PROFILE.get("platform") or "").rstrip("/")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
CANDIDATE_PATHS = [
    "/student/xsxk/xsxk.jsp",
    "/student/xsxk/xsxk.action",
    "/student/xsxk/xsxk_index.jsp",
    "/student/xsxk/xsxk_view.jsp",
    "/student/xsxk/xsxkList.action",
    "/student/xsxk/xsxk.kcxx.jsp",
    "/student/xskbcx/xskbcx.jsp",
    "/student/xskbcx/xskbcx.action",
    "/student/kbcx/xskbcx.jsp",
    "/student/kbcx/xskbcx.action",
    "/student/kbcx/kbcx.jsp",
    "/xsxk/xsxk.jsp",
    "/xsxk/xsxk_view.jsp",
    "/xsxk/xsxk_index.jsp",
    "/kbcx/xskbcx.jsp",
]

# 扫码登录会话（内存 + 本地 cookie 文件；服务重启后会尝试恢复）
QR_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUV"
QR_TICKETS = {}
LOGIN = {"platform": None, "username": None, "at": 0.0}
SESSION_FILE = os.path.join(DATA_DIR, "session.lwp")
SESSION_META = os.path.join(DATA_DIR, "session.json")


class Platform:
    """带 cookie 的教务平台客户端。"""

    def __init__(self, load=False):
        self.jar = http.cookiejar.LWPCookieJar(SESSION_FILE)
        if load and os.path.exists(SESSION_FILE):
            try:
                self.jar.load(ignore_discard=True, ignore_expires=True)
            except Exception:  # noqa: BLE001
                pass
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.op.addheaders = [
            ("User-Agent", UA),
            ("Referer", PLATFORM + "/cas/login.action"),
        ]

    def _open(self, path, data=None, timeout=20, referer=None):
        url = path if path.startswith("http") else PLATFORM + path
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request(url, data=body)
        if referer:
            req.add_header("Referer", referer)
        with self.op.open(req, timeout=timeout) as resp:
            return resp.read()

    def post(self, path, data, timeout=20, referer=None):
        return self._open(path, data, timeout, referer)

    def get(self, path, timeout=20, referer=None):
        return self._open(path, None, timeout, referer)

    def cookie_string(self):
        return "; ".join(f"{c.name}={c.value}" for c in self.jar)

    def save(self):
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            self.jar.save(ignore_discard=True, ignore_expires=True)
        except Exception:  # noqa: BLE001
            pass


def load_saved_login():
    if not (os.path.exists(SESSION_FILE) and os.path.exists(SESSION_META)):
        return
    try:
        with open(SESSION_META, "r", encoding="utf-8") as f:
            meta = json.load(f)
        p = Platform(load=True)
        if not len(p.jar):
            return
        LOGIN.update({"platform": p, "username": meta.get("username"), "at": meta.get("at", 0.0)})
    except Exception:  # noqa: BLE001
        pass


def save_login(platform, username):
    platform.save()
    try:
        with open(SESSION_META, "w", encoding="utf-8") as f:
            json.dump({"username": username, "at": time.time()}, f, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        pass


def clear_login():
    LOGIN.update({"platform": None, "username": None, "at": 0.0})
    for f in (SESSION_FILE, SESSION_META):
        try:
            os.remove(f)
        except OSError:
            pass


def qr_new():
    if segno is None:
        raise ValueError(
            "二维码库缺失：请用 git clone --recurse-submodules 克隆，"
            "或运行 git submodule update --init；也可以 pip install segno"
        )
    token = "smdljwxt" + "".join(random.choice(QR_CHARS) for _ in range(16))
    now = time.time()
    # 清理过期票据
    for k in [k for k, v in QR_TICKETS.items() if now - v["created"] > 900]:
        QR_TICKETS.pop(k, None)
    QR_TICKETS[token] = {"platform": Platform(), "created": now}
    svg = segno.make(token, error="m").svg_inline(scale=5, border=2)
    return {"token": token, "svg": svg, "expiresIn": 300}


def qr_status(token):
    ticket = QR_TICKETS.get(token)
    if not ticket:
        return {"status": "expired"}
    if time.time() - ticket["created"] > 900:
        QR_TICKETS.pop(token, None)
        return {"status": "expired"}
    p = ticket["platform"]
    try:
        raw = p.post("/frame/LoginBar.jsp", {"operate": "query", "qrCode": token}, timeout=15)
        scanned_user = raw.decode("gbk", "ignore").strip()
    except Exception:  # noqa: BLE001
        return {"status": "waiting"}
    if not scanned_user:
        return {"status": "waiting"}
    # 已扫码：用二维码 token 作为密码换取登录态（喜鹊儿扫码登录流程）
    try:
        resp = p.post("/cas/logon.action", {
            "username": scanned_user,
            "password": token,
            "loginmethod": "xiqueer",
        }, timeout=20)
        data = json.loads(resp.decode("gbk", "ignore"))
    except Exception as e:  # noqa: BLE001
        return {"status": "error", "message": f"登录请求失败：{type(e).__name__}"}
    if str(data.get("status")) == "200":
        # 跟随登录返回的落地页，让服务端补全 cookie（route 等）
        landing = (data.get("result") or "").strip()
        if landing:
            try:
                p.get(landing)
            except Exception:  # noqa: BLE001
                pass
        LOGIN.update({"platform": p, "username": scanned_user, "at": time.time()})
        save_login(p, scanned_user)
        threading.Thread(target=snapshot_platform, args=(p,), daemon=True).start()
        QR_TICKETS.pop(token, None)
        return {"status": "ok", "username": scanned_user}
    return {"status": "error", "message": data.get("message") or "扫码登录失败"}


def session_cookie():
    return LOGIN["platform"].cookie_string() if LOGIN["platform"] else ""


def decode_bytes(raw):
    for enc in ("utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("gbk", "ignore")


def discover_menu_links(platform):
    """登录后从青果菜单里找出选课 / 课表相关页面。"""
    _, items, _ = menu_items(platform)
    out = []
    keys = ("选课", "课表", "xsxk", "kbcx", "xskbcx", "xkkc")
    for it in items:
        link = it.get("linkfile", "").strip()
        if not link or link == "#":
            continue
        hay = (it.get("menuname", "") + " " + link).lower()
        if any(k in hay for k in keys) and link not in out:
            out.append(link)
    return out


def xml_tag(block, tag):
    m = re.search(r"<%s>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</%s>" % (tag, tag), block, re.S)
    return m.group(1).strip() if m else ""


def menu_items(platform):
    try:
        raw = platform.post("/taglib/PopMenuServlet.jsp",
                            {"menucode": "rongrong", "menutype": "init"}, timeout=15)
    except Exception as e:  # noqa: BLE001
        return "", [], f"{type(e).__name__}"
    txt = decode_bytes(raw)
    items = []
    for block in re.findall(r"<info>(.*?)</info>", txt, re.S):
        item = {tag: xml_tag(block, tag) for tag in
                ("menucode", "menuname", "linkfile", "parentid", "appid")}
        if any(item.values()):
            items.append(item)
    return txt, items, ""


def classpath_links(platform):
    """学生模块的 classPath.xml 里通常列着各业务页地址。"""
    try:
        txt = decode_bytes(platform.get("/student/data/classPath.xml", timeout=10))
    except Exception:  # noqa: BLE001
        return []
    if "凭证已失效" in txt:
        return []
    out = []
    for tag, val in re.findall(r"<([A-Za-z0-9_]+)>\s*([^<]+?)\s*</\1>", txt):
        v = val.strip()
        if not v.startswith(("..", "/")):
            continue
        if re.search(r"(xsxk|kbcx|xskbcx|xkkc)", (tag + v).lower()) and v not in out:
            out.append(v)
    return out


def dump_debug(name, text):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(os.path.join(DATA_DIR, name), "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass


def snapshot_platform(platform):
    """登录后把菜单和 classPath 存到 data/，方便排查抓取入口。"""
    try:
        txt, _, _ = menu_items(platform)
        dump_debug("debug_menu.xml", txt)
        cp = decode_bytes(platform.get("/student/data/classPath.xml", timeout=10))
        dump_debug("debug_classpath.xml", cp)
    except Exception:  # noqa: BLE001
        pass


def normalize_url(link):
    link = (link or "").strip()
    if link.startswith("http"):
        return link
    while link.startswith("../"):
        link = link[3:]
    return PLATFORM + "/" + link.lstrip("/")


def http_get(url, cookie, timeout=25):
    req = urllib.request.Request(url)
    req.add_header("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36")
    req.add_header("Accept", "text/html,application/xhtml+xml")
    if cookie:
        req.add_header("Cookie", cookie)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    for enc in ("utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("gbk", "ignore")


# 青果课表里的时间写法：4-18周 二[12-13] 九章南B座301(120)
SLOT_RE = re.compile(
    r"([一二三四五六日天])\s*(?:\[\s*(\d{1,2})\s*[-~—至]\s*(\d{1,2})\s*\]"
    r"|第?\s*(\d{1,2})\s*[-~—至]\s*(\d{1,2})\s*节)"
)


def cell_text(cell):
    txt = re.sub(r"<[^>]+>", " ", cell or "")
    txt = html.unescape(txt).replace("\u2002", " ").replace("\xa0", " ")
    return re.sub(r"\s+", " ", txt).strip()


def format_weeks(weeks):
    weeks = sorted({int(w) for w in weeks if 1 <= int(w) <= 30})
    if not weeks:
        return ""
    out = []
    start = prev = weeks[0]
    for w in weeks[1:]:
        if w == prev + 1:
            prev = w
            continue
        out.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = w
    out.append(str(start) if start == prev else f"{start}-{prev}")
    return ",".join(out) + "周"


def clean_teacher(raw):
    raw = (raw or "").replace("\u2002", " ").replace("\xa0", " ")
    names = []
    for part in re.split(r"[\s、,，]+", raw):
        part = re.sub(r"^\[\d+\]\s*", "", part).strip()
        if part and part not in names:
            names.append(part)
    return "、".join(names)


def clean_location(raw):
    """去掉教室后面的人数，如“友兰南C座305(60)” → “友兰南C座305”。"""
    text = re.sub(r"\s+", " ", (raw or "").replace("\u2002", " ")).strip()
    return re.sub(r"[(（]\d+[)）]\s*$", "", text).strip()


def map_course_status(text):
    t = re.sub(r"\s+", "", text or "")
    if not t:
        return "pending"
    if "退" in t:
        return "dropped"
    if "未选中" in t:
        return "missed"
    if any(k in t for k in ("待抽", "抽签", "未选", "待定", "预选", "申请")):
        return "pending"
    if any(k in t for k in ("选中", "已选", "正选")):
        return "confirmed"
    return "pending"


def _looks_like_room(text):
    """判断一段文字像不像教室，避免把下一个“星期”当成教室。"""
    t = clean_location(text or "")
    return bool(t) and bool(re.search(r"[楼座室馆场区房厅]|\d", t))


def parse_time_place(text):
    """把“4-6,8-12,14-18周 六[6-8] 友兰南B座204(120)”拆成节次和教室。"""
    slots = []
    weeks_all = set()
    parts = [p for p in re.split(r"[;；]", text or "") if p.strip()]
    for part in parts:
        part = part.strip()
        matches = list(SLOT_RE.finditer(part))
        if not matches:
            if "周" in part:
                weeks_all.update(parse_weeks(part))
            continue
        tail_room = part[matches[-1].end():].strip(" ，,;；、")
        tail_room = tail_room if _looks_like_room(tail_room) else ""
        carried = None
        for i, m in enumerate(matches):
            prefix = part[0 if i == 0 else matches[i - 1].end():m.start()]
            weeks = parse_weeks(prefix) if "周" in prefix else (carried or [])
            if weeks:
                carried = weeks
            if not weeks:
                continue
            nxt = matches[i + 1].start() if i + 1 < len(matches) else len(part)
            between = part[m.end():nxt].strip(" ，,;；、")
            day = DAY_INDEX.get(m.group(1))
            p_from = int(m.group(2) or m.group(4))
            p_to = int(m.group(3) or m.group(5))
            if not day or not (1 <= p_from <= MAX_PERIODS and 1 <= p_to <= MAX_PERIODS):
                continue
            room = between if _looks_like_room(between) else tail_room
            slots.append({
                "day": day, "from": min(p_from, p_to), "to": max(p_from, p_to),
                "weeks": sorted(set(weeks)), "room": clean_location(room),
            })
            weeks_all.update(weeks)
    return slots, sorted(weeks_all)


def _header_index(header, *aliases):
    for i, cell in enumerate(header):
        compact = re.sub(r"\s+", "", cell)
        if any(a in compact for a in aliases):
            return i
    return None


def parse_report_courses(html):
    """解析青果“学生个人课表”表格（二维表 / 入学以来正选结果）。"""
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html or "", re.S | re.I)
    header = None
    cols = {}
    courses = []
    for row in rows:
        cells = [cell_text(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)]
        if not cells:
            continue
        if header is None:
            joined = re.sub(r"\s+", "", "".join(cells))
            if "课程" in joined and ("上课时间" in joined or "选课状态" in joined):
                header = cells
                cols = {
                    "name": _header_index(cells, "课程"),
                    "teacher": _header_index(cells, "任课教师", "教师"),
                    "status": _header_index(cells, "选课状态", "选课 状态"),
                    "time": _header_index(cells, "上课时间", "时间地点"),
                    "credit": _header_index(cells, "学分"),
                    "type": _header_index(cells, "课程类别", "课程性质"),
                    "classno": _header_index(cells, "上课班级代码", "上课班级"),
                    "note": _header_index(cells, "备注"),
                }
            continue
        name_i = cols.get("name")
        if name_i is None or name_i >= len(cells):
            continue
        raw_name = cells[name_i]
        m = re.match(r"^\s*\[([^\]]+)\]\s*(.+?)\s*$", raw_name)
        if not m:
            continue  # 跳过“已选/免听”等汇总行
        code, name = m.group(1).strip(), m.group(2).strip()
        if not name:
            continue

        def pick(key, cols=cols, cells=cells):
            i = cols.get(key)
            return cells[i] if i is not None and i < len(cells) else ""

        time_text = pick("time")
        slots, weeks = parse_time_place(time_text)
        rooms = []
        for s in slots:
            room = clean_location(s.pop("room", ""))
            if room:
                s["location"] = room
                if room not in rooms:
                    rooms.append(room)
        courses.append({
            "name": name,
            "code": code,
            "teacher": clean_teacher(pick("teacher")),
            "location": clean_location(" / ".join(rooms)),
            "credit": pick("credit"),
            "type": pick("type"),
            "classno": pick("classno"),
            "status": map_course_status(pick("status")),
            "weeksText": format_weeks(weeks) or (time_text if not slots else ""),
            "note": pick("note"),
            "slots": slots,
        })
    return courses


def parse_grid_courses(html):
    """兜底解析青果“个人课表”网格（课程名/教师/周次[节次]/教室）。"""
    m = re.search(r"<table[^>]*id=['\"]mytable['\"].*?</table>", html or "", re.S | re.I)
    if not m:
        return []
    grouped = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(0), re.S | re.I):
        cells = re.findall(r"<td[^>]*class=['\"]td['\"][^>]*>(.*?)</td>", row, re.S | re.I)
        for day, cell in enumerate(cells, 1):
            for div in re.findall(r"<div[^>]*>(.*?)</div>", cell, re.S | re.I):
                inner = re.sub(r"</?font[^>]*>", "", div)
                lines = [cell_text(x) for x in re.split(r"<br\s*/?>", inner, flags=re.I)]
                lines = [x for x in lines if x]
                if len(lines) < 3:
                    continue
                name, teacher, weekper = lines[0], lines[1], lines[2]
                room = clean_location(lines[3]) if len(lines) > 3 else ""
                wm = re.match(r"^(.*?)\s*\[\s*(\d{1,2})\s*[-~—至]\s*(\d{1,2})\s*\]\s*$", weekper)
                if not wm:
                    continue
                weeks = parse_weeks(wm.group(1))
                p_from, p_to = int(wm.group(2)), int(wm.group(3))
                if not (1 <= p_from <= MAX_PERIODS and 1 <= p_to <= MAX_PERIODS):
                    continue
                key = (name, teacher)
                item = grouped.setdefault(key, {
                    "name": name, "code": "", "teacher": teacher, "location": "",
                    "credit": "", "type": "", "classno": "", "status": "pending",
                    "weeksText": "", "note": "", "slots": [], "_weeks": set(), "_rooms": [],
                })
                item["slots"].append({
                    "day": day, "from": min(p_from, p_to), "to": max(p_from, p_to),
                    "weeks": sorted(set(weeks)),
                    **({"location": clean_location(room)} if room else {}),
                })
                item["_weeks"].update(weeks)
                if room and room not in item["_rooms"]:
                    item["_rooms"].append(room)
    courses = []
    for item in grouped.values():
        item["weeksText"] = format_weeks(item.pop("_weeks"))
        item["location"] = clean_location(" / ".join(item.pop("_rooms")))
        courses.append(item)
    return courses


def check_platform_page(text):
    """识别教务的登录失效 / 限流提示。"""
    if "凭证已失效" in text or "重新登录" in text:
        raise ValueError("登录态已失效。请重新扫码登录，或改用「粘贴表格」导入。")
    if "请求太过频繁" in text or "无效的访问请求" in text:
        raise ValueError("教务提示「请求太过频繁」，请等 1 分钟再点抓取。")
    return text


def platform_term(platform):
    """当前学年学期（青果 showYearTerm 接口）。"""
    raw = platform.get("/jw/common/showYearTerm.action", timeout=15)
    text = check_platform_page(decode_bytes(raw))
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise ValueError(
            f"教务平台没有返回学期信息（{len(text)} 字节），请稍后重试或改用「粘贴表格」导入。"
        ) from None
    xn = str(data.get("xn") or "").strip()
    xq = str(data.get("xqM", data.get("xq", "0"))).strip()
    xq_name = str(data.get("xqName") or "").strip()
    if not xq_name:
        xq_name = {"0": "第一学期", "1": "第二学期", "2": "第三学期"}.get(xq, f"第{xq}学期")
    name = f"{xn}-{int(xn) + 1}学年{xq_name}" if xn.isdigit() else xq_name
    return {"xn": xn, "xq": xq, "name": name, "start": term_start_for(name)}


def _parse_minute(text):
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.datetime.strptime(str(text or ""), fmt)
        except (TypeError, ValueError):
            continue
    return None


def _selection_window_near(qssj, jssj, days=14):
    """选课窗口是否在最近一段时间内。

    两轮选课之间 getWsxkTimeRange 会返回 status=400，但 result 里仍带着下一轮
    的学期和参数；只有窗口临近时才用它，避免学期中间误读很久以后的选课学期。
    """
    start = _parse_minute(qssj)
    end = _parse_minute(jssj)
    if not start or not end:
        return False
    now = datetime.datetime.now()
    return start - datetime.timedelta(days=days) <= now <= end + datetime.timedelta(days=days)


def platform_selection_term(platform):
    """正在选课（或刚结束选课）的学年学期（青果 getWsxkTimeRange）。

    教务的 showYearTerm 返回的是“当前教学学期”，正选选课可能针对下一学期，
    两者不一定相同。两轮之间 status 会是 400，但 result 仍带着下一轮信息，
    窗口临近时也采用，方便在第一轮出结果后查看已选课程。
    """
    try:
        raw = platform.get("/jw/common/getWsxkTimeRange.action?xktype=2", timeout=15)
    except Exception:  # noqa: BLE001
        return None
    text = check_platform_page(decode_bytes(raw))
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    try:
        result = json.loads(data.get("result") or "{}")
    except json.JSONDecodeError:
        return None
    xn = str(result.get("xn") or "").strip()
    xq = str(result.get("xqM") or "").strip()
    if not xn or not xq:
        return None
    active = str(data.get("status")) == "200"
    qssj = str(result.get("qssj") or "").strip()
    jssj = str(result.get("jssj") or "").strip()
    if not active and not _selection_window_near(qssj, jssj):
        return None
    name = str(result.get("xnxqDesc") or "").strip()
    if not name:
        xq_name = str(result.get("xqName") or "").strip()
        name = f"{xn}-{int(xn) + 1}学年{xq_name}" if xn.isdigit() and xq_name else xq_name
    notice = re.sub(r"<[^>]+>", "", str(result.get("zysx") or "")).strip()
    return {
        "xn": xn,
        "xq": xq,
        "name": name,
        "start": term_start_for(name),
        "selection": True,
        "active": active,
        "round": str(result.get("lcmc") or "").strip(),
        "notice": notice,
        "window": f"{qssj} ~ {jssj}".strip(" ~"),
        "lcid": str(result.get("lcid") or ""),
        # 教务内部的账号编号（不是学号），DataTable 用它过滤
        "xh": str(result.get("xh") or ""),
        "nj": str(result.get("nj") or ""),
        "zydm": str(result.get("zydm") or ""),
        "yxbdm": str(result.get("yxbdm") or ""),
        "kxkc": str(result.get("kxkc") or "0"),
        "xxkckzfs": str(result.get("xxkckzfs") or ""),
    }


def parse_selection_rows(html):
    """解析青果选课结果表格（taglib/DataTable.jsp?tableId=2568）的行。"""
    courses = []
    for tr in re.findall(r"<tr[^>]*\bid=['\"]tr\d+['\"][^>]*>(.*?)</tr>", html or "", re.S | re.I):
        def cell(name, tr=tr):
            m = re.search(r"<td[^>]*\bname=['\"]%s['\"][^>]*>(.*?)</td>" % re.escape(name),
                          tr, re.S | re.I)
            return cell_text(m.group(1)) if m else ""

        status_text = cell("xk_status")
        raw_name = cell("kc")
        # 有些已选课程选课状态为空，但操作列是“查看 | 退选”
        if not status_text and "退选" in cell("operation"):
            status_text = "已选"
        if not status_text or not raw_name:
            continue  # 操作列只有“选择”的行 = 还没选的课
        m = re.match(r"^\s*\[([^\]]+)\]\s*(.+?)\s*$", raw_name)
        if not m:
            continue
        code, name = m.group(1).strip(), m.group(2).strip()
        class_name = cell("skbjmc")
        note = " / ".join(x for x in (class_name, f"选课状态：{status_text}") if x)
        courses.append({
            "name": name,
            "code": code,
            "teacher": clean_teacher(cell("rkjs")),
            "location": "",
            "credit": cell("xf"),
            "type": cell("lb"),
            # 上课班级代码，形如 003413-037，选课/退选接口要用
            "classno": cell("skbjdm"),
            "status": map_course_status(status_text),
            "weeksText": "",
            "note": note,
            "slots": [],
        })
    return courses


SELECTION_RANGES = (
    ("zxbnj", "主修(本年级/专业)"),
    ("zxfjjx", "主修(分级教学)"),
    ("zxggrx", "主修(公共任选)"),
    ("zxknj", "主修(跨年级/专业)"),
    ("tspyxszy", "拓展培养(本年级/专业)"),
    ("tspyggrx", "拓展培养(公共任选)"),
    ("fx", "辅修"),
)


def fetch_selection_list(platform, term, username="", kcfw="zxbnj"):
    """用「选课(按开课计划)」列表拿到某个课程范围里已选的课程（没有上课时间）。"""
    # DataTable 的 xh 要教务内部账号编号，不能用登录学号
    xh = (term.get("xh") or username or LOGIN.get("username") or "").strip()
    fields = {
        "xktype": "2",
        "xh": xh,
        "xn": term["xn"],
        "xq": term["xq"],
        "nj": term.get("nj") or "",
        "zydm": term.get("zydm") or "",
        "yxbdm": term.get("yxbdm") or "",
        "_kcfw": kcfw,
        "items": "",
        "is_xjls": "0",
        "sfbd": "0",
        "lcid": term.get("lcid") or "",
        "djs": "",
        "kxkc": term.get("kxkc") or "0",
        "xxkckzfs": term.get("xxkckzfs") or "",
        "yxkzyfxxk": "0",
        "yxsjct": "0",
        "initQry": "0",
        "xfsx": "",
        "mssx": "",
        "hidkcmc": "",
        "btnFilter": "类别过滤",
        "btnSubmit": "提交",
        "kcfw": kcfw,
        "njzy": "",
        "lbgl": "",
        "kcsx": "",
        "kcmc": "",
        # 不勾“限未选满的课程”，已选满的课也要能读到
        "xwxmkc": "",
    }
    raw = platform.post("/taglib/DataTable.jsp?tableId=2568&fre=1", fields, timeout=35)
    return parse_selection_rows(check_platform_page(decode_bytes(raw)))


def fetch_selection_stats(platform, term):
    """教务统计的本学期已选门数/学分，用来检查是否还有课程没抓到。"""
    try:
        raw = platform.post(
            "/jw/common/getSelectLessonScoreKcsInfo.action",
            {"xn": term.get("xn") or "", "xq_m": term.get("xq") or "",
             "xh": term.get("xh") or ""},
            timeout=15)
        outer = json.loads(decode_bytes(raw))
        inner = json.loads(outer.get("result") or "{}")
        return {
            "count": int(float(inner.get("yxms") or 0)),
            "credits": float(inner.get("yxxf") or 0),
        }
    except Exception:  # noqa: BLE001
        return {}


def fetch_selection_lists(platform, term, username="", pace=0.3):
    """遍历所有课程范围，合并已选课程。

    公共任选、分级教学等课程不在默认的“本年级/专业”范围里，只查一个范围会漏课。
    返回 (课程, 有结果的范围名称)。
    """
    courses, seen, used = [], set(), []
    for key, label in SELECTION_RANGES:
        try:
            part = fetch_selection_list(platform, term, username, key)
        except ValueError:
            raise
        except Exception:  # noqa: BLE001
            part = []
        for course in part:
            ck = course_key(course)
            if ck in seen:
                continue
            seen.add(ck)
            courses.append(course)
        if part:
            used.append(label)
        time.sleep(pace)
    return courses, used


def parse_selection_grid(text):
    """解析选课二维课表（wsxk.zx.bykb.jsp），拿到所有已选课程的上课时间。

    页面每个格子是 `<div id="k<星期><行>">`，格子里的 `1-18[1-2]` 表示
    1-18 周、第 1-2 节；同一门课可能出现多个格子。
    """
    grid = []
    by_key = {}
    cell_re = re.compile(
        r"<div[^>]*class=['\"]div_nokb['\"][^>]*id=['\"]k(\d)(\d+)['\"][^>]*>\s*"
        r"<span class=['\"]xkinfo['\"]>(.*?)</span>", re.S | re.I)
    block_re = re.compile(r"<div[^>]*>(.*?)</div>", re.S | re.I)
    spec_re = re.compile(
        r"^([\d,，\-]+)\s*\[\s*(\d{1,2})\s*(?:[-~—]\s*(\d{1,2}))?\s*\]"
        r"\s*(?:[(（]([单双])[)）])?")
    for cell in cell_re.finditer(text or ""):
        day = int(cell.group(1))
        if not 1 <= day <= 7:
            continue
        for block in block_re.findall(cell.group(3)):
            parts = [cell_text(p) for p in re.split(r"<br\s*/?>", block, flags=re.I)]
            if len(parts) < 3 or not parts[0]:
                continue
            name, teacher, spec = parts[0], clean_teacher(parts[1]), parts[2]
            match = spec_re.match(spec)
            if not match:
                continue
            weeks = parse_weeks(match.group(1) + "周" + (match.group(4) or ""))
            p_from = int(match.group(2))
            p_to = int(match.group(3) or p_from)
            place = clean_location(parts[3]) if len(parts) > 3 else ""
            key = (name, teacher)
            item = by_key.get(key)
            if item is None:
                item = {"name": name, "teacher": teacher, "slots": [], "location": "",
                        "_rooms": []}
                by_key[key] = item
                grid.append(item)
            slot = {"day": day, "from": p_from, "to": p_to, "weeks": weeks}
            if place:
                slot["location"] = place
            if slot not in item["slots"]:
                item["slots"].append(slot)
            if place and place not in item["_rooms"]:
                item["_rooms"].append(place)
    for item in grid:
        rooms = item.pop("_rooms")
        if rooms:
            item["location"] = " / ".join(rooms)
    return grid


def fetch_selection_grid(platform, term):
    """选课阶段的二维课表，一次请求就能拿到全部已选课程的时间/地点。"""
    xh = (term.get("xh") or LOGIN.get("username") or "").strip()
    query = urllib.parse.urlencode({
        "xn": term.get("xn") or "",
        "xq": term.get("xq") or "",
        "xh": xh,
    })
    raw = platform.get(
        "/student/wsxk.zx.bykb.jsp?" + query, timeout=30,
        referer=PLATFORM + "/student/wsxk.zx.html")
    text = check_platform_page(decode_bytes(raw))
    if "统一认证登录" in text or 'id="username"' in text:
        raise ValueError("登录态已失效。请重新扫码登录，或改用「粘贴表格」导入。")
    return parse_selection_grid(text)


def apply_selection_grid(courses, grid):
    """把二维课表里的时间/地点按课程名合并进选课结果列表。"""
    for course in courses:
        entries = [item for item in grid if item["name"] == course["name"]]
        if not entries:
            continue
        same_teacher = [item for item in entries if item["teacher"] == course["teacher"]]
        chosen = same_teacher or entries
        slots, places = [], []
        for item in chosen:
            for slot in item["slots"]:
                if slot not in slots:
                    slots.append(slot)
            if item["location"] and item["location"] not in places:
                places.append(item["location"])
        if slots:
            course["slots"] = slots
            course["weeksText"] = format_weeks(
                {week for slot in slots for week in slot["weeks"]})
        if places:
            course["location"] = " / ".join(places)
    return courses


def _teacher_set(text):
    return {x for x in re.split(r"[、,，/\s]+", text or "") if x}


def _merge_teacher(old, new):
    names = []
    for part in (old, new):
        for name in re.split(r"[、,，/\s]+", part or ""):
            if name and name not in names:
                names.append(name)
    return "、".join(names)


GENERIC_TYPES = {"初修", "重修", "补修", "免修", "必修", "选修"}


def _is_generic_type(value):
    text = (value or "").strip()
    return not text or text in GENERIC_TYPES


def _same_course(a, b):
    """同一门课：名称 + 课程代码优先；没有代码时才看教师。"""
    a_name = (a.get("name") or "").strip()
    b_name = (b.get("name") or "").strip()
    if not a_name or a_name != b_name:
        return False
    a_code = (a.get("code") or "").strip()
    b_code = (b.get("code") or "").strip()
    if a_code and b_code:
        return a_code == b_code
    a_teacher = (a.get("teacher") or "").strip()
    b_teacher = (b.get("teacher") or "").strip()
    return (not a_teacher or not b_teacher or a_teacher == b_teacher
            or bool(_teacher_set(a_teacher) & _teacher_set(b_teacher)))


def _merge_course_fields(target, incoming, authoritative=False):
    """把 incoming 的信息补进 target；authoritative 时新数据覆盖旧时间。"""
    if incoming.get("status") == "confirmed":
        old_classno = (target.get("classno") or "").strip()
        new_classno = (incoming.get("classno") or "").strip()
        if authoritative and (target.get("status") != "confirmed"
                              or (old_classno and new_classno
                                  and old_classno != new_classno)):
            # 从“待选/未选中”变成“已选中”，或同一门课换了教学班：
            # 整条按教务的新记录走，避免旧教师、旧时间和旧教室残留。
            for field in ("teacher", "location", "credit", "type", "classno",
                          "campus", "weeksText", "note"):
                if incoming.get(field) not in (None, "", []):
                    target[field] = incoming[field]
                elif field in ("teacher", "location") and old_classno != new_classno:
                    target[field] = ""
            if incoming.get("slots"):
                target["slots"] = incoming["slots"]
            target["status"] = "confirmed"
            return
        target["status"] = "confirmed"

    if not target.get("code") and incoming.get("code"):
        target["code"] = incoming["code"]
    if incoming.get("teacher"):
        target["teacher"] = _merge_teacher(target.get("teacher"), incoming["teacher"])
    if not target.get("location") and incoming.get("location"):
        target["location"] = incoming["location"]
    elif authoritative and incoming.get("location"):
        target["location"] = incoming["location"]
    if not target.get("credit") and incoming.get("credit"):
        target["credit"] = incoming["credit"]
    if _is_generic_type(target.get("type")) and not _is_generic_type(incoming.get("type")):
        target["type"] = incoming["type"]
    if not target.get("classno") and incoming.get("classno"):
        target["classno"] = incoming["classno"]
    if not target.get("campus") and incoming.get("campus"):
        target["campus"] = incoming["campus"]
    if not target.get("weeksText") and incoming.get("weeksText"):
        target["weeksText"] = incoming["weeksText"]
    if incoming.get("slots") and (authoritative or not target.get("slots")):
        target["slots"] = incoming["slots"]
        if incoming.get("weeksText"):
            target["weeksText"] = incoming["weeksText"]
    if incoming.get("note"):
        note = target.get("note") or ""
        if not note or "未处理" in note:
            target["note"] = incoming["note"]


def merge_course_lists(primary, secondary):
    """把选课列表补进课表报表：报表优先，缺的课程和字段从选课列表补。"""
    merged = [dict(c) for c in primary]
    for course in secondary:
        match = next((item for item in merged if _same_course(item, course)), None)
        if match is None:
            merged.append(dict(course))
            continue
        _merge_course_fields(match, course)
    return merged


def add_grid_only_courses(courses, grid):
    """二维课表里有、但所有选课范围都没列出的课，也补进来。"""
    names = {course["name"] for course in courses}
    for item in grid:
        if item["name"] in names:
            continue
        course = normalize_course({
            "name": item["name"],
            "teacher": item["teacher"],
            "location": clean_location(item["location"]),
            "status": "pending",
            "weeksText": format_weeks(
                {week for slot in item["slots"] for week in slot["weeks"]}),
            "note": "从选课二维课表补录（选课结果里没有）",
            "slots": item["slots"],
        })
        if not course["slots"]:
            continue
        courses.append(course)
        names.add(course["name"])
    return courses


def strip_private_fields(courses):
    for course in courses:
        for key in [k for k in course if k.startswith("_")]:
            course.pop(key, None)
    return courses


def platform_report_paths(platform):
    """从课表查询页拿到学校真实的报表 JSP 地址（不同学校后缀不同）。"""
    paths = []
    try:
        page = decode_bytes(platform.get("/student/xkjg.wdkb.jsp", timeout=15))
        m = re.search(r"frmaction\s*=\s*\$\([^)]*\)\.checked\s*\?\s*[\"']([^\"']+)[\"']\s*:\s*[\"']([^\"']+)[\"']", page)
        if m:
            paths.extend([m.group(1), m.group(2)])
    except Exception:  # noqa: BLE001
        pass
    for p in ("../wsxk/xkjg.ckdgxsxdkchj_data10319.jsp",
              "../student/wsxk.xskcb10319.jsp"):
        if p not in paths:
            paths.append(p)
    return paths


def fetch_platform_timetable(platform, username=""):
    """用登录态读取课表。

    优先读取“正在选课的学期”（例如现在正选的是下学期），因为用户导入的
    通常就是刚选的课；没有选课轮次时再读当前教学学期。

    课表报表可能只包含已经排好课的课程（公共任选、实验课等常常缺失），
    所以还会遍历「选课(按开课计划)」的所有课程范围，把已选课程并进来，
    再用选课二维课表补时间/地点。
    """
    teaching = platform_term(platform)
    selection = platform_selection_term(platform)
    # 有选课轮次时只抓正在选的课，不再回退到当前教学学期
    terms = [selection] if selection else ([teaching] if teaching else [])

    xh = (username or LOGIN.get("username") or "").strip()
    base = PLATFORM + "/student/xkjg.wdkb.jsp"
    tried = []
    for term in terms:
        params = base64.b64encode(f"xn={term['xn']}&xq={term['xq']}&xh={xh}".encode()).decode()
        query = "?params=" + urllib.parse.quote(params, safe="")
        report_courses, report_url = [], ""
        for path in platform_report_paths(platform):
            url = urllib.parse.urljoin(base, path) + query
            try:
                page = decode_bytes(platform.get(url, timeout=25))
            except urllib.error.HTTPError as e:
                tried.append({"url": url, "result": f"HTTP {e.code}"})
                continue
            except Exception as e:  # noqa: BLE001
                tried.append({"url": url, "result": f"请求失败：{type(e).__name__}"})
                continue
            check_platform_page(page)
            courses = parse_report_courses(page) or parse_grid_courses(page)
            if courses:
                report_courses, report_url = courses, url
                break
            note = "该学期没有课表记录" if "没有检索到记录" in page else f"未识别到课程（{len(page)} 字节）"
            tried.append({"url": url, "result": f"{term['name']}：{note}"})

        selection_courses, used_ranges, grid = [], [], []
        expected = {}
        if term.get("selection"):
            try:
                selection_courses, used_ranges = fetch_selection_lists(platform, term, xh)
            except ValueError:
                raise
            except Exception as e:  # noqa: BLE001
                tried.append({"url": "taglib/DataTable.jsp?tableId=2568",
                              "result": f"请求失败：{type(e).__name__}"})
            expected = fetch_selection_stats(platform, term)
            if selection_courses:
                try:
                    grid = fetch_selection_grid(platform, term)
                except ValueError:
                    raise
                except Exception as e:  # noqa: BLE001
                    tried.append({"url": "student/wsxk.zx.bykb.jsp",
                                  "result": f"请求失败：{type(e).__name__}"})
                    grid = []
                if grid:
                    selection_courses = apply_selection_grid(selection_courses, grid)
                tried.append({"url": "student/wsxk.zx.bykb.jsp",
                              "result": f"{term['name']}：已补上课时间"
                              if any(c['slots'] for c in selection_courses)
                              else f"{term['name']}：暂未公布上课时间"})

        if report_courses:
            courses = merge_course_lists(report_courses, selection_courses)
            if grid:
                courses = add_grid_only_courses(courses, grid)
            detail = f" + 选课列表（{'、'.join(used_ranges)}）" if used_ranges else ""
            tried.append({"url": report_url,
                          "result": f"{term['name']}：课表报表{detail}"})
            return {"url": report_url, "courses": strip_private_fields(courses),
                    "tried": tried, "term": term, "expected": expected}

        if selection_courses:
            if grid:
                selection_courses = add_grid_only_courses(selection_courses, grid)
            tried.append({"url": "taglib/DataTable.jsp?tableId=2568",
                          "result": f"{term['name']}：选课结果（{'、'.join(used_ranges)}）"})
            return {"url": "taglib/DataTable.jsp?tableId=2568",
                    "courses": strip_private_fields(selection_courses),
                    "tried": tried, "term": term, "expected": expected}
        tried.append({"url": "taglib/DataTable.jsp?tableId=2568",
                      "result": f"{term['name']}：选课结果里没有已选课程"})
    return {"url": "", "courses": [], "tried": tried, "term": terms[0] if terms else None}


def fetch_from_platform(cookie, custom_url=""):
    explicit = (cookie or "").strip()
    platform = LOGIN["platform"] if (not explicit and LOGIN["platform"]) else None
    if not explicit:
        cookie = session_cookie()
    if not cookie:
        raise ValueError("请先扫码登录（或用「Cookie」方式填 JSESSIONID 与 route）")

    tried = []
    term = None
    if platform and not custom_url.strip():
        result = fetch_platform_timetable(platform)
        tried.extend(result["tried"])
        term = result.get("term")
        if result["courses"]:
            return result
        detail = f"（{result['tried'][-1]['result']}）" if result["tried"] else ""
        raise ValueError(f"没有抓到正在选的课程{detail}。可改用「粘贴表格/网页源码」导入。")

    candidates = [normalize_url(custom_url)] if custom_url.strip() else []
    if platform:
        candidates += [normalize_url(p) for p in discover_menu_links(platform)]
        candidates += [normalize_url(p) for p in classpath_links(platform)]
    candidates += [PLATFORM + p for p in CANDIDATE_PATHS]

    seen = set()
    for url in candidates:
        if url in seen:
            continue
        seen.add(url)
        try:
            if platform:
                page = decode_bytes(platform.get(url, timeout=15))
            else:
                page = http_get(url, cookie, timeout=15)
        except urllib.error.HTTPError as e:
            tried.append({"url": url, "result": f"HTTP {e.code}"})
            continue
        except Exception as e:  # noqa: BLE001
            tried.append({"url": url, "result": f"请求失败：{type(e).__name__}"})
            continue
        if "凭证已失效" in page or "重新登录" in page:
            tried.append({"url": url, "result": "登录态失效"})
            # 同一登录态下其余页面也会失效，直接停
            raise ValueError("登录态已失效。请重新扫码登录，或改用「粘贴表格」导入。")
        courses = parse_report_courses(page) or parse_grid_courses(page) or parse_html_tables(page)
        if courses:
            return {"url": url, "courses": courses, "tried": tried, "term": term}
        tried.append({"url": url, "result": f"页面可访问但未识别到选课表格（{len(page)} 字节）"})
    hint = "没能自动识别课程。可改用「粘贴表格/网页源码」导入；若是网络问题，请确认已连校园网或 VPN。"
    raise ValueError(hint + " 尝试记录：" + json.dumps(tried, ensure_ascii=False))


def probe_url(platform, url, method="GET", data=None):
    """调试用：用登录态取任意页面，返回状态、长度、标题和片段。"""
    url = normalize_url(url)
    status = 200
    try:
        raw = platform.post(url, data, timeout=20) if method.upper() == "POST" \
            else platform.get(url, timeout=20)
    except urllib.error.HTTPError as e:
        status = e.code
        raw = e.read()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "url": url}
    txt = decode_bytes(raw)
    m = re.search(r"<title[^>]*>(.*?)</title>", txt, re.S | re.I)
    title = re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
    links = sorted(set(re.findall(r'(?:href|src|action)\s*=\s*["\']([^"\']+)["\']', txt)))
    return {
        "ok": True, "url": url, "status": status, "len": len(raw), "title": title,
        "snippet": txt[:6000], "links": links[:120],
    }



# ---------------------------------------------------------------- ICS 导出

def ics_escape(text):
    return (str(text or "").replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n"))


def ics_fold(line):
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    out = []
    cur = b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(cur) + len(b) > 75:
            out.append(cur.decode("utf-8"))
            cur = b" "
        cur += b
    if cur:
        out.append(cur.decode("utf-8"))
    return "\r\n".join(out)


def parse_period_time(period, kind, periods=None):
    for p in (periods or PERIODS):
        if p["n"] == period:
            return p[kind]
    return "08:30" if kind == "start" else "09:15"


def build_ics(state, only_confirmed=None):
    sem = state.get("semester", {})
    settings = clean_settings(state.get("settings"))
    ics_settings = settings["ics"]
    school = settings["school"]
    periods = school["periods"]
    if only_confirmed is None:
        only_confirmed = bool(ics_settings.get("onlyConfirmed"))
    calendar_name = (ics_settings.get("calendarName") or "").strip()
    if not calendar_name:
        calendar_name = f"{sem.get('name', '课表')} 课表"
    try:
        reminder_minutes = int(ics_settings.get("reminderMinutes", 10))
    except (TypeError, ValueError):
        reminder_minutes = 10
    reminder_minutes = max(0, min(1440, reminder_minutes))
    reminder_text = (ics_settings.get("reminderText") or "").strip()

    try:
        start = datetime.date.fromisoformat(sem.get("start") or "2026-08-31")
    except ValueError:
        start = datetime.date(2026, 8, 31)
    monday = start - datetime.timedelta(days=start.weekday())
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:-//kebiao//{ics_escape(' '.join(filter(None, [school.get('school'), school.get('campus')])) or 'Timetable')}//CN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:" + ics_escape(calendar_name),
        "X-WR-TIMEZONE:Asia/Shanghai",
        "BEGIN:VTIMEZONE",
        "TZID:Asia/Shanghai",
        "BEGIN:STANDARD",
        "DTSTART:19700101T000000",
        "TZOFFSETFROM:+0800",
        "TZOFFSETTO:+0800",
        "TZNAME:CST",
        "END:STANDARD",
        "END:VTIMEZONE",
    ]

    for course in state.get("courses", []):
        status = course.get("status", "pending")
        if status in ("dropped", "missed"):
            continue
        if only_confirmed and status != "confirmed":
            continue
        for slot in course.get("slots", []):
            day = int(slot.get("day", 1))
            p_from = int(slot.get("from", 1))
            p_to = int(slot.get("to", p_from))
            weeks = slot.get("weeks") or list(range(1, int(sem.get("weeks", 18)) + 1))
            for week in weeks:
                day_date = monday + datetime.timedelta(days=(week - 1) * 7 + (day - 1))
                dt_start = day_date.strftime("%Y%m%d") + "T" + parse_period_time(p_from, "start", periods).replace(":", "") + "00"
                dt_end = day_date.strftime("%Y%m%d") + "T" + parse_period_time(p_to, "end", periods).replace(":", "") + "00"
                status_line = "TENTATIVE" if status == "pending" else "CONFIRMED"
                desc = []
                if course.get("teacher"):
                    desc.append("教师：" + course["teacher"])
                if course.get("type"):
                    desc.append("课程性质：" + course["type"])
                desc.append("状态：" + ("待选/待抽签" if status == "pending" else "已选中"))
                if course.get("weeksText"):
                    desc.append("周次：" + course["weeksText"])
                desc.append("节次：" + f"{DAY_NAMES[day - 1]} 第{p_from}-{p_to}节")
                if course.get("note"):
                    desc.append(course["note"])
                lines += [
                    "BEGIN:VEVENT",
                    "UID:" + f"{course.get('id', 'x')}-{week}-{day}-{p_from}@kebiao.local",
                    "DTSTAMP:" + stamp,
                    "DTSTART;TZID=Asia/Shanghai:" + dt_start,
                    "DTEND;TZID=Asia/Shanghai:" + dt_end,
                    "SUMMARY:" + ics_escape(course.get("name", "")),
                ]
                if course.get("location") or slot.get("location"):
                    lines.append("LOCATION:" + ics_escape(slot.get("location") or course["location"]))
                lines += [
                    "DESCRIPTION:" + ics_escape("\n".join(desc)),
                    "STATUS:" + status_line,
                    "TRANSP:OPAQUE",
                ]
                if reminder_minutes > 0:
                    alarm_text = (f"{reminder_text}：{course.get('name', '')}"
                                  if reminder_text else course.get("name", ""))
                    lines += [
                        "BEGIN:VALARM",
                        "ACTION:DISPLAY",
                        "DESCRIPTION:" + ics_escape(alarm_text),
                        f"TRIGGER:-PT{reminder_minutes}M",
                        "END:VALARM",
                    ]
                lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(ics_fold(line) for line in lines) + "\r\n"


# ---------------------------------------------------------------- HTTP 服务

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


class Handler(BaseHTTPRequestHandler):
    server_version = f"{APP_NAME}/{APP_VERSION}"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # -- helpers
    def _authorized(self):
        if not ACCESS_PASSWORD:
            return True
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            decoded = base64.b64decode(header[6:]).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return False
        _, _, password = decoded.partition(":")
        return hmac.compare_digest(password, ACCESS_PASSWORD)

    def _require_auth(self):
        """设置了 KEBIAO_PASSWORD 时，所有页面和接口都要先登录。"""
        if self._authorized():
            return True
        body = "需要访问密码".encode("utf-8")
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="kebiao", charset="UTF-8"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return False

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def send_text(self, text, status=200, ctype="text/plain; charset=utf-8", headers=None):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        if length > 2 * 1024 * 1024:
            raise ValueError("请求内容太大")
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def serve_static(self, path):
        if path in ("/", ""):
            path = "/index.html"
        rel = path.lstrip("/")
        full = os.path.normpath(os.path.join(STATIC_DIR, rel))
        if not full.startswith(STATIC_DIR) or not os.path.isfile(full):
            self.send_text("Not Found", 404)
            return
        ext = os.path.splitext(full)[1].lower()
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(ext, "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if ext == ".html":
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data: blob:; "
                "style-src 'self' 'unsafe-inline'; script-src 'self'; "
                "connect-src 'self'; base-uri 'none'; form-action 'self'; "
                "frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    # -- routes
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Allow", "GET, POST, PUT, DELETE, OPTIONS")
        self.end_headers()

    def do_GET(self):
        if not self._require_auth():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/health":
                return self.send_json({
                    "ok": True, "app": APP_NAME, "version": APP_VERSION,
                    "loggedIn": bool(LOGIN["username"]),
                    "school": ACTIVE_PROFILE.get("school"),
                    "campus": ACTIVE_PROFILE.get("campus"),
                    "system": ACTIVE_PROFILE.get("system"),
                })
            if path == "/api/state":
                state = load_state()
                school = state["settings"]["school"]
                return self.send_json({
                    "semester": state["semester"],
                    "settings": state["settings"],
                    "school": school,
                    "schoolPresets": schools.preset_list(),
                    "courses": state["courses"],
                    "periods": school["periods"],
                    "days": DAY_NAMES,
                })
            if path == "/api/settings":
                state = load_state()
                return self.send_json({
                    "ok": True,
                    "settings": state["settings"],
                    "schoolPresets": schools.preset_list(),
                })
            if path == "/api/login":
                qs = urllib.parse.parse_qs(parsed.query)
                if LOGIN["platform"] and qs.get("check", ["0"])[0] in ("1", "true"):
                    try:
                        html = decode_bytes(LOGIN["platform"].get("/frame/homes.action", timeout=10))
                        if "凭证已失效" in html or "重新登录" in html:
                            clear_login()
                    except Exception:  # noqa: BLE001
                        pass
                logged = bool(LOGIN["username"])
                return self.send_json({
                    "loggedIn": logged,
                    "username": LOGIN["username"],
                    "age": int(time.time() - LOGIN["at"]) if logged else 0,
                })
            if path == "/api/menu":
                if not LOGIN["platform"]:
                    return self.send_json({"ok": False, "error": "未登录"}, 401)
                txt, items, err = menu_items(LOGIN["platform"])
                return self.send_json({
                    "ok": not err, "error": err, "len": len(txt),
                    "items": items, "links": discover_menu_links(LOGIN["platform"]),
                })
            if path == "/api/debug":
                out = {"sessionFile": os.path.exists(SESSION_FILE)}
                for name in ("debug_menu.xml", "debug_classpath.xml"):
                    p = os.path.join(DATA_DIR, name)
                    out[name] = os.path.getsize(p) if os.path.exists(p) else 0
                return self.send_json(out)
            if path == "/api/login/qr/status":
                token = urllib.parse.parse_qs(parsed.query).get("token", [""])[0]
                if not token:
                    return self.send_json({"status": "expired"})
                return self.send_json(qr_status(token))
            if path == "/api/export.ics":
                qs = urllib.parse.parse_qs(parsed.query)
                only_confirmed = None
                if "confirmed" in qs:
                    only_confirmed = qs["confirmed"][0] in ("1", "true", "yes")
                state = load_state()
                ics = build_ics(state, only_confirmed)
                name = (state.get("semester", {}).get("name") or "课表").replace("/", "-")
                return self.send_text(ics, 200, "text/calendar; charset=utf-8", {
                    "Content-Disposition": f'attachment; filename="timetable-{urllib.parse.quote(name)}.ics"',
                })
            if path == "/api/backup":
                state = load_state()
                body = json.dumps(build_backup(state), ensure_ascii=False, indent=2)
                stamp = datetime.date.today().strftime("%Y%m%d")
                return self.send_text(body, 200, "application/json; charset=utf-8", {
                    "Content-Disposition": f'attachment; filename="kebiao-backup-{stamp}.json"',
                    "Cache-Control": "no-store",
                })
            if path.startswith("/api/"):
                return self.send_json({"error": "not found"}, 404)
            return self.serve_static(path)
        except Exception as e:  # noqa: BLE001
            return self.send_json({"error": str(e)}, 500)

    def do_POST(self):
        if not self._require_auth():
            return
        path = urllib.parse.urlparse(self.path).path
        try:
            body = self.read_json()
            if path == "/api/login/qr":
                if ACTIVE_PROFILE.get("system") != "qingguo":
                    return self.send_json({"ok": False,
                                           "error": "当前学校档案不是青果教务，请用粘贴表格或手工添加"}, 400)
                return self.send_json({"ok": True, **qr_new()})
            if path == "/api/login/logout":
                clear_login()
                return self.send_json({"ok": True})
            if path == "/api/probe":
                if not LOGIN["platform"]:
                    return self.send_json({"ok": False, "error": "未登录"}, 401)
                return self.send_json(probe_url(LOGIN["platform"],
                                                body.get("url", "/frame/homes.action"),
                                                body.get("method", "GET"),
                                                body.get("data") or None))
            if path == "/api/courses":
                state = load_state()
                course = normalize_course(body)
                state["courses"].append(course)
                save_state(state)
                return self.send_json({"ok": True, "course": course})
            if path == "/api/import":
                courses = parse_any(body.get("text", ""))
                if not courses:
                    return self.send_json({"ok": False, "error": "没识别到课程，请检查表格是否有表头（课程名称/教师/上课时间）"}, 422)
                state = load_state()
                added = merge_courses(state, courses, save=bool(body.get("save")))
                return self.send_json({"ok": True, "courses": added, "count": len(added)})
            if path == "/api/fetch":
                if ACTIVE_PROFILE.get("system") != "qingguo":
                    return self.send_json({"ok": False,
                                           "error": "当前学校档案不是青果教务，自动抓取不可用；请用粘贴表格或手工添加"}, 400)
                result = fetch_from_platform(body.get("cookie", ""), body.get("url", ""))
                state = load_state()
                added = merge_courses(state, result["courses"], save=bool(body.get("save")))
                payload = {"ok": True, "url": result["url"], "term": result.get("term"),
                           "courses": added, "count": len(added),
                           "fetched": len(result["courses"]), "tried": result["tried"],
                           "expected": result.get("expected") or {}}
                if not added and result["courses"]:
                    payload["already"] = len(result["courses"])
                return self.send_json(payload)
            if path == "/api/semester":
                state = load_state()
                for k in ("name", "start", "weeks", "note"):
                    if k in body:
                        state["semester"][k] = body[k]
                save_state(state)
                return self.send_json({"ok": True, "semester": state["semester"]})
            if path == "/api/settings":
                state = load_state()
                old = state["settings"]["school"]
                raw = dict(state["settings"])
                if "ics" in body:
                    raw["ics"] = body["ics"]
                if "school" in body:
                    raw["school"] = body["school"]
                state["settings"] = clean_settings(raw)
                save_state(state)
                new = state["settings"]["school"]
                if (new.get("platform") != old.get("platform")
                        or new.get("system") != old.get("system")):
                    clear_login()
                apply_profile(new)
                return self.send_json({
                    "ok": True,
                    "settings": state["settings"],
                    "loggedIn": bool(LOGIN["username"]),
                })
            if path == "/api/restore":
                state = load_state()
                before_platform = (state["settings"]["school"].get("platform") or "").rstrip("/")
                result = restore_backup(state, body.get("data"),
                                        str(body.get("mode") or "merge"))
                new_school = state["settings"]["school"]
                if (new_school.get("platform") or "").rstrip("/") != before_platform:
                    clear_login()
                apply_profile(new_school)
                return self.send_json({"ok": True, **result,
                                       "semester": state["semester"],
                                       "settings": state["settings"]})
            return self.send_json({"error": "not found"}, 404)
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception as e:  # noqa: BLE001
            return self.send_json({"ok": False, "error": str(e)}, 500)

    def do_PUT(self):
        if not self._require_auth():
            return
        path = urllib.parse.urlparse(self.path).path
        m = re.match(r"^/api/courses/([A-Za-z0-9]+)$", path)
        try:
            if not m:
                return self.send_json({"error": "not found"}, 404)
            cid = m.group(1)
            body = self.read_json()
            state = load_state()
            for i, c in enumerate(state["courses"]):
                if c["id"] == cid:
                    old_location = c.get("location") or ""
                    merged = normalize_course({**c, **body})
                    merged["id"] = cid
                    # 手动改课程地点时，同步覆盖每个时间段的教室，
                    # 否则时间段里的旧教室会优先显示。
                    if ("location" in body and "slots" not in body
                            and merged.get("location", "") != old_location):
                        new_location = merged.get("location", "")
                        for slot in merged["slots"]:
                            if new_location:
                                slot["location"] = new_location
                            else:
                                slot.pop("location", None)
                    state["courses"][i] = merged
                    save_state(state)
                    return self.send_json({"ok": True, "course": merged})
            return self.send_json({"ok": False, "error": "课程不存在"}, 404)
        except Exception as e:  # noqa: BLE001
            return self.send_json({"ok": False, "error": str(e)}, 500)

    def do_DELETE(self):
        if not self._require_auth():
            return
        path = urllib.parse.urlparse(self.path).path
        m = re.match(r"^/api/courses/([A-Za-z0-9]+)$", path)
        if not m:
            return self.send_json({"error": "not found"}, 404)
        cid = m.group(1)
        state = load_state()
        before = len(state["courses"])
        state["courses"] = [c for c in state["courses"] if c["id"] != cid]
        save_state(state)
        return self.send_json({"ok": True, "removed": before - len(state["courses"])})


def normalize_course(c):
    course = {
        "id": c.get("id") or uuid.uuid4().hex[:12],
        "name": (c.get("name") or "").strip(),
        "code": (c.get("code") or "").strip(),
        "teacher": (c.get("teacher") or "").strip(),
        "location": (c.get("location") or "").strip(),
        "credit": (str(c.get("credit") or "")).strip(),
        "type": (c.get("type") or "").strip(),
        "classno": (c.get("classno") or "").strip(),
        "campus": (c.get("campus") or ACTIVE_PROFILE.get("campus") or "").strip(),
        "weeksText": (c.get("weeksText") or "").strip(),
        "status": c.get("status") if c.get("status") in ("pending", "confirmed", "missed", "dropped") else "pending",
        "note": (c.get("note") or "").strip(),
        "slots": [],
    }
    for s in c.get("slots") or []:
        try:
            day = int(s.get("day", 1))
            p_from = int(s.get("from", 1))
            p_to = int(s.get("to", p_from))
        except (TypeError, ValueError):
            continue
        if not (1 <= day <= 7 and 1 <= p_from <= MAX_PERIODS and 1 <= p_to <= MAX_PERIODS):
            continue
        if s.get("weeks"):
            weeks = s["weeks"]
        elif course["weeksText"]:
            weeks = parse_weeks(course["weeksText"])
        else:
            weeks = []  # 空表示整个学期
        weeks = sorted({int(w) for w in weeks if 1 <= int(w) <= 30})
        slot = {"day": day, "from": min(p_from, p_to), "to": max(p_from, p_to),
                "weeks": weeks}
        loc = clean_location(str(s.get("location") or s.get("room") or ""))
        if loc:
            slot["location"] = loc
        course["slots"].append(slot)
    return course


def course_key(c):
    slots = tuple(sorted((s["day"], s["from"], s["to"]) for s in c.get("slots", [])))
    return (c.get("name", "").strip(), c.get("code", "").strip(), c.get("teacher", "").strip(), slots)


def merge_courses(state, courses, save=False):
    """去重合并。

    同一门课按「课程名称 + 课程代码」识别，不再因为教师写法或时间段不同
    另加一条重复课程；新抓到的已选课程会覆盖待选/未选中的旧记录。
    返回新课程和需要更新的旧课程（后者带 `_existingId` 供前端 PUT）。
    """
    existing = state["courses"]
    added, updates = [], []
    for c in courses:
        c = normalize_course(c)
        match = next((e for e in existing if _same_course(e, c)), None)
        if match is None:
            existing.append(c)
            added.append(c)
            continue
        _merge_course_fields(match, c, authoritative=True)
        updates.append({**match, "_existingId": match["id"]})
    if save and (added or updates):
        save_state(state)
    return added + updates


BACKUP_APP = "kebiao-backup"


def build_backup(state):
    """完整备份：学校档案、设置、学期和课程（含周次、状态、备注）。"""
    return {
        "app": BACKUP_APP,
        "version": 2,
        "exportedAt": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "semester": state.get("semester") or {},
        "settings": state.get("settings") or {},
        "courses": state.get("courses") or [],
    }


def clean_semester(raw):
    out = dict(DEFAULT_STATE["semester"])
    if not isinstance(raw, dict):
        return out
    name = raw.get("name")
    if isinstance(name, str) and name.strip():
        out["name"] = name.strip()
    note = raw.get("note")
    if isinstance(note, str):
        out["note"] = note.strip()
    start = raw.get("start")
    if isinstance(start, str) and start.strip():
        try:
            datetime.date.fromisoformat(start.strip())
            out["start"] = start.strip()
        except ValueError:
            pass
    try:
        weeks = int(raw.get("weeks"))
        if 1 <= weeks <= 30:
            out["weeks"] = weeks
    except (TypeError, ValueError):
        pass
    return out


def restore_backup(state, data, mode):
    """从备份恢复：replace 完全覆盖，merge 按课程去重合并。"""
    if mode not in ("merge", "replace"):
        raise ValueError("导入方式不对")
    if not isinstance(data, dict):
        raise ValueError("备份文件格式不对")
    if data.get("app") not in (None, "", BACKUP_APP, "kebiao"):
        raise ValueError("这不是课表备份文件")
    raw = data.get("courses")
    if not isinstance(raw, list):
        raise ValueError("备份里没有课程列表")
    if len(raw) > 1000:
        raise ValueError("课程太多，备份文件可能不对")
    courses = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        course = normalize_course(item)
        if course["name"]:
            courses.append(course)
    if not courses:
        raise ValueError("备份里没有可导入的课程")

    used = {c["id"] for c in state["courses"]} if mode == "merge" else set()
    for course in courses:
        if course["id"] in used:
            course["id"] = uuid.uuid4().hex[:12]
        used.add(course["id"])

    if mode == "replace":
        state["courses"] = courses
        state["semester"] = clean_semester(data.get("semester"))
        if isinstance(data.get("settings"), dict):
            state["settings"] = clean_settings(data["settings"])
        save_state(state)
        return {"mode": mode, "count": len(courses), "total": len(courses)}

    added = merge_courses(state, courses, save=False)
    save_state(state)
    return {"mode": mode, "count": len(added), "total": len(state["courses"])}


def main(argv=None):
    global ACCESS_PASSWORD
    parser = argparse.ArgumentParser(
        prog="server.py",
        description="课表：本地课表记录、扫码抓取与 ICS 导出（仅标准库）")
    parser.add_argument("port", nargs="?", type=int,
                        help="端口，默认读取 KEBIAO_PORT 或 8765")
    parser.add_argument("--host", default=os.environ.get("KEBIAO_HOST", "127.0.0.1"),
                        help="监听地址，默认 127.0.0.1；局域网访问用 0.0.0.0")
    parser.add_argument("--password", default=None,
                        help="访问密码（Basic Auth），也可用 KEBIAO_PASSWORD")
    parser.add_argument("--version", action="version", version=f"%(prog)s {APP_VERSION}")
    args = parser.parse_args(argv)

    try:
        port = args.port if args.port is not None else int(os.environ.get("KEBIAO_PORT", "8765"))
    except ValueError:
        parser.error("KEBIAO_PORT 必须是数字")
    if not 1 <= port <= 65535:
        parser.error("端口必须在 1-65535 之间")
    if args.password is not None:
        ACCESS_PASSWORD = args.password

    apply_profile(load_state()["settings"]["school"])
    if ACTIVE_PROFILE.get("system") == "qingguo":
        load_saved_login()
    try:
        httpd = ThreadingHTTPServer((args.host, port), Handler)
    except OSError as e:
        print(f"启动失败：{args.host}:{port} 无法监听（{e}）", file=sys.stderr)
        print("端口被占用时可以换一个，例如：python3 server.py 9000", file=sys.stderr)
        return 1

    shown = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    print(f"课表服务已启动：http://{shown}:{port}", flush=True)
    if args.host in ("0.0.0.0", "::"):
        print(f"已在 {args.host} 监听，同一局域网内可通过本机 IP 访问。", flush=True)
        if not ACCESS_PASSWORD:
            print("提示：未设置访问密码，同网段的人都能打开和修改课表。"
                  "建议加 --password 或 KEBIAO_PASSWORD。", file=sys.stderr, flush=True)
    print(f"数据文件：{DATA_FILE}", flush=True)
    if LOGIN["username"]:
        print(f"已恢复登录态：{LOGIN['username']}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
