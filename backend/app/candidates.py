"""Candidate pool: must-visit + preference POIs + restaurants near the route + stations/hotel; all verified via AMap.

Everything factual (name, coordinates, rating, opening hours, cost, photo) comes from AMap POI data; missing values stay
empty/None. Only intro / why / photo advice are generated (LLM or template) and are always tagged evidence="inferred".
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from . import llm
from .parser import PREF_LABEL, WEEKDAY
from .tools import amap as A

SIGHT_MAX_TOTAL = 14
HOTEL_TYPES = "100100|100101"
HOTEL_RADIUS_M = 3000
DISTRICTS = {
    "深圳": ["福田", "南山", "罗湖", "宝安", "龙岗", "龙华", "盐田", "光明", "坪山", "大鹏"],
    "广州": ["天河", "越秀", "海珠", "荔湾", "白云", "黄埔", "番禺", "花都", "南沙", "增城", "从化"],
    "珠海": ["香洲", "斗门", "金湾"],
    "香港": ["尖沙咀", "中环", "铜锣湾", "旺角", "湾仔"],
}


def hotel_area_of(req: dict) -> str:
    """A district of the destination city the user named in the request (“福田”); prefers one next to 住/酒店/民宿."""
    text = req.get("raw_text") or ""
    names = DISTRICTS.get(req.get("dest_city") or req.get("city") or "", [])
    hits = [(m.start(), d) for d in names for m in re.finditer(re.escape(d), text)]
    if not hits:
        return ""
    near = [d for pos, d in hits if re.search(r"住|酒店|宿|民宿", text[max(0, pos - 12): pos + len(d) + 12])]
    return (near or [d for _, d in sorted(hits)])[0]


def search_hotel(cli, centre: tuple[float, float]) -> dict | None:
    """Best-weighted hotel with rating >= 3.8 within 3 km of `centre`."""
    try:
        hot = cli.place_around(centre[0], centre[1], types=HOTEL_TYPES, radius=HOTEL_RADIUS_M, page_size=10, sortrule="weight")
    except A.AmapError:
        return None
    hot = [h for h in hot if h["lng"] is not None and h.get("rating") and h["rating"] >= 3.8]
    return hot[0] if hot else None
STAY_BY_TYPE = [("博物馆", 90), ("美术馆", 75), ("展览", 75), ("公园", 75), ("风景名胜", 75), ("购物", 60), ("街", 60)]
PREF_QUERIES: dict[str, list[str]] = {
    "photography": ["观景台", "历史文化街区", "地标建筑"],
    "citywalk": ["历史文化街区", "步行街"],
    "history": ["历史建筑", "古迹"],
    "couple": ["江景", "夜景"],
    "family": ["公园", "乐园"],
    "shopping": ["购物中心", "步行街"],
    "nightview": ["夜景", "观景台"],
    "christmas": ["圣诞", "灯饰 打卡"],
    "nature": ["公园", "湿地"],
    "museum": ["博物馆", "美术馆"],
    "food": [],
}
PREF_TYPE_HINT: dict[str, tuple[str, ...]] = {
    "photography": ("风景名胜", "历史", "建筑", "观景", "塔"), "citywalk": ("街", "风景名胜", "历史"),
    "history": ("历史", "古迹", "名胜", "博物馆", "纪念"), "couple": ("风景名胜", "江", "夜景", "公园"),
    "family": ("公园", "乐园", "动物", "博物馆"), "shopping": ("购物", "商场", "街"),
    "nightview": ("夜景", "观景", "塔", "江"), "christmas": ("圣诞", "购物", "灯", "商场", "广场"),
    "nature": ("公园", "湿地", "山", "海", "植物"), "museum": ("博物馆", "美术馆", "展览"),
}
BAD_NAME = re.compile(r"停车|出入口|入口|出口|售票|游客中心|洗手间|厕所|服务区|公交|地铁站|站台|\(.*[东西南北]门\)|分店|办公|管理处|物业|酒店|宾馆|民宿|银行|医院|学校")
MEAL_WINDOWS = [("11:30", "13:30"), ("17:30", "19:30")]
RAIL_CODES = {"广州南": "IZQ", "深圳北": "IOQ", "香港西九龙": "XJA", "广州": "GZQ", "广州东": "GGQ", "深圳": "SZQ",
              "北京南": "VNP", "北京": "BJP", "上海虹桥": "AOH", "上海": "SHH", "杭州东": "HGH", "南京南": "NKH", "武汉": "WHN",
              "长沙南": "CWQ"}


# ----------------------------------------------------------------- helpers
def dist_m(a: dict, b: dict) -> float:
    return A.haversine_m(a["lng"], a["lat"], b["lng"], b["lat"])


def _name_sim(a: str, b: str) -> float:
    a, b = re.sub(r"[\s()（）]", "", a), re.sub(r"[\s()（）]", "", b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.85 * min(len(a), len(b)) / max(len(a), len(b)) + 0.15
    common = len(set(a) & set(b))
    return common / max(len(set(a)), len(set(b)))


def _hm_to_str(h: int, m: int) -> str:
    return f"{h:02d}:{m:02d}"


def _norm_clock(s: str, is_end: bool = False) -> str:
    h, m = map(int, s.split(":"))
    if h >= 24 or (is_end and h == 24):
        return "23:59"
    return _hm_to_str(h, m)


def _windows_in(text: str) -> list[list[str]]:
    return [[_norm_clock(a), _norm_clock(b, True)] for a, b in re.findall(r"(\d{1,2}:\d{2})\s*[-~–—至]\s*(\d{1,2}:\d{2})", text)]


def _weekday_set(spec: str) -> set[int]:
    spec = spec.strip()
    if not spec:
        return set(range(7))
    days: set[int] = set()
    for rng in re.finditer(r"周([一二三四五六日天])\s*(?:至|到|-|~)\s*周?([一二三四五六日天])", spec):
        a, b = WEEKDAY[rng.group(1)], WEEKDAY[rng.group(2)]
        days |= set(range(a, b + 1)) if a <= b else set(list(range(a, 7)) + list(range(0, b + 1)))
    spec2 = re.sub(r"周[一二三四五六日天]\s*(?:至|到|-|~)\s*周?[一二三四五六日天]", "", spec)
    for one in re.finditer(r"周([一二三四五六日天])", spec2):
        days.add(WEEKDAY[one.group(1)])
    if "周末" in spec:
        days |= {5, 6}
    if "工作日" in spec:
        days |= set(range(5))
    if "每天" in spec or "每日" in spec or "全天" in spec:
        days |= set(range(7))
    return days or set(range(7))


def _intersect(a: list[tuple[int, int]], b: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out = []
    for x0, x1 in a:
        for y0, y1 in b:
            lo, hi = max(x0, y0), min(x1, y1)
            if lo < hi:
                out.append((lo, hi))
    return sorted(out)


def _to_min(s: str) -> int:
    h, m = map(int, s.split(":"))
    return h * 60 + m


def parse_open_hours(poi: dict, trip_dates: list[date]) -> dict:
    """AMap business.opentime_week/today -> CONTRACT open_hours. 'verified' only if AMap data covers every trip weekday."""
    week, today = poi.get("opentime_week", ""), poi.get("opentime_today", "")
    raw = week or today
    if not raw:
        return {"text": "营业时间未知", "windows": [], "status": "unknown"}
    if re.search(r"24\s*小时|全天", raw):
        return {"text": raw, "windows": [["00:00", "23:59"]], "status": "verified"}
    if not week:
        return {"text": f"{today}（高德查询当日数据，行程日期未核验）", "windows": [], "status": "unknown"}
    per_weekday: dict[int, list[list[str]]] = {}
    for seg in re.split(r"[；;\n]", week):
        wins = _windows_in(seg)
        if not wins:
            continue
        prefix = re.split(r"\d{1,2}:\d{2}", seg, maxsplit=1)[0]
        for d in _weekday_set(prefix):
            per_weekday.setdefault(d, []).extend(wins)
    weekdays = sorted({d.weekday() for d in trip_dates}) or [0]
    if not per_weekday or any(d not in per_weekday for d in weekdays):
        return {"text": week, "windows": [], "status": "unknown"}
    cur = None
    for d in weekdays:
        iv = [(_to_min(a), _to_min(b) if _to_min(b) > _to_min(a) else _to_min(b) + 1440) for a, b in per_weekday[d]]
        cur = sorted(iv) if cur is None else _intersect(cur, sorted(iv))
    if not cur:
        return {"text": week, "windows": [], "status": "unknown"}
    def m2s(m: int, end: bool = False) -> str:
        if end and m == 1440:
            return "23:59"
        m %= 1440
        return _hm_to_str(m // 60, m % 60)

    wins = [[m2s(a), m2s(b, True)] for a, b in cur]
    return {"text": week, "windows": wins, "status": "verified"}


def stay_for(poi: dict, must: bool = False) -> int:
    t = poi.get("type", "") + poi.get("name", "")
    for key, v in STAY_BY_TYPE:
        if key in t:
            return v + (15 if must else 0)
    return 60 + (15 if must else 0)


def make_place(poi: dict, pid: str, category: str, travelers: int, trip_dates: list[date], utility: float,
               tags: list[str], stay_min: int | None = None) -> dict:
    cost = poi.get("cost")
    return {
        "id": pid, "name": poi["name"], "amap_id": poi.get("amap_id") or "",
        "lng": poi["lng"], "lat": poi["lat"], "address": poi.get("address", ""),
        "category": category,
        "open_hours": parse_open_hours(poi, trip_dates),
        "stay_min": stay_min if stay_min is not None else (60 if category == "food" else stay_for(poi)),
        "utility": round(utility, 3),
        "cost_cny": round(cost * travelers, 1) if (cost is not None and category in ("food", "sight")) else (0 if category in ("home", "station") else None),
        "intro": "", "why": "", "photo": None,
        "image": ({"url": poi["photo_url"], "source": "高德 POI 图片", "license": "高德 POI 图片，仅作展示"} if poi.get("photo_url") else None),
        "tags": tags, "rating": poi.get("rating"), "alternatives": [],
        "citycode": poi.get("citycode", ""), "adcode": poi.get("adcode", ""), "district": poi.get("adname", ""),
        "amap_type": poi.get("type", ""), "business_area": poi.get("business_area", ""), "amap_tags": poi.get("tags", ""),
    }


def _slug(prefix: str, poi: dict) -> str:
    return f"{prefix}_{poi.get('amap_id') or abs(hash(poi['name'])) % 10**8}"


# ----------------------------------------------------------------- resolve
def resolve(name: str, city: str | None, near: tuple[float, float] | None = None, types: str | None = None,
            limit_city: bool = True, prefer_scenic: bool = False) -> dict | None:
    """Best AMap POI for a user-typed name (keyword search, then input tips). Verified by name similarity.

    prefer_scenic: for "must visit" names, prefer the real attraction POI (typecode 11xxxx, has rating/hours/photos)
    over a bare place-name hotspot (typecode 19xxxx) with the same name.
    """
    cli = A.get_client()
    best, score = None, 0.0
    for cty in ([city] if city else [None]):
        try:
            pois = cli.place_text(name, cty, types=types, page_size=8, city_limit=limit_city)
        except A.AmapError:
            pois = []
        for rank, p in enumerate(pois):
            if p["lng"] is None:
                continue
            s = _name_sim(name, p["name"]) - 0.02 * rank
            if p.get("rating"):
                s += 0.02
            if prefer_scenic:
                if p.get("typecode", "").startswith("11") and _name_sim(name, p["name"]) >= 0.6:
                    s += 0.3
                elif p.get("typecode", "").startswith("19"):
                    s -= 0.1
            if near:
                s -= min(0.2, A.haversine_m(near[0], near[1], p["lng"], p["lat"]) / 100000)
            if s > score:
                best, score = p, s
    if best and score >= 0.45:
        return best
    try:
        for tip in cli.input_tips(name, city)[:3]:
            if _name_sim(name, tip["name"]) >= 0.5 and tip["amap_id"]:
                return {"amap_id": tip["amap_id"], "name": tip["name"], "lng": tip["lng"], "lat": tip["lat"], "address": tip["address"],
                        "type": "", "typecode": tip["typecode"], "citycode": "", "adcode": "", "adname": tip["district"],
                        "rating": None, "cost": None, "opentime_today": "", "opentime_week": "", "tags": "", "photo_url": "",
                        "business_area": "", "parent": "", "cityname": "", "distance": None}
    except A.AmapError:
        pass
    return best if best and score >= 0.3 else None


def _station_pois(name: str, cli: A.AmapClient) -> dict | None:
    nm = name if name.endswith("站") else name + "站"
    try:
        pois = cli.place_text(nm, None, types="150200", page_size=5, city_limit=False)
    except A.AmapError:
        pois = []
    pois = [p for p in pois if p["lng"] is not None]
    if not pois:
        try:
            pois = [p for p in cli.place_text(nm, None, page_size=5, city_limit=False) if p["lng"] is not None]
        except A.AmapError:
            pois = []
    if not pois:
        return None
    pois.sort(key=lambda p: -_name_sim(name, p["name"].replace("站", "")))
    return pois[0]


def rail_url(frm: str, to: str, day: str) -> str:
    def part(n: str) -> str:
        c = RAIL_CODES.get(n.rstrip("站"))
        return f"{n.rstrip('站')},{c}" if c else n.rstrip("站")
    return f"https://kyfw.12306.cn/otn/leftTicket/init?linktypeid=dc&fs={part(frm)}&ts={part(to)}&date={day}&flag=N,N,Y"


def tickets_to_fixed(tickets: list[dict], places: dict, cli: A.AmapClient, travelers: int, trip_dates: list,
                     stats: dict, unverified: list) -> list[dict]:
    """Tickets -> station Places (verified through AMap POI, added to `places`) + locked ticket items."""
    fixed: list[dict] = []
    for t in tickets:
        pair = []
        for nm in (t["from"], t["to"]):
            poi = next(((pid, p) for pid, p in places.items() if p["category"] == "station" and p.get("name_query") == nm), None)
            if poi:
                pair.append(poi[0])
                continue
            sp = _station_pois(nm, cli)
            stats["queries"] = stats.get("queries", 0) + 1
            if not sp:
                unverified.append(f"车站“{nm}”未能经高德核验")
                pair.append(None)
                continue
            pid = _slug("st", sp)
            if pid not in places:
                places[pid] = make_place(sp, pid, "station", travelers, trip_dates, 0.0, [], stay_min=0)
                places[pid]["name_query"] = nm
                places[pid]["open_hours"] = parse_open_hours(sp, trip_dates)
                places[pid]["intro"] = f"{sp['name']}（高德 POI 核验）"
            pair.append(pid)
        if None in pair:
            continue
        a, b = places[pair[0]], places[pair[1]]
        auto = t.get("source") == "12306_public"
        note = t.get("note") or ("用户导入车次，未经 12306 核验" if t.get("source") == "user_input" else "12306 公开时刻表自动选车，余票未核验")
        fixed.append({
            "id": f"fx_{t['id']}", "kind": "ticket", "place_id": pair[0], "from_place_id": pair[0], "to_place_id": pair[1],
            "ticket_id": t["id"],
            "ticket": {**t, "from_place_id": pair[0], "to_place_id": pair[1]},
            "start": t["depart"], "end": t["arrive"], "locked": True, "status": "planned", "leg": None,
            "note": f"{t['code']} {t['from']}→{t['to']}｜{note}",
            "ride": {"mode": "railway", "minutes": int((datetime.fromisoformat(t["arrive"]) - datetime.fromisoformat(t["depart"])).total_seconds() // 60),
                     "meters": int(dist_m(a, b)), "cost_cny": None, "source": "user_ticket",
                     "summary": f"{t['code']} {t['from']}→{t['to']}", "polyline": [[a["lng"], a["lat"]], [b["lng"], b["lat"]]]},
        })
        if auto:
            unverified.append(f"车次 {t['code']}（{t['from']}→{t['to']} {t['depart'][5:10]} {t['depart'][11:]}）时刻来自 12306 公开查询，余票与票价未核验，购票请到 12306：{rail_url(t['from'], t['to'], t['depart'][:10])}")
        else:
            unverified.append(f"车次 {t['code']}（{t['from']}→{t['to']} {t['depart'][5:10]} {t['depart'][11:]}）来自用户输入，余票与时刻需在 12306 核实：{rail_url(t['from'], t['to'], t['depart'][:10])}")
        stats["tickets"] = stats.get("tickets", 0) + 1
    return fixed


# ----------------------------------------------------------------- main builder
def build_pool(req: dict, say=lambda msg: None) -> dict:
    """Returns {"places","home_id","origin_id","must","candidates","fixed","meal_windows","unverified","stats","notes"}."""
    cli = A.get_client()
    travelers = int(req.get("travelers") or 1)
    days = int(req.get("days") or 1)
    d0 = date.fromisoformat(req["date_start"])
    trip_dates = [d0 + timedelta(days=i) for i in range(days)]
    city = req.get("city") or req.get("origin_city") or ""
    prefs = req.get("preferences") or []
    pace = req.get("pace") or "normal"
    places: dict[str, dict] = {}
    notes: list[str] = []
    unverified: list[str] = []
    stats = {"poi_seen": 0, "queries": 0, "must_verified": 0, "avoided": 0}

    # ---- home / origin
    def home_place(pid: str, spot: dict, label: str) -> dict:
        near = (spot["lng"], spot["lat"])
        poi = resolve(spot["name"], req.get("origin_city") or city, near=near)
        if poi and poi["lng"] is not None and A.haversine_m(near[0], near[1], poi["lng"], poi["lat"]) > 6000:
            poi = None
        base = poi or {"name": spot["name"], "amap_id": "", "lng": spot["lng"], "lat": spot["lat"], "address": "", "type": "",
                       "typecode": "", "citycode": req.get("origin_citycode", ""), "adcode": "", "adname": "", "rating": None,
                       "cost": None, "opentime_today": "", "opentime_week": "", "tags": "", "photo_url": "", "business_area": ""}
        base = dict(base, name=spot["name"], lng=spot["lng"], lat=spot["lat"])
        if not base.get("citycode"):
            base["citycode"] = req.get("origin_citycode", "")
        p = make_place(base, pid, "home", travelers, trip_dates, 0.0, [], stay_min=0)
        p["open_hours"] = {"text": "出发/返回地点", "windows": [["00:00", "23:59"]], "status": "verified"}
        p["intro"] = f"{label}：{spot['name']}"
        if not p["amap_id"]:
            unverified.append(f"{label}“{spot['name']}”只做了高德地理编码，没有匹配到高德 POI")
        return p

    origin, home = req["origin"], req["home"]
    places["p_home"] = home_place("p_home", home, "返回地点")
    if (origin["name"], round(origin["lng"], 4), round(origin["lat"], 4)) == (home["name"], round(home["lng"], 4), round(home["lat"], 4)):
        origin_id = "p_home"
    else:
        places["p_origin"] = home_place("p_origin", origin, "出发地点")
        origin_id = "p_origin"
    say("出发/返回地点已确认")

    # ---- search centre
    centre = None
    dest_city = req.get("dest_city") or ""
    if dest_city:
        try:
            g = cli.geocode(dest_city, dest_city)
            centre = (g["lng"], g["lat"]) if g else None
        except A.AmapError:
            centre = None
    if not centre:
        centre = (home["lng"], home["lat"])

    # ---- must-visit
    must_ids: list[str] = []
    avoid = [a for a in (req.get("avoid") or []) if a]
    for name in req.get("must_visit") or []:
        poi = resolve(name, city, near=centre, limit_city=True, prefer_scenic=True)
        stats["queries"] += 1
        if not poi or poi["lng"] is None:
            notes.append(f"必去点“{name}”在高德中没有找到，已忽略")
            unverified.append(f"必去点“{name}”未能经高德核验，未加入行程")
            continue
        pid = _slug("p", poi)
        if pid in places:
            continue
        pl = make_place(poi, pid, "food" if poi.get("typecode", "").startswith("05") else "sight", travelers, trip_dates, 1.0,
                        [t for t in prefs if t != "food"][:3] + ["must"], stay_min=stay_for(poi, must=True))
        pl["name_query"] = name
        places[pid] = pl
        must_ids.append(pid)
        stats["must_verified"] += 1
    say(f"必去点核验 {stats['must_verified']}/{len(req.get('must_visit') or [])}")
    if must_ids:
        centre = (places[must_ids[0]]["lng"], places[must_ids[0]]["lat"])

    # ---- preference sights
    want_food = True
    food_n = 4 if days == 1 else 5
    sight_cap = SIGHT_MAX_TOTAL - food_n
    per_day = {"relaxed": 4, "normal": 5, "intense": 6}[pace]
    sight_target = min(sight_cap, len(must_ids) + per_day * days)
    pool: dict[str, dict] = {}
    pref_list = [p for p in prefs if p != "food"][:4] or ["citywalk"]
    for pref in pref_list:
        for kw in PREF_QUERIES.get(pref, [])[:2]:
            q = kw if kw in city else f"{kw}"
            try:
                pois = cli.place_text(q, city, page_size=12)
            except A.AmapError:
                continue
            stats["queries"] += 1
            for p in pois:
                stats["poi_seen"] += 1
                if p["lng"] is None or not p["name"]:
                    continue
                key = p["amap_id"] or p["name"]
                e = pool.setdefault(key, {"poi": p, "prefs": set(), "hits": 0})
                e["prefs"].add(pref)
                e["hits"] += 1

    def sight_ok(p: dict) -> bool:
        t = p.get("type", "")
        code = p.get("typecode", "")
        if BAD_NAME.search(p["name"]) or code.startswith(("05", "10", "15", "17", "18", "19", "20", "12", "13")):
            return False
        if p.get("parent") and not code.startswith("11"):
            return False
        return code.startswith("11") or any(k in t for k in ("博物馆", "美术馆", "展览馆", "纪念馆", "购物", "步行街", "商业街")) \
            or (code.startswith("14") and any(k in t for k in ("博物", "美术", "展", "纪念")))

    def avoided(p: dict) -> bool:
        return any(a in p["name"] or p["name"] in a for a in avoid)

    scored = []
    for key, e in pool.items():
        p = e["poi"]
        if not sight_ok(p):
            continue
        if avoided(p):
            stats["avoided"] += 1
            continue
        rating = p.get("rating")
        r_norm = (rating - 3.0) / 2.0 if rating else 0.35
        r_norm = max(0.1, min(1.0, r_norm))
        hint_hits = sum(1 for pr in e["prefs"] if any(h in p.get("type", "") + p["name"] + p.get("tags", "") for h in PREF_TYPE_HINT.get(pr, ())))
        match = 1 + 0.35 * len(e["prefs"]) + 0.25 * hint_hits + 0.1 * (e["hits"] - 1)
        dkm = A.haversine_m(centre[0], centre[1], p["lng"], p["lat"]) / 1000
        prox = 1 / (1 + dkm / 6)
        scored.append((r_norm * match * (0.6 + 0.4 * prox), key, e))
    scored.sort(key=lambda x: -x[0])
    chosen: list[tuple[float, dict, set]] = []
    kind_count: dict[str, int] = {}

    def kind_key(p: dict) -> str:
        return re.sub(r"[()（）\s]|[A-Za-z0-9]", "", p["name"])[-3:]

    # greedy pick with a diversity discount: the 2nd "…历史文化街区" counts less than a first "…公园"
    remaining = list(scored)
    while remaining and len(chosen) + len(must_ids) < sight_target:
        remaining.sort(key=lambda x: -x[0] * (0.78 ** kind_count.get(kind_key(x[2]["poi"]), 0)))
        sc, key, e = remaining.pop(0)
        sc = sc * (0.78 ** kind_count.get(kind_key(e["poi"]), 0))
        p = e["poi"]
        clash = False
        for other in list(places.values()) + [c[1] for c in chosen]:
            if A.haversine_m(p["lng"], p["lat"], other["lng"], other["lat"]) < 300 and _name_sim(p["name"], other["name"]) >= 0.34:
                clash = True
                break
        if clash:
            continue
        kind_count[kind_key(p)] = kind_count.get(kind_key(p), 0) + 1
        chosen.append((sc, p, e["prefs"]))
    top = max((c[0] for c in chosen), default=1.0) or 1.0
    cand_ids: list[str] = []
    for sc, p, pr in chosen:
        pid = _slug("p", p)
        if pid in places:
            continue
        util = 0.35 + 0.6 * sc / top
        places[pid] = make_place(p, pid, "sight", travelers, trip_dates, min(util, 0.95), sorted(pr))
        cand_ids.append(pid)
    say(f"景点候选 {len(cand_ids)} 个（必去 {len(must_ids)} 个）")

    # ---- restaurants near the route
    sights = [places[i] for i in must_ids + cand_ids]
    anchors: list[dict] = []
    for s in sorted(sights, key=lambda s: -(s.get("utility") or 0)):
        if all(dist_m(s, a) > 1800 for a in anchors):
            anchors.append(s)
        if len(anchors) >= 3:
            break
    if not anchors:
        anchors = [{"lng": centre[0], "lat": centre[1]}]
    food_pool: dict[str, tuple[float, dict]] = {}
    budget = req.get("budget_cny")
    meal_cap = (budget / max(travelers, 1) / max(days, 1) / 2.5) if budget else None
    for an in anchors:
        try:
            pois = cli.place_around(an["lng"], an["lat"], types="050100|050200", radius=1500, page_size=20, sortrule="weight")
        except A.AmapError:
            continue
        stats["queries"] += 1
        for p in pois:
            stats["poi_seen"] += 1
            if p["lng"] is None or not p.get("rating") or p["rating"] < 3.8 or BAD_NAME.search(p["name"]) or avoided(p):
                continue
            if p.get("parent") and p.get("distance") is None:
                pass
            d = (p.get("distance") or A.haversine_m(an["lng"], an["lat"], p["lng"], p["lat"])) / 1000
            score = (p["rating"] - 3.0) * (1 + (0.25 if "food" in prefs else 0)) / (1 + d / 1.2)
            if meal_cap and p.get("cost") and p["cost"] > meal_cap * 2:
                score *= 0.5
            if not p.get("opentime_week") and not p.get("opentime_today"):
                score *= 0.8
            key = p["amap_id"] or p["name"]
            if key not in food_pool or food_pool[key][0] < score:
                food_pool[key] = (score, p)
    foods = sorted(food_pool.values(), key=lambda x: -x[0])
    food_ids: list[str] = []
    for sc, p in foods:
        if len(food_ids) >= food_n:
            break
        if any(A.haversine_m(p["lng"], p["lat"], places[f]["lng"], places[f]["lat"]) < 120 for f in food_ids):
            continue
        pid = _slug("f", p)
        places[pid] = make_place(p, pid, "food", travelers, trip_dates, 0.5 + min(0.4, sc / 4), ["food"], stay_min=60)
        food_ids.append(pid)
    say(f"餐厅候选 {len(food_ids)} 个")
    if not food_ids:
        notes.append("周边没有检索到合适的餐厅，行程不会安排正餐")

    # ---- tickets -> station places + locked ticket items
    fixed: list[dict] = tickets_to_fixed(req.get("tickets") or [], places, cli, travelers, trip_dates, stats, unverified)
    if dest_city and not fixed:
        unverified.append(f"{dest_city}：高德公交接口不返回高铁班次，未提供车次，请自行在 12306 查询：{rail_url(req['origin']['name'], dest_city, req['date_start'])}")

    # ---- hotel for overnight stays
    nights = days - 1
    hotel_mode = ""
    if nights >= 1:
        # centre of the hotel search: 1) the area the user named ("福田"); 2) else the arrival station for now, and the
        # pipeline moves it to the midpoint of day-1's last sight and day-2's first sight once a first plan exists
        hotel_center, hotel_mode, hotel_label = centre, "station", ""
        arr_station = next((places[f["to_place_id"]] for f in fixed if f["end"][:10] == req["date_start"]), None)
        if arr_station:
            hotel_center = (arr_station["lng"], arr_station["lat"])
        area = req.get("hotel_area") or hotel_area_of(req)
        if area:
            try:
                g = cli.geocode(f"{dest_city or city}{area}", dest_city or city)
            except A.AmapError:
                g = None
            if g:
                hotel_center, hotel_mode, hotel_label = (g["lng"], g["lat"]), "area", area
            else:
                notes.append(f"需求提到的酒店区域“{area}”没能在高德地理编码，改用到达站周边")
        if hotel_mode != "area":
            hotel_mode = "midpoint"
        h = search_hotel(cli, hotel_center)
        if h:
            pid = _slug("h", h)
            pl = make_place(h, pid, "hotel", travelers, trip_dates, 0.0, [], stay_min=600)
            pl["open_hours"] = {"text": "住宿，入住时间以订单为准", "windows": [], "status": "unknown"}
            pl["intro"] = f"{h['name']}：高德检索到的评分较高酒店，仅作示意，价格与房态需自行核实"
            pl["cost_cny"] = None
            places[pid] = pl
            unverified.append(f"酒店“{h['name']}”价格和房态未核验，仅作住宿位置示意")
            if hotel_label:
                notes.append(f"酒店按需求里的“{hotel_label}”检索：以该区域中心为圆心 3 km 内评分最高的一家")
            for n in range(nights):
                day = d0 + timedelta(days=n)
                nxt = day + timedelta(days=1)
                fixed.append({"id": f"fx_hotel_{n + 1}", "kind": "hotel", "place_id": pid,
                              "start": f"{day.isoformat()}T21:30", "end": f"{nxt.isoformat()}T08:30", "locked": True,
                              "status": "planned", "leg": None, "note": "住宿（示意，需自行预订）"})
        else:
            notes.append("没有检索到可用酒店，过夜安排留空")
            unverified.append("过夜住宿未安排：高德周边未检索到评分合格的酒店")

    # ---- alternatives
    for cat in ("sight", "food"):
        ids = [i for i, p in places.items() if p["category"] == cat]
        for i in ids:
            near = sorted((j for j in ids if j != i), key=lambda j: dist_m(places[i], places[j]))[:2]
            places[i]["alternatives"] = near

    # ---- meal windows (ISO, absolute) only where a meal can physically fit
    windows = meal_windows_for(req, fixed, bool(food_ids))

    return {"places": places, "home_id": "p_home", "origin_id": origin_id, "must": must_ids, "candidates": cand_ids + food_ids,
            "food_ids": food_ids, "sight_ids": cand_ids, "fixed": fixed, "meal_windows": windows, "unverified": unverified,
            "stats": stats, "notes": notes, "hotel_mode": hotel_mode,
            "hotel_id": next((f["place_id"] for f in fixed if f["kind"] == "hotel"), None)}


def meal_windows_for(req: dict, fixed: list[dict], has_food: bool = True) -> list[list[str]]:
    """Meal windows (ISO, absolute) only where a meal can physically fit between the locked items."""
    d0 = date.fromisoformat(req["date_start"])
    start_dt = datetime.fromisoformat(req["earliest_depart"])
    end_dt = datetime.fromisoformat(req["latest_home"])
    free = _free_intervals(start_dt, end_dt, fixed)
    windows: list[list[str]] = []
    for n in range(int(req.get("days") or 1)):
        day = (d0 + timedelta(days=n)).isoformat()
        for a, b in MEAL_WINDOWS:
            wa, wb = datetime.fromisoformat(f"{day}T{a}"), datetime.fromisoformat(f"{day}T{b}")
            for fa, fb in free:
                if max(wa, fa + timedelta(minutes=45)) + timedelta(minutes=45) <= min(wb, fb - timedelta(minutes=45)):
                    windows.append([wa.isoformat(timespec="minutes"), wb.isoformat(timespec="minutes")])
                    break
    return windows if has_food else []


def _free_intervals(start: datetime, end: datetime, fixed: list[dict]) -> list[tuple[datetime, datetime]]:
    out, cur = [], start
    for f in sorted(fixed, key=lambda f: f["start"]):
        fs, fe = datetime.fromisoformat(f["start"]), datetime.fromisoformat(f["end"])
        if fs > cur:
            out.append((cur, fs))
        cur = max(cur, fe)
    if end > cur:
        out.append((cur, end))
    return out


# ----------------------------------------------------------------- narrative (LLM batch + templates)
def _template_photo(p: dict, prefs: list[str]) -> dict:
    t = p.get("amap_type", "") + p["name"]
    if "博物馆" in t or "美术馆" in t or "展" in t:
        tips, focal, best = "室内光线偏暗，用大光圈定焦镜头，先确认馆内是否允许摄影；留意展厅线条与对称构图", "35mm f/1.8", "开馆后人少的时段"
    elif "街" in t or "历史" in t or "古" in t:
        tips, focal, best = "沿街巷线条做引导线，把建筑立面与行人放进同一画面；侧逆光更有质感", "24-70mm", "16:00-17:30"
    elif "公园" in t or "湿地" in t or "山" in t:
        tips, focal, best = "借水面倒影与树木做框景，用长焦压缩层次；清晨或傍晚光线柔和", "70-200mm", "07:30-09:00 或 16:30-17:30"
    elif "观景" in t or "塔" in t or "夜景" in t or "江" in t or "海" in t:
        tips, focal, best = "日落后的蓝调时刻拍天际线，三脚架稳住长曝光，水面倒影作前景", "16-35mm", "日落前后 17:15-18:30"
    else:
        tips, focal, best = "先找地标的主视角，再用细节与人文场景做补充；人多时用长焦截取局部", "24-70mm", "16:00-17:30"
    if "christmas" in prefs:
        tips += "；圣诞灯饰在天色转暗后更出效果"
    return {"tips": tips, "focal": focal, "best_time": best, "evidence": "inferred"}


def _template_text(p: dict, prefs: list[str]) -> tuple[str, str]:
    kind = (p.get("amap_type") or "").split(";")[-1] or {"food": "餐厅", "sight": "景点"}.get(p["category"], "")
    area = p.get("business_area") or p.get("district") or ""
    intro = f"{p['name']}，{('位于' + area + '，') if area else ''}高德归类为“{kind}”" + (f"，评分 {p['rating']}" if p.get("rating") else "") + "。"
    hit = [PREF_LABEL[x] for x in p.get("tags", []) if x in PREF_LABEL]
    if p["category"] == "food":
        why = "位于行程动线附近，用餐时间不绕路" + (f"；高德评分 {p['rating']}" if p.get("rating") else "")
    elif hit:
        why = "与你的偏好“" + "、".join(hit) + "”相符" + (f"，高德评分 {p['rating']}" if p.get("rating") else "")
    else:
        why = "必去点" if "must" in p.get("tags", []) else "评分较高、与路线顺路的候选点"
    if "must" in p.get("tags", []):
        why = "你指定的必去点；" + why
    return intro, why


def enrich(places: dict[str, dict], req: dict) -> dict:
    """One batched LLM call for intro / why / photo advice; templates when the LLM is unavailable. Returns stats."""
    targets = [p for p in places.values() if p["category"] in ("sight", "food")]
    prefs = req.get("preferences") or []
    payload = [{"id": p["id"], "name": p["name"], "类别": p["category"], "高德类型": p.get("amap_type", ""),
                "地址": p.get("address", ""), "评分": p.get("rating"), "商圈": p.get("business_area", ""),
                "高德标签": p.get("amap_tags", "")} for p in targets]
    got: dict = {}
    if llm.llm_ready() and targets:
        prompt = f"""你是旅行规划师。为下面每个地点写简短中文内容。游客偏好：{[PREF_LABEL.get(x, x) for x in prefs]}；{req.get('travelers', 1)} 人；日期 {req.get('date_start')}。
