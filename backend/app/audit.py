"""POST /api/audit: parse a pasted itinerary (text) into places + times, verify with AMap, run the harness, return a TripPlan.

The pasted times are kept as written (including the travel times the text claims, tagged source="estimate"), so the harness's
first round shows what is wrong with the original and later rounds show the repair. Nothing is invented: a stop AMap cannot
find is dropped and listed in `unverified`; a time that is missing is taken from the place's default stay.
"""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta

from . import candidates as C
from . import llm, matrix as M, parser as P, store
from .photos import enrich_photos
from .tools import amap as A

LINE = re.compile(r"^\W*(?P<h1>\d{1,2})\s*[:：点时]\s*(?P<m1>\d{2})?"
                  r"(?:\s*[-–—~～至到]+\s*(?P<h2>\d{1,2})\s*[:：点时]\s*(?P<m2>\d{2})?)?\s*[，,:：\s]*(?P<rest>.+)$")
SKIP_WORDS = ("回到", "到家", "返回", "出发", "回家", "返程", "抵达琶洲")
MEAL_WORDS = ("午餐", "晚餐", "早餐", "午饭", "晚饭", "早茶", "用餐", "吃饭", "宵夜")


def _hm(h: str, m: str | None) -> str:
    return f"{int(h):02d}:{int(m or 0):02d}"


def _rules_stops(text: str) -> list[dict]:
    stops = []
    for raw in text.splitlines():
        m = LINE.match(raw.strip())
        if not m:
            continue
        rest = m.group("rest").strip()
        if any(w in rest[:8] for w in SKIP_WORDS):
            continue
        claimed = None
        c = re.search(r"(?:约|大约|步行|地铁|打车|车程|公交)[^，,；;。)）]{0,6}?(\d{1,3})\s*分钟", rest)
        if c:
            claimed = int(c.group(1))
        meal = any(w in rest for w in MEAL_WORDS)
        body = re.sub(r"^(?:" + "|".join(MEAL_WORDS) + r")\s*[:：，,\s]+", "", rest)       # "午餐：陈添记（西关）" -> "陈添记（西关）"
        name = re.split(r"[（(，,；;。:：]|\s-\s", body)[0].strip()
        name = re.sub(r"^(参观|游览|打卡|前往|到|去|逛)+", "", name).strip(" ·、")
        if len(name) < 2:
            continue
        stops.append({"name": name, "start": _hm(m.group("h1"), m.group("m1")),
                      "end": _hm(m.group("h2"), m.group("m2")) if m.group("h2") else None,
                      "kind": "meal" if meal else "visit", "claimed_min": claimed})
    return stops


def _llm_stops(text: str) -> list[dict] | None:
    obj = llm.chat_json(
        "把下面这段行程文字拆成按时间排序的到访点。只输出文字里明确写出的，不要补充：\n" + text +
        '\n输出 {"stops":[{"name":"地点名","start":"HH:MM","end":"HH:MM或null","kind":"visit或meal",'
        '"claimed_min":文字里写到达该点的路上用时（分钟，没写则null）}]}，不包含出发和回家。', tag="llm.audit_parse", timeout=120)
    out = []
    for s in (obj or {}).get("stops", []) if isinstance(obj, dict) else []:
        try:
            if not re.fullmatch(r"\d{1,2}:\d{2}", str(s["start"])):
                return None
            out.append({"name": str(s["name"]).strip(), "start": _hm(*str(s["start"]).split(":")),
                        "end": _hm(*str(s["end"]).split(":")) if s.get("end") and re.fullmatch(r"\d{1,2}:\d{2}", str(s["end"])) else None,
                        "kind": "meal" if s.get("kind") == "meal" else "visit",
                        "claimed_min": int(s["claimed_min"]) if s.get("claimed_min") not in (None, "") else None})
        except (KeyError, ValueError, TypeError):
            return None
    return out or None


def parse_stops(text: str) -> tuple[list[dict], str]:
    rules = _rules_stops(text)
    got = _llm_stops(text) if llm.llm_ready() else None
    # the rule parser is deterministic and tied to the text; use the LLM only when the rules found nothing
    if rules:
        return rules, "规则解析"
    if got:
        return got, "LLM 解析"
    return [], "无法解析"


