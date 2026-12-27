"""Intercity rail timetable search (China Railway 12306 public left-ticket query).

Used to turn "from Guangzhou to Hong Kong, back home by 19:00" into concrete train candidates that
become locked items for the optimizer. The query is the same public endpoint the 12306 website uses;
it needs no account. Results are cached on disk. Ticket purchase always happens on 12306 itself.
If the endpoint is unreachable, callers fall back to user-imported tickets.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[3]
CACHE = ROOT / "cache" / "rail"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Tripilot/1.0"}
BASE = "https://kyfw.12306.cn/otn"

_client: httpx.Client | None = None
_stations: dict[str, str] | None = None


def _c() -> httpx.Client:
    global _client
    if _client is None:
        _client = httpx.Client(timeout=15, headers=UA, follow_redirects=True)
        try:
            _client.get(f"{BASE}/leftTicket/init")
        except Exception:
            pass
    return _client


def stations() -> dict[str, str]:
    """name -> telecode, e.g. {'广州南': 'IZQ'}."""
    global _stations
    if _stations is not None:
        return _stations
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / "stations.json"
    if f.exists() and time.time() - f.stat().st_mtime < 7 * 86400:
        _stations = json.loads(f.read_text(encoding="utf-8"))
        return _stations
    js = _c().get("https://kyfw.12306.cn/otn/resources/js/framework/station_name.js").text
    _stations = {a: b for a, b in re.findall(r"@[^|]*\|([^|]+)\|([A-Z]+)\|", js)}
    f.write_text(json.dumps(_stations, ensure_ascii=False), encoding="utf-8")
    return _stations


def city_stations(city: str) -> list[str]:
    """Main passenger stations of a city, e.g. 广州 -> [广州南, 广州, 广州东, 广州北, 广州白云]."""
    st = stations()
    city = city.replace("市", "")
    if city in ("香港",):
        return ["香港西九龙"] if "香港西九龙" in st else []
    names = [n for n in st if n == city or (n.startswith(city) and len(n) <= len(city) + 2)]
    order = {"南": 0, "": 1, "东": 2, "北": 3, "西": 4}
    return sorted(names, key=lambda n: order.get(n[len(city):], 9))[:6]


def query(date: str, from_name: str, to_name: str, log=None) -> list[dict]:
    """All trains on `date` (YYYY-MM-DD) from a station/city to a station/city."""
    st = stations()
    fc = st.get(from_name) or (st.get(city_stations(from_name)[0]) if city_stations(from_name) else None)
    tc = st.get(to_name) or (st.get(city_stations(to_name)[0]) if city_stations(to_name) else None)
    if not fc or not tc:
        return []
    key = hashlib.md5(f"{date}|{fc}|{tc}".encode()).hexdigest()
    cf = CACHE / f"q_{key}.json"
    t0 = time.time()
    if cf.exists() and time.time() - cf.stat().st_mtime < 3600:
        out = json.loads(cf.read_text(encoding="utf-8"))
        if log: log("rail.12306_query", f"{from_name}→{to_name} {date}", True, int((time.time() - t0) * 1000), True)
        return out
    params = {"leftTicketDTO.train_date": date, "leftTicketDTO.from_station": fc,
              "leftTicketDTO.to_station": tc, "purpose_codes": "ADULT"}
    data = None
    for path in ("query", "queryG", "queryZ", "queryO", "queryA"):
        try:
            r = _c().get(f"{BASE}/leftTicket/{path}", params=params)
            if r.status_code == 200 and r.text.startswith("{"):
                data = r.json().get("data") or {}
                break
        except Exception:
            continue
    ok = data is not None
    out = []
    if data:
        mp = data.get("map", {})
        for row in data.get("result", []):
            f = row.split("|")
            if len(f) < 12:
                continue
            code, s_from, s_to, dep, arr, dur, can = f[3], f[6], f[7], f[8], f[9], f[10], f[11]
            if not dep or dep == "24:00":
                continue
            d0 = datetime.strptime(f"{date}T{dep}", "%Y-%m-%dT%H:%M")
            h, m = (int(x) for x in dur.split(":")) if ":" in dur else (0, 0)
            d1 = d0 + timedelta(hours=h, minutes=m)
            out.append({"code": code, "from": mp.get(s_from, s_from), "to": mp.get(s_to, s_to),
                        "depart": d0.strftime("%Y-%m-%dT%H:%M"), "arrive": d1.strftime("%Y-%m-%dT%H:%M"),
                        "duration_min": h * 60 + m, "bookable": can == "Y",
                        "source": "12306_public", "verified": True})
        CACHE.mkdir(parents=True, exist_ok=True)
        cf.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    if log:
        log("rail.12306_query", f"{from_name}→{to_name} {date}", ok, int((time.time() - t0) * 1000), False)
    return out


def pick_outbound(trains: list[dict], ready_at: str, access_min: int, buffer_min: int = 30, k: int = 3) -> list[dict]:
    """Earliest trains we can actually catch: leave home at ready_at, reach station after access_min, need buffer."""
    t = datetime.strptime(ready_at, "%Y-%m-%dT%H:%M") + timedelta(minutes=access_min + buffer_min)
    ok = [x for x in trains if datetime.strptime(x["depart"], "%Y-%m-%dT%H:%M") >= t]
    ok.sort(key=lambda x: (not x["bookable"], x["depart"], x["duration_min"]))
    # prefer bookable, then earliest departure
    ok.sort(key=lambda x: x["depart"])
    return sorted(ok[:8], key=lambda x: (not x["bookable"], x["depart"]))[:k]


def pick_return(trains: list[dict], home_by: str, egress_min: int, slack_min: int = 20, k: int = 3) -> list[dict]:
    """Latest trains that still get us home by home_by (arrival + egress + slack <= home_by)."""
    lim = datetime.strptime(home_by, "%Y-%m-%dT%H:%M") - timedelta(minutes=egress_min + slack_min)
    ok = [x for x in trains if datetime.strptime(x["arrive"], "%Y-%m-%dT%H:%M") <= lim]
    ok.sort(key=lambda x: x["depart"], reverse=True)
    return sorted(ok[:8], key=lambda x: (not x["bookable"], -int(x["depart"][-5:].replace(":", ""))))[:k]


def booking_url(t: dict) -> str:
    return (f"https://kyfw.12306.cn/otn/leftTicket/init?linktypeid=dc&fs={t['from']},{stations().get(t['from'], '')}"
            f"&ts={t['to']},{stations().get(t['to'], '')}&date={t['depart'][:10]}&flag=N,N,Y")