只依据给出的地点信息和你确有把握的常识，不确定的不要写；不要编造票价、开放时间、历史年份。
输出 JSON：{{"<id>": {{"intro": "一句话介绍(<=40字)", "why": "和游客偏好的关系(<=40字)", "photo": {{"tips": "构图建议(<=60字，仅景点)", "focal": "建议焦段", "best_time": "HH:MM-HH:MM 最佳拍摄时段"}} }} }}
餐厅不需要 photo 字段。
地点：{payload}"""
        obj = llm.chat_json(prompt, tag="llm.enrich_places", timeout=170)
        if isinstance(obj, dict):
            got = obj
    used_llm = 0
    for p in targets:
        g = got.get(p["id"]) if isinstance(got.get(p["id"]), dict) else None
        t_intro, t_why = _template_text(p, prefs)
        intro = str(g.get("intro") or "").strip() if g else ""
        why = str(g.get("why") or "").strip() if g else ""
        p["intro"], p["why"] = intro or t_intro, why or t_why
        if g and intro and why:
            used_llm += 1
        if p["category"] == "sight":
            ph = g.get("photo") if g and isinstance(g.get("photo"), dict) else None
            tmpl = _template_photo(p, prefs)
            if ph and ph.get("tips"):
                bt = str(ph.get("best_time") or "")
                p["photo"] = {"tips": str(ph["tips"]), "focal": str(ph.get("focal") or tmpl["focal"]),
                              "best_time": bt if re.search(r"\d{1,2}:\d{2}\s*[-–—~至]\s*\d{1,2}:\d{2}", bt) else tmpl["best_time"],
                              "evidence": "inferred"}
            else:
                p["photo"] = tmpl
    return {"targets": len(targets), "llm_items": used_llm, "templated": len(targets) - used_llm}
