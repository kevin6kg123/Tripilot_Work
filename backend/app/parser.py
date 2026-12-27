"""Natural-language request -> TripRequest (CONTRACT.request). LLM first, regex/rules as the safety net."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from . import llm
from .tools import amap as A

PREF_KEYWORDS: dict[str, list[str]] = {
    "photography": ["摄影", "拍照", "出片", "拍摄", "打卡", "photography"],
    "food": ["美食", "好吃", "吃", "餐", "小吃", "早茶", "夜宵", "咖啡"],
    "citywalk": ["citywalk", "city walk", "逛街", "散步", "漫步", "街区", "老街", "城市漫游"],
    "history": ["历史", "古迹", "人文", "老建筑", "文化"],
    "couple": ["情侣", "约会", "浪漫", "二人世界", "纪念日"],
    "family": ["亲子", "带娃", "孩子", "小朋友", "家庭", "带老人"],
    "shopping": ["购物", "买买买", "逛商场", "血拼"],
    "nightview": ["夜景", "夜游", "看灯", "灯光"],
    "christmas": ["圣诞", "圣诞节", "xmas"],
    "nature": ["自然", "公园", "爬山", "徒步", "海边", "湿地", "风景"],
    "museum": ["博物馆", "美术馆", "展览", "艺术馆"],
}
PREFS = list(PREF_KEYWORDS)
PREF_LABEL = {"photography": "摄影", "food": "美食", "citywalk": "城市漫步", "history": "历史人文", "couple": "情侣",
              "family": "亲子", "shopping": "购物", "nightview": "夜景", "christmas": "圣诞氛围", "nature": "自然风光",
              "museum": "博物馆"}
CN = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6, "末": 5}
KNOWN_CITIES = ["香港", "澳门", "深圳", "珠海", "佛山", "东莞", "惠州", "中山", "广州", "上海", "北京", "杭州", "南京", "苏州",
                "成都", "重庆", "武汉", "长沙", "西安", "厦门", "青岛"]
STATION_CITY_HINT = {"西九龙": "香港", "香港": "香港", "广州南": "广州", "广州东": "广州", "广州": "广州", "深圳北": "深圳",
                     "深圳": "深圳", "福田": "深圳", "虎门": "东莞", "珠海": "珠海", "佛山西": "佛山", "澳门": "澳门"}


def cn_int(s: str) -> int | None:
    s = s.strip()
    if s.isdigit():
        return int(s)
    if not s or any(c not in CN for c in s):
        return None
    if s == "十":
        return 10
    if "十" in s:
        a, _, b = s.partition("十")
        return (CN[a] if a else 1) * 10 + (CN[b] if b else 0)
    return CN[s] if len(s) == 1 else None


NUM = r"[\d零〇一二两三四五六七八九十]{1,3}"


def parse_clock(text: str) -> str | None:
    """'晚上9点半' -> '21:30', '19:00' -> '19:00', '下午5点' -> '17:00'."""
    m = re.search(rf"(凌晨|早上|早晨|上午|中午|下午|傍晚|晚上|晚间|夜里|晚)?\s*({NUM})\s*(?:[:：]\s*(\d{{2}})|[点时]\s*(半|\d{{1,2}})?\s*分?)", text)
    if not m:
        return None
    period, h, mm1, mm2 = m.groups()
    hour = cn_int(h)
    if hour is None or hour > 24:
        return None
    minute = 0
    if mm1:
        minute = int(mm1)
    elif mm2:
        minute = 30 if mm2 == "半" else int(mm2)
    if period in ("下午", "傍晚", "晚上", "晚间", "夜里", "晚") and hour < 12:
        hour += 12
    elif period == "中午" and hour < 11:
        hour += 12
    if minute > 59:
        return None
    return f"{hour % 24:02d}:{minute:02d}" if not (hour == 24 and minute == 0) else "23:59"


def _next_weekday(wd: int, start: date, strict: bool = False) -> date:
    delta = (wd - start.weekday()) % 7
    if strict and delta == 0:
        delta = 7
    return start + timedelta(days=delta)


def _clean_name(s: str) -> str:
    s = re.sub(r"(拍照|打卡|逛逛|看看|玩玩|转转|走走|等地方|等地|等|这些地方|的地方)$", "", s.strip())
    return s.strip(" ，,。；;的")


def _split_places(s: str) -> list[str]:
    parts = re.split(r"[、，,和及与以及\s/]+|(?<=[\u4e00-\u9fa5])和(?=[\u4e00-\u9fa5])", s)
    out = []
    for p in parts:
        p = _clean_name(p)
        if 1 < len(p) <= 12 and p not in out and not re.fullmatch(r"[\d:：点]+", p):
            out.append(p)
    return out


# ----------------------------------------------------------------- tickets
TICKET_A = re.compile(
    rf"(?:(?P<month>\d{{1,2}})月(?P<day>\d{{1,2}})[日号]?\s*)?(?P<code>[GDCZTK]\d{{1,4}})\s*(?:次|次列车)?[\s，,:：]*"
    rf"(?P<t1>\d{{1,2}}[:：]\d{{2}})?\s*(?P<from>[\u4e00-\u9fa5]{{2,7}}?)站?\s*(?:→|->|—>|=>|-|—|至|到|去)\s*(?P<to>[\u4e00-\u9fa5]{{2,7}}?)站?\s*(?P<t2>\d{{1,2}}[:：]\d{{2}})?(?![\u4e00-\u9fa5\d])")
TICKET_B = re.compile(
    r"(?P<from>[\u4e00-\u9fa5]{2,7}?)站?\s*(?:→|->|—>|=>|-|—|至|到)\s*(?P<to>[\u4e00-\u9fa5]{2,7}?)站?\s*[，,\s]*(?P<code>[GDCZTK]\d{1,4})\s*(?:次)?\s*"
    r"(?P<t1>\d{1,2}[:：]\d{2})\s*(?:-|—|~|至|到|→)\s*(?P<t2>\d{1,2}[:：]\d{2})")
TICKET_C = re.compile(  # "G1234 08:54-09:30 广州南→深圳北"
    r"(?P<code>[GDCZTK]\d{1,4})\s*(?:次)?\s*(?P<t1>\d{1,2}[:：]\d{2})\s*(?:-|—|~|至|到|→)\s*(?P<t2>\d{1,2}[:：]\d{2})\s*[，,\s]*(?P<from>[\u4e00-\u9fa5]{2,7}?)站?\s*(?:→|->|—>|=>|-|—|至|到)\s*(?P<to>[\u4e00-\u9fa5]{2,7}?)站?(?![\u4e00-\u9fa5])")


def _hm(s: str | None) -> str | None:
    if not s:
        return None
    h, m = re.split(r"[:：]", s)
    return f"{int(h):02d}:{int(m):02d}"


def parse_tickets(text: str, date_start: str, days: int) -> list[dict]:
    """User supplied train tickets only; nothing is ever invented. Missing dates: first -> day 1, later -> last day."""
    found: list[dict] = []
    spans: list[tuple[int, int]] = []
    for rx in (TICKET_C, TICKET_B, TICKET_A):
        for m in rx.finditer(text):
            if any(a <= m.start() < b for a, b in spans):
                continue
            g = m.groupdict()
            t1, t2 = _hm(g.get("t1")), _hm(g.get("t2"))
            if not t1:
                continue
            spans.append((m.start(), m.end()))
            found.append({"code": g["code"], "from": g["from"].strip(), "to": g["to"].strip(), "t1": t1, "t2": t2,
                          "month": g.get("month"), "day": g.get("day"), "pos": m.start()})
    found.sort(key=lambda x: x["pos"])
    d0 = date.fromisoformat(date_start)
    out = []
    for i, f in enumerate(found):
        if f["month"] and f["day"]:
            y = d0.year
            try:
                d = date(y, int(f["month"]), int(f["day"]))
                if d < d0 - timedelta(days=180):
                    d = date(y + 1, int(f["month"]), int(f["day"]))
            except ValueError:
                d = d0
        else:
            d = d0 if i == 0 else d0 + timedelta(days=max(days - 1, 0))
        dep = datetime.fromisoformat(f"{d.isoformat()}T{f['t1']}")
        if f["t2"]:
            arr = datetime.fromisoformat(f"{d.isoformat()}T{f['t2']}")
            if arr <= dep:
                arr += timedelta(days=1)
        else:
            arr = None
        out.append({"id": f"t{i + 1}", "kind": "rail", "code": f["code"], "from": f["from"], "to": f["to"],
                    "depart": dep.isoformat(timespec="minutes"),
                    "arrive": arr.isoformat(timespec="minutes") if arr else None,
                    "source": "user_input", "verified": False})
    return [t for t in out if t["arrive"]]


# ----------------------------------------------------------------- rule parser
def rule_parse(text: str, today: date | None = None) -> dict:
    today = today or date.today()
    t = text.strip()
    r: dict = {"raw_text": t}

    # latest home clause (also yields a weekday / place)
    latest_clock = latest_wd = None
    home_name = ""
    lm = re.search(
        rf"(?P<wd>(?:下?周|星期)[一二三四五六日天])?\s*(?P<time>(?:凌晨|早上|上午|中午|下午|傍晚|晚上|晚间|晚)?\s*{NUM}\s*(?:[:：]\d{{2}}|点半?(?:\d{{1,2}}分)?))\s*(?:以?前|之前|前)\s*[，,]?\s*(?:要|必须|得|需要|务必)?\s*(?:回到|回|返回|赶回|到家|回家|抵达)\s*(?P<place>[\u4e00-\u9fa5A-Za-z0-9]{{0,10}})", t)
    scan = t
    if lm:
        latest_clock = parse_clock(lm.group("time"))
        if lm.group("wd"):
            latest_wd = WEEKDAY.get(lm.group("wd")[-1])
        pl = lm.group("place") or ""
        pl = re.sub(r"^(家|到家|家里)$", "", pl)
        home_name = re.sub(r"(吃|玩|拍|逛).*$", "", pl)
        scan = t[:lm.start()] + " " + t[lm.end():]

    # departure clock
    em = re.search(rf"((?:凌晨|早上|早晨|上午|中午|下午|晚上)?\s*{NUM}\s*(?:[:：]\d{{2}}|点半?(?:\d{{1,2}}分)?))\s*(?:左右)?\s*(?:后|以后)?\s*(?:从[^，。,；;]{{0,8}})?(?:出发|出门|开始)", scan)
    earliest_clock = parse_clock(em.group(1)) if em else None

    om = re.search(r"从\s*(?P<o>[\u4e00-\u9fa5A-Za-z0-9]{2,12}?)\s*(?:出发|出门|启程|开始)", scan)
    origin_name = om.group("o") if om else ""
    if not origin_name:
        om = re.search(r"(?:住在|家在|住)\s*(?P<o>[\u4e00-\u9fa5A-Za-z0-9]{2,10})", scan)
        origin_name = om.group("o") if om else ""
    r["origin_name"] = re.sub(r"^(明天|后天|今天|早上|上午|下午|晚上)+", "", origin_name)
    r["home_name"] = home_name or r["origin_name"]

    # date
    d_start = None
    m = re.search(r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})", scan)
    if m:
        d_start = date(int(m[1]), int(m[2]), int(m[3]))
    if not d_start:
        m = re.search(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?", scan)
        if m:
            try:
                d_start = date(today.year, int(m[1]), int(m[2]))
                if d_start < today - timedelta(days=30):
                    d_start = date(today.year + 1, int(m[1]), int(m[2]))
            except ValueError:
                d_start = None
    if not d_start:
        if "大后天" in scan:
            d_start = today + timedelta(days=3)
        elif "后天" in scan:
            d_start = today + timedelta(days=2)
        elif re.search(r"明天|明日|明早|明晚", scan):
            d_start = today + timedelta(days=1)
        elif re.search(r"今天|今日|今晚", scan):
            d_start = today
        elif "元旦" in scan:
            d_start = date(today.year + (1 if today.month > 1 or today.day > 1 else 0), 1, 1)
        else:
            m = re.search(r"(下|这|本)?(?:个)?(?:周|星期)([一二三四五六日天末])", scan)
            if m:
                wd = WEEKDAY[m.group(2)]
                if m.group(1) == "下":
                    d_start = _next_weekday(0, today, strict=True) + timedelta(days=wd)
                else:
                    d_start = _next_weekday(wd, today, strict=(m.group(2) not in "末"))
    r["_date_explicit"] = bool(d_start)
    if not d_start:
        d_start = today + timedelta(days=1)
    r["date_start"] = d_start.isoformat()

    # days
    days = None
    m = re.search(rf"({NUM})\s*天\s*({NUM})\s*[夜晚]", t)
    if m:
        days = cn_int(m.group(1))
    if not days:
        m = re.search(rf"({NUM})\s*日游", t) or re.search(rf"({NUM})\s*天(?!\s*[内后])", t)
        if m:
            days = cn_int(m.group(1))
    if not days and re.search(r"一日|当天|单日|一天|今日游", t):
        days = 1
    if not days and "周末" in t:
        days = 2
    if latest_wd is not None:
        end = _next_weekday(latest_wd, d_start)
        if end >= d_start:
            if not days or days < (end - d_start).days + 1:
                days = (end - d_start).days + 1
    r["days"] = max(1, min(days or 1, 7))
    end_date = d_start + timedelta(days=r["days"] - 1)
    if latest_wd is not None:
        end_date = _next_weekday(latest_wd, d_start)
    r["latest_home"] = f"{end_date.isoformat()}T{latest_clock}" if latest_clock else None
    r["earliest_depart"] = f"{d_start.isoformat()}T{earliest_clock or '09:00'}"
    r["_earliest_explicit"] = bool(earliest_clock)

    # travelers
    tv = None
    m = re.search(rf"({NUM})\s*(?:个)?\s*(?:人|位|口人)", t)
    if m:
        tv = cn_int(m.group(1))
    if tv is None:
        if re.search(r"情侣|夫妻|俩|两口子|二人|我们俩|我和.{1,3}(?:女朋友|男朋友|老婆|老公|对象)", t):
            tv = 2
        elif re.search(r"一家三口", t):
            tv = 3
        elif re.search(r"一家四口", t):
            tv = 4
        elif re.search(r"独自|一个人|自己去|solo", t):
            tv = 1
    r["travelers"] = tv or 1

    # budget
    budget = None
    m = re.search(r"预算\s*(?:约|大概|大约|在|不超过|控制在)?\s*(\d+(?:\.\d+)?)\s*(万|千|k|K)?", t)
    per_person = False
    if not m:
        m = re.search(r"人均\s*(\d+(?:\.\d+)?)\s*(万|千|k|K)?", t)
        per_person = bool(m)
    if not m:
        m = re.search(r"(\d+(?:\.\d+)?)\s*(万|千|k|K)?\s*(?:元|块|rmb|RMB)\s*(?:以内|左右|之内|以下)", t)
    if m:
        val = float(m.group(1)) * {"万": 10000, "千": 1000, "k": 1000, "K": 1000}.get(m.group(2) or "", 1)
        if "人均" in t[max(0, m.start() - 2):m.end()]:
            per_person = True
        budget = val * (r["travelers"] if per_person else 1)
    r["budget_cny"] = int(budget) if budget else None

    # preferences
    low = t.lower()
    prefs = [p for p, kws in PREF_KEYWORDS.items() if any(k in low for k in kws)]
    if "christmas" in prefs and "couple" not in prefs and re.search(r"情侣", t):
        prefs.append("couple")
    r["preferences"] = prefs
    r["pace"] = "relaxed" if re.search(r"轻松|休闲|悠闲|慢|不赶|不要太累|佛系", t) else \
        "intense" if re.search(r"特种兵|紧凑|高效|尽量多|多玩|赶", t) else "normal"

    # must / avoid
    must, avoid = [], []
    for mm in re.finditer(r"(?<![不别没])(?:必去|必须去|一定要去|一定得去|一定去|想去|必玩|必打卡|要去)\s*[:：]?\s*([^，。；;！!?？\n]+)", scan):
        for n in _split_places(mm.group(1)):
            if n not in must:
                must.append(n)
    for mm in re.finditer(r"(?:不去|不想去|不要去|避开|避免|别去|不逛|不要|不想)\s*[:：]?\s*([^，。；;！!?？\n]+)", scan):
        for n in _split_places(mm.group(1)):
            if n not in avoid and not re.search(r"太|赶|累|早|晚|买|吃|住", n):
                avoid.append(n)
    r["must_visit"] = [m_ for m_ in must if m_ not in avoid]
    r["avoid"] = avoid

    # cities
    # "北京路步行街" / "中山路" / "广州塔" are place names, not trips to another city: skip a city name used as a road/area prefix
    r["mentioned_cities"] = [c for c in KNOWN_CITIES if re.search(re.escape(c) + r"(?![路街道巷区村镇桥大])", t)]
    return r


# ----------------------------------------------------------------- LLM
def llm_parse(text: str, today: date) -> dict | None:
    prompt = f"""你是旅行需求解析器。今天是 {today.isoformat()}（周{'一二三四五六日'[today.weekday()]}）。