def audit_text(text: str) -> dict:
    with store.tool_log_scope([]) as log:
        stops, how = parse_stops(text)
        if not stops:
            raise ValueError("没有从文字里识别出“时间 + 地点”的行程，请每行写成“09:00-10:30 沙面岛”这样的格式")
        req, meta = P.parse_request(text, use_llm=False)
        req = {k: v for k, v in req.items() if not k.startswith("_")}
        req["dest_city"] = ""                               # an audit checks one pasted day in one city; never treat a street name as a trip
        city = req["city"] = req.get("origin_city") or req.get("city") or ""
        d0 = date.fromisoformat(req["date_start"])
        travelers = int(req.get("travelers") or 1)
        places: dict[str, dict] = {}
        unverified: list[str] = []
        notes = [f"行程文字解析方式：{how}，识别 {len(stops)} 个到访点"]
        with M.travelers_scope(travelers):
            # home / origin
            home_poi = C.resolve(req["home"]["name"], req.get("origin_city") or city, near=(req["home"]["lng"], req["home"]["lat"]))
            base = dict(home_poi or {"name": req["home"]["name"], "amap_id": "", "address": "", "type": "", "typecode": "", "citycode": req.get("origin_citycode", ""),
                                     "adcode": "", "adname": "", "rating": None, "cost": None, "opentime_today": "", "opentime_week": "", "tags": "",
                                     "photo_url": "", "business_area": ""}, name=req["home"]["name"], lng=req["home"]["lng"], lat=req["home"]["lat"])
            places["p_home"] = C.make_place(base, "p_home", "home", travelers, [d0], 0.0, [], stay_min=0)
            places["p_home"]["open_hours"] = {"text": "出发/返回地点", "windows": [["00:00", "23:59"]], "status": "verified"}
            centre = (req["home"]["lng"], req["home"]["lat"])
            items, seq, prev_end = [], 0, None
            first_start = None
            for s in stops:
                poi = C.resolve(s["name"], city, near=centre)
                if not poi or poi["lng"] is None:
                    unverified.append(f"“{s['name']}”高德没有检索到，已从行程中剔除，请自行确认")
                    continue
                pid = next((k for k, p in places.items() if p.get("amap_id") and p["amap_id"] == poi["amap_id"]), None)
                if not pid:
                    pid = C._slug("p", poi)
                    cat = "food" if s["kind"] == "meal" or poi.get("typecode", "").startswith("05") else "sight"
                    pl = C.make_place(poi, pid, cat, travelers, [d0], 0.7, ["audit"])
                    pl["name_query"] = s["name"]
                    pl["intro"], pl["why"] = C._template_text(pl, req.get("preferences", []))
                    if cat == "sight":
                        pl["photo"] = C._template_photo(pl, req.get("preferences", []))
                    places[pid] = pl
                pl = places[pid]
                a = datetime.fromisoformat(f"{d0.isoformat()}T{s['start']}")
                if prev_end and a < prev_end - timedelta(hours=6):            # clock wrapped past midnight
                    a += timedelta(days=1)
                b = datetime.fromisoformat(f"{a.date().isoformat()}T{s['end']}") if s["end"] else a + timedelta(minutes=pl.get("stay_min", 60))
                if b <= a:
                    b = a + timedelta(minutes=pl.get("stay_min", 60))
                seq += 1
                leg = None
                if s["claimed_min"] is not None:
                    leg = {"mode": "transit", "minutes": s["claimed_min"], "meters": 0, "cost_cny": None, "source": "estimate",
                           "summary": f"原文写“约 {s['claimed_min']} 分钟”", "polyline": []}
                elif prev_end:
                    gap = int((a - prev_end).total_seconds() // 60)
                    leg = {"mode": "transit", "minutes": max(0, gap), "meters": 0, "cost_cny": None, "source": "estimate",
                           "summary": "原文未写路上时间，按前后两点的间隔推算", "polyline": []}
                items.append({"id": f"a_{seq:02d}", "kind": "meal" if pl["category"] == "food" else "visit", "place_id": pid,
                              "start": a.isoformat(timespec="minutes"), "end": b.isoformat(timespec="minutes"), "locked": False,
                              "status": "planned", "leg": leg, "note": ""})
                prev_end = b
                first_start = first_start or a
            if not items:
                raise ValueError("行程里的地点都没能经高德核验，无法审核")
            # home items: the text's start time, and the text's claim of when it gets home
            start0 = datetime.fromisoformat(req["earliest_depart"]) if meta.get("earliest_explicit") else \
                min(first_start - timedelta(minutes=30), datetime.fromisoformat(items[0]["start"]))
            if start0 > datetime.fromisoformat(items[0]["start"]):
                start0 = datetime.fromisoformat(items[0]["start"]) - timedelta(minutes=30)
            req["earliest_depart"] = start0.isoformat(timespec="minutes")
            home_in = {"id": "a_00", "kind": "home", "place_id": "p_home", "start": req["earliest_depart"], "end": req["earliest_depart"],
                       "locked": False, "status": "planned", "leg": None, "note": ""}
            last_end = datetime.fromisoformat(items[-1]["end"])
            home_out = {"id": f"a_{seq + 1:02d}", "kind": "home", "place_id": "p_home", "start": last_end.isoformat(timespec="minutes"),
                        "end": last_end.isoformat(timespec="minutes"), "locked": False, "status": "planned", "leg": None, "note": ""}
            all_items = [home_in] + items + [home_out]
            # legs the text never states: first leg and the way home are the text's implicit "zero minutes" -> mark as estimate too
            for it in (items[0], home_out):
                if it.get("leg") is None:
                    it["leg"] = {"mode": "transit", "minutes": 0, "meters": 0, "cost_cny": None, "source": "estimate",
                                 "summary": "原文未写路上时间", "polyline": []}
            if datetime.fromisoformat(req["latest_home"]) < last_end:
                req["latest_home"] = (last_end + timedelta(minutes=30)).isoformat(timespec="minutes")
                notes.append("原文没有写最晚到家时间，按行程结束后 30 分钟留出")
            days = []
            for it in all_items:
                dd = it["start"][:10]
                if not days or days[-1]["date"] != dd:
                    days.append({"date": dd, "items": []})
                days[-1]["items"].append(it)
            req["raw_text"] = text.strip()
            req["tickets"] = []
            title = f"{city or '行程'} · 粘贴行程审核"
            plan = {"trip_id": "audit-" + uuid.uuid4().hex[:8], "mode": "live", "title": title,
                    "subtitle": f"{travelers} 人 · 按原文时间核验并修复", "city": city, "created_at": store.now_iso(seconds=False),
                    "request": req, "places": places, "days": days, "metrics": {},
                    "constraints": {"must": [], "candidates": [k for k, p in places.items() if p["category"] in ("sight", "food")],
                                    "meal_windows": []},
                    "variant": "audit", "harness": {}, "tool_log": [], "unverified": unverified, "notes": notes, "audit": {"source_text": text.strip(), "stops": stops}}
            from . import pipeline
            plan = pipeline._run_harness(plan)
            pipeline.attach_drive(plan["days"], places, req["earliest_depart"])
            plan = enrich_photos(plan, log)
        plan["tool_log"] = list(log)[:400]
    store.save_trip(plan)
    return plan
