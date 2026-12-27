"""Freeze a named POI pool and parse the weekday and seasonal rules used for this trip."""
from __future__ import annotations

import re
from copy import deepcopy
from datetime import date

from backend.app.optimizer.common import clock, iso, minute
from experiments.amap_lite import DataError

WEEK = "一二三四五六日"
DAY = r"周[一二三四五六日天]"
RANGE = r"(?:至|到|[-~～—–])"
RULE = re.compile(
    rf"(?:(\d{{2}}-\d{{2}}){RANGE}(\d{{2}}-\d{{2}})\s*)?"
    rf"({DAY}(?:\s*(?:{RANGE}|[,，、])\s*{DAY})*)\s*")
TIME = re.compile(rf"(\d{{1,2}}:\d{{2}})\s*{RANGE}\s*(\d{{1,2}}:\d{{2}})")


def includes(value, start, end):
    return start <= value <= end if start <= end else value >= start or value <= end


def hours_for(text, day):
    day = date.fromisoformat(day)
    mmdd = day.strftime("%m-%d")
    rules = list(RULE.finditer(text))
    matches = []
    for i, rule in enumerate(rules):
        left, right, weekdays = rule.groups()
        if left and not includes(mmdd, left, right):
            continue
        choices = re.split(r"[,，、]", weekdays.replace("天", "日"))
        if not any(includes(day.weekday(), WEEK.index(s.strip()[1]), WEEK.index(s.strip()[-1]))
                   for s in choices):
            continue
        stop = rules[i+1].start() if i+1 < len(rules) else len(text)
        matches.append((bool(left), text[rule.end():stop].strip("；，, ")))
    if not rules and not re.search(r"周|星期|\d{2}-\d{2}", text):
        matches = [(False, text)]
    seasonal = any(specific for specific, _ in matches)
    matched = [body for specific, body in matches if specific == seasonal]
    windows = []
    closed = False
    for body in matched:
        if "全天关闭" in body or "休息" in body:
            closed = True
        elif "24小时营业" in body or "全天开放" in body:
            windows.append(["00:00", "24:00"])
        else:
            for left, right in TIME.findall(body):
                if clock(left) != clock(right):
                    windows.append([left.zfill(5), right.zfill(5)])
    status = "closed" if closed else "verified" if windows else "unknown"
    return dict(text=text, date=day.isoformat(), matched=matched,
                windows=[] if closed else windows, status=status, source="business.opentime_week")


def load_places(api, config):
    places = {}
    for row in config["poi_search"]:
        pid, query, amap_id, category, stay, photo = row
        raw = next((p for p in api.search(query) if p["amap_id"] == amap_id), None)
        if not raw or None in (raw["lng"], raw["lat"]) or raw["cityname"] != config["city"] + "市":
            raise DataError("POI_MISMATCH_" + pid)
        hours = hours_for(raw["opentime_week"], config["date"])
        if hours["status"] == "closed" or (pid == "church" and hours["status"] != "verified"):
            raise DataError("POI_HOURS_" + pid)
        info = {key: raw[key] for key in ("amap_id", "name", "lng", "lat", "address", "typecode", "rating")}
        image = (dict(url=raw["photo_url"], source="高德 POI 图片", license="高德 POI 图片，仅作展示")
                 if raw["photo_url"] else None)
        places[pid] = dict(info, id=pid, name_query=query, open_hours=hours, category=category,
                           stay_min=stay, utility=1 if stay else 0, image=image,
                           tags=["photography"] if photo else [category])
    return places


def build_cases(config, places):
    pool = [k for k, p in places.items() if p["category"] in ("sight", "food")]
    problems = {}

    def local(hm):
        return config["date"] + "T" + hm

    for spec in config["cases"]:
        cid = spec["id"]
        if spec.get("base_case"):
            base = deepcopy(problems[spec["base_case"]])
            problems[cid] = dict(base, **spec, now_iso=local(spec["now"]))
            continue
        src, dest = spec["start"][0], spec["end"][0]
        latest = local(spec["end"][1])
        candidates = spec.get("candidates", pool)
        problem = dict(id=cid, title=spec["title"], variant=spec["variant"],
                       start={"place_id": src, "time": local(spec["start"][1])},
                       end={"place_id": dest, "latest": latest}, candidates=candidates,
                       meal_windows=spec["meal_windows"], must=spec.get("must", []),
                       preferences=config["preferences"], travelers=config["travelers"],
                       slack_min=config["slack_min"],
                       places={k: places[k] for k in dict.fromkeys([src, *candidates, dest])})
        if "departure_ticket" in spec:
            t = spec["departure_ticket"]
            ticket = dict(t, depart=local(t["depart"]), id="south_departure", kind="rail",
                          **{"from": places[dest]["name"]})
            if not ticket["locked"] or ticket["from_place_id"] != dest:
                raise ValueError("ticket and destination must agree")
            problem["departure_ticket"] = ticket
            problem["end"]["latest"] = min(latest, iso(minute(ticket["depart"]) - ticket["entry_buffer_min"]))
        problems[cid] = problem
    return list(problems.values())