把下面的用户需求解析为 JSON，字段如下（拿不到的字段用 null，不要编造）：
{{"origin_name": 出发地名称, "home_name": 最终回到的地点（没说就同出发地）, "city": 出发地所在城市,
 "dest_city": 若行程主要目的地在另一座城市则填该城市（如 香港），否则 null,
 "date_start": "YYYY-MM-DD", "days": 整数, "travelers": 整数, "budget_cny": 总预算数字或 null,
 "earliest_depart": "HH:MM" 或 null, "latest_home": "YYYY-MM-DDTHH:MM" 或 null,
 "preferences": 从 {PREFS} 里选, "pace": "relaxed|normal|intense",
 "must_visit": [必去地点], "avoid": [不想去的地点],
 "tickets": [{{"code":"G1234","from":"广州南","to":"深圳北","depart":"YYYY-MM-DDTHH:MM","arrive":"YYYY-MM-DDTHH:MM"}}]  // 只收用户明确写出的车次，绝不补全或编造
}}
用户需求：{text}"""
    obj = llm.chat_json(prompt, tag="llm.parse_request")
    return obj if isinstance(obj, dict) else None


# ----------------------------------------------------------------- orchestration
def _valid_date(s) -> bool:
    try:
        date.fromisoformat(str(s)[:10])
        return True
    except Exception:
        return False


def _valid_dt(s) -> bool:
    try:
        datetime.fromisoformat(str(s))
        return True
    except Exception:
        return False


def _short_city(c: str) -> str:
    c = (c or "").replace("特别行政区", "").replace("市", "").strip()
    return c


def parse_request(text: str, overrides: dict | None = None, today: date | None = None, use_llm: bool = True) -> tuple[dict, dict]:
    """Returns (request, meta). meta = {"used_llm", "notes": [...]} describes how fields were obtained."""
    today = today or date.today()
    overrides = dict(overrides or {})
    rules = rule_parse(text, today)
    meta = {"used_llm": False, "notes": [], "earliest_explicit": bool(rules.get("_earliest_explicit")) or "earliest_depart" in overrides}
    llm_obj = llm_parse(text, today) if use_llm and llm.llm_ready() else None
    req = {k: rules.get(k) for k in ("raw_text", "origin_name", "home_name", "date_start", "days", "travelers", "budget_cny",
                                     "earliest_depart", "latest_home", "preferences", "pace", "must_visit", "avoid")}
    req["city"] = ""
    req["dest_city"] = ""
    if llm_obj:
        meta["used_llm"] = True
        if llm_obj.get("origin_name"):
            req["origin_name"] = str(llm_obj["origin_name"]).strip()
        if llm_obj.get("home_name"):
            req["home_name"] = str(llm_obj["home_name"]).strip()
        elif not rules["home_name"]:
            req["home_name"] = req["origin_name"]
        if llm_obj.get("city"):
            req["city"] = _short_city(str(llm_obj["city"]))
        if llm_obj.get("dest_city"):
            req["dest_city"] = _short_city(str(llm_obj["dest_city"]))
        if _valid_date(llm_obj.get("date_start")) and not rules["_date_explicit"] is False:
            req["date_start"] = str(llm_obj["date_start"])[:10]
        elif _valid_date(llm_obj.get("date_start")):
            req["date_start"] = str(llm_obj["date_start"])[:10]
        for k in ("days", "travelers"):
            v = llm_obj.get(k)
            if isinstance(v, (int, float)) and 1 <= v <= 20:
                req[k] = int(v)
        if isinstance(llm_obj.get("budget_cny"), (int, float)) and llm_obj["budget_cny"] > 0:
            req["budget_cny"] = int(llm_obj["budget_cny"])
        if re.fullmatch(r"\d{1,2}:\d{2}", str(llm_obj.get("earliest_depart") or "")):
            req["earliest_depart"] = f"{req['date_start']}T{_hm(llm_obj['earliest_depart'])}"
            meta["earliest_explicit"] = True
        if _valid_dt(llm_obj.get("latest_home")):
            req["latest_home"] = str(llm_obj["latest_home"])[:16]
        prefs = [p for p in (llm_obj.get("preferences") or []) if p in PREFS]
        if prefs:
            req["preferences"] = list(dict.fromkeys(prefs + [p for p in rules["preferences"] if p not in prefs]))
        if llm_obj.get("pace") in ("relaxed", "normal", "intense"):
            req["pace"] = llm_obj["pace"]
        for k in ("must_visit", "avoid"):
            v = [str(x).strip() for x in (llm_obj.get(k) or []) if str(x).strip()]
            if v:
                req[k] = v
    else:
        meta["notes"].append("LLM 不可用或解析失败，使用规则解析")

    # overrides from UI (explicit user choices win)
    tickets_text = overrides.pop("tickets_text", "") or ""
    for k, v in overrides.items():
        if v in (None, "", []):
            continue
        if k in ("travelers", "days", "budget_cny"):
            try:
                req[k] = int(v)
            except (TypeError, ValueError):
                pass
        elif k == "preferences" and isinstance(v, list):
            req[k] = [p for p in v if p in PREFS] or req[k]
        elif k in ("pace", "origin_name", "home_name", "city", "dest_city", "date_start", "earliest_depart", "latest_home",
                   "must_visit", "avoid"):
            req[k] = v
    if req["date_start"] and not _valid_date(req["date_start"]):
        req["date_start"] = rules["date_start"]
    # consistency: days vs latest_home
    d0 = date.fromisoformat(req["date_start"])
    if req.get("latest_home") and _valid_dt(req["latest_home"]):
        end = datetime.fromisoformat(req["latest_home"]).date()
        if end >= d0 and (end - d0).days + 1 > req["days"]:
            req["days"] = (end - d0).days + 1
    if not req.get("earliest_depart") or not str(req["earliest_depart"]).startswith(req["date_start"]):
        hm = str(req.get("earliest_depart") or "")[11:16] or "09:00"
        req["earliest_depart"] = f"{req['date_start']}T{hm}"
    if not req.get("latest_home"):
        end = d0 + timedelta(days=req["days"] - 1)
        req["latest_home"] = f"{end.isoformat()}T21:00"
        meta["notes"].append("未说明返回时间，默认当日 21:00 前到家")
    if not req.get("preferences"):
        req["preferences"] = ["citywalk", "food"]
        meta["notes"].append("未识别到偏好，默认城市漫步 + 美食")
    req["must_visit"] = [m for m in dict.fromkeys(req.get("must_visit") or []) if m not in (req.get("avoid") or [])]

    # tickets: only what the user wrote (text + import box), regex + LLM-extracted, deduplicated
    tk = parse_tickets(text + "\n" + tickets_text, req["date_start"], req["days"])
    if llm_obj:
        for t in llm_obj.get("tickets") or []:
            try:
                if re.fullmatch(r"[GDCZTK]\d{1,4}", str(t["code"])) and _valid_dt(t["depart"]) and _valid_dt(t["arrive"]) \
                        and not any(x["code"] == t["code"] for x in tk):
                    tk.append({"id": "", "kind": "rail", "code": t["code"], "from": str(t["from"]).rstrip("站"),
                               "to": str(t["to"]).rstrip("站"), "depart": str(t["depart"])[:16], "arrive": str(t["arrive"])[:16],
                               "source": "user_input", "verified": False})
            except (KeyError, TypeError):
                continue
    tk.sort(key=lambda x: x["depart"])
    for i, t in enumerate(tk, 1):
        t["id"] = f"t{i}"
    req["tickets"] = tk

    # ---- geocode (AMap)
    origin, home = req.get("origin_name") or "", req.get("home_name") or req.get("origin_name") or ""
    city_hint = req.get("city") or ""
    if not city_hint and rules["mentioned_cities"]:
        cs = [c for c in rules["mentioned_cities"]]
        city_hint = cs[0] if not tk else (cs[0] if cs[0] != _short_city(req.get("dest_city") or "") else (cs[1] if len(cs) > 1 else cs[0]))
    cli = A.get_client()

    def geo(name: str, city: str) -> dict | None:
        for c in ([city] if city else []) + [None]:
            try:
                g = cli.geocode(name, c)
            except A.AmapError:
                g = None
            if g:
                return g
        return None

    if not origin:
        raise ValueError("没有识别出出发地，请在需求里写明“从XX出发”")
    og = geo(origin, city_hint)
    if not og:
        raise ValueError(f"高德地理编码找不到出发地“{origin}”")
    hg = og if home == origin else (geo(home, city_hint or _short_city(og["city"])) or og)
    origin_city = _short_city(city_hint or og["city"])
    req["origin"] = {"name": origin, "lng": og["lng"], "lat": og["lat"]}
    req["home"] = {"name": home, "lng": hg["lng"], "lat": hg["lat"]}
    req["origin_citycode"] = og.get("citycode", "")
    req["origin_city"] = origin_city

    # destination city: explicit, else from a ticket's arrival station, else other city mentioned in text
    dest = _short_city(req.get("dest_city") or "")
    if not dest and tk:
        to_name = tk[0]["to"]
        for key, c in STATION_CITY_HINT.items():
            if key in to_name:
                dest = c
                break
    if not dest:
        others = [c for c in rules["mentioned_cities"] if c != origin_city]
        if others and not rules.get("must_visit"):
            dest = others[0]
    req["dest_city"] = dest if dest and dest != origin_city else ""
    req["city"] = req["dest_city"] or origin_city
    # stable key order close to CONTRACT
    for k in ("origin_name", "home_name"):
        req.pop(k, None)
    return req, meta
