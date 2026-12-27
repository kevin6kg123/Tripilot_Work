"""AMap (高德) Web Service client: httpx, disk cache, retry, QPS throttle, key rotation, tool_log.

Keys come only from the environment (AMAP_WEB_KEYS, comma separated; AMAP_WEB_KEY as fallback).
Keys are never logged: every string that reaches the tool log / exceptions is scrubbed.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
from pathlib import Path

import httpx

from .. import store

store.load_env()

BASE = "https://restapi.amap.com"
CACHE_DIR = store.CACHE_DIR / "amap"

# infocodes
QPS_CODES = {"10004", "10014", "10019", "10020", "10021", "10022"}       # too frequent -> short cooldown, rotate
DAILY_CODES = {"10003", "10044", "10008"}                                 # daily quota -> long cooldown
ABROAD_CODES = {"10045"}                                                  # overseas (HK/MO) quota only
DEAD_KEY_CODES = {"10001", "10002", "10005", "10006", "10007", "10009", "10010", "10012", "10013", "10026", "10041"}


class AmapError(Exception):
    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


def haversine_m(lng1: float, lat1: float, lng2: float, lat2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


_HK_NORTH_EDGE = [(113.80, 22.43), (113.95, 22.43), (113.951, 22.50), (114.04, 22.50), (114.07, 22.512), (114.10, 22.522),
                  (114.12, 22.526), (114.15, 22.533), (114.22, 22.548), (114.45, 22.56)]


def in_hk_mo(lng: float, lat: float) -> bool:
    """Rough Hong Kong / Macau test. Hong Kong's northern edge follows the Shenzhen River (a plain box would swallow
    Futian, Luohu and Nanshan, which are mainland Shenzhen)."""
    if 113.50 <= lng <= 113.62 and 22.10 <= lat <= 22.22:
        return True
    if not (113.80 <= lng <= 114.45 and 22.10 <= lat):
        return False
    for (x0, y0), (x1, y1) in zip(_HK_NORTH_EDGE, _HK_NORTH_EDGE[1:]):
        if x0 <= lng <= x1:
            return lat <= y0 + (y1 - y0) * (lng - x0) / (x1 - x0) if x1 > x0 else lat <= y1
    return False


def place_is_hk_mo(p: dict) -> bool:
    """HK/MO by AMap adcode (81xxxx / 82xxxx) or citycode (1852 / 1853) when present, else the coordinate test."""
    code = str(p.get("adcode") or "").strip()
    city = str(p.get("citycode") or "").strip()
    if len(code) == 6 and code.isdigit():
        return code[:2] in ("81", "82")
    if city in ("1852", "1853"):
        return True
    try:
        return in_hk_mo(float(p["lng"]), float(p["lat"]))
    except (KeyError, TypeError, ValueError):
        return False


def _num(v):
    try:
        if v in (None, "", []):
            return None
        return float(v)
    except Exception:
        return None


def _s(v) -> str:
    """AMap returns [] for empty strings in many fields."""
    if v in (None, []) or isinstance(v, (list, dict)):
        return ""
    return str(v)


def fmt_loc(lng: float, lat: float) -> str:
    return f"{float(lng):.6f},{float(lat):.6f}"


def parse_loc(s: str) -> tuple[float, float] | None:
    try:
        a, b = str(s).split(",")[:2]
        return float(a), float(b)
    except Exception:
        return None


def simplify(points: list[list[float]], tol: float = 4e-5, cap: int = 160) -> list[list[float]]:
    """Douglas-Peucker (iterative) in degree space; then stride-cap. Keeps first and last point."""
    n = len(points)
    if n <= 2:
        return points
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        x1, y1 = points[a]
        x2, y2 = points[b]
        dx, dy = x2 - x1, y2 - y1
        den = math.hypot(dx, dy)
        best, idx = -1.0, -1
        for i in range(a + 1, b):
            x0, y0 = points[i]
            d = math.hypot(x0 - x1, y0 - y1) if den == 0 else abs(dy * x0 - dx * y0 + x2 * y1 - y2 * x1) / den
            if d > best:
                best, idx = d, i
        if best > tol:
            keep[idx] = True
            stack.append((a, idx))
            stack.append((idx, b))
    out = [p for p, k in zip(points, keep) if k]
    if len(out) > cap:
        step = len(out) / cap
        out = [out[int(i * step)] for i in range(cap)] + [out[-1]]
    return [[round(p[0], 6), round(p[1], 6)] for p in out]


def parse_polyline(s: str) -> list[list[float]]:
    pts = []
    for seg in _s(s).split(";"):
        loc = parse_loc(seg)
        if loc:
            if not pts or pts[-1] != [loc[0], loc[1]]:
                pts.append([loc[0], loc[1]])
    return pts


def normalize_poi(raw: dict) -> dict:
    """Flatten a v5 POI. Missing fields stay None / '' - never invented."""
    biz = raw.get("business") if isinstance(raw.get("business"), dict) else {}
    loc = parse_loc(raw.get("location", ""))
    photos = raw.get("photos") if isinstance(raw.get("photos"), list) else []
    photo_url = ""
    for ph in photos:
        if isinstance(ph, dict) and ph.get("url"):
            photo_url = ph["url"]
            break
    if photo_url.startswith("http://"):
        photo_url = "https://" + photo_url[len("http://"):]
    return {
        "amap_id": _s(raw.get("id")),
        "name": _s(raw.get("name")),
        "lng": loc[0] if loc else None, "lat": loc[1] if loc else None,
        "address": _s(raw.get("address")),
        "type": _s(raw.get("type")), "typecode": _s(raw.get("typecode")),
        "cityname": _s(raw.get("cityname")), "citycode": _s(raw.get("citycode")),
        "adcode": _s(raw.get("adcode")), "adname": _s(raw.get("adname")),
        "parent": _s(raw.get("parent")),
        "rating": _num(biz.get("rating")),
        "cost": _num(biz.get("cost")),
        "opentime_today": _s(biz.get("opentime_today")),
        "opentime_week": _s(biz.get("opentime_week")),
        "tags": " ".join(x for x in (_s(biz.get("keytag")), _s(biz.get("rectag")), _s(biz.get("tag"))) if x),
        "business_area": _s(biz.get("business_area")),
        "photo_url": photo_url,
        "distance": _num(raw.get("distance")),
    }


class _KeyState:
    __slots__ = ("key", "next_ok", "cool_until", "abroad_bad", "dead", "calls")

    def __init__(self, key: str):
        self.key = key
        self.next_ok = 0.0
        self.cool_until = 0.0
        self.abroad_bad = False
        self.dead = False
        self.calls = 0


class AmapClient:
    def __init__(self, keys: list[str] | None = None, qps_per_key: float | None = None, use_cache: bool = True):
        if keys is None:
            raw = os.getenv("AMAP_WEB_KEYS", "") or os.getenv("AMAP_WEB_KEY", "")
            keys = [k.strip() for k in raw.split(",") if k.strip()]
        self.keys = [_KeyState(k) for k in dict.fromkeys(keys)]
        self.qps = qps_per_key or float(os.getenv("AMAP_QPS_PER_KEY", "3"))
        self.use_cache = use_cache
        self._lock = threading.Lock()
        self._client = httpx.Client(timeout=httpx.Timeout(15.0, connect=8.0), headers={"User-Agent": "Tripilot/1.0"})
        self.stats = {"calls": 0, "cached": 0, "errors": 0}
        CACHE_DIR.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ helpers
    @property
    def ready(self) -> bool:
        return any(not k.dead for k in self.keys)

    def _scrub(self, text: str) -> str:
        for k in self.keys:
            if k.key:
                text = text.replace(k.key, "***")
        return text

    @staticmethod
    def _looks_abroad(params: dict) -> bool:
        for k in ("origin", "destination", "location"):
            loc = parse_loc(params.get(k, "")) if params.get(k) else None
            if loc and in_hk_mo(*loc):
                return True
        blob = " ".join(str(params.get(k, "")) for k in ("region", "city", "city1", "city2", "address"))
        return any(x in blob for x in ("香港", "澳门", "1852", "1853"))

    def _pick_key(self, abroad: bool, exclude: set[str]) -> _KeyState | None:
        now = time.time()
        with self._lock:
            pool = [k for k in self.keys if not k.dead and k.key not in exclude and not (abroad and k.abroad_bad)]
            if not pool:
                return None
            ready = [k for k in pool if k.cool_until <= now]
            cand = ready or pool
            k = min(cand, key=lambda s: (max(s.next_ok, s.cool_until), s.calls))
            wait_until = max(k.next_ok, k.cool_until)
            k.next_ok = max(now, wait_until) + 1.0 / self.qps      # reserve slot
            k.calls += 1
        wait = wait_until - now
        if wait > 0:
            time.sleep(min(wait, 5.0))
        return k

    @staticmethod
    def _hash(path: str, params: dict) -> str:
        blob = path + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params) if k != "key")
        return hashlib.sha1(blob.encode("utf-8")).hexdigest()

    # ------------------------------------------------------------ core call
    def call(self, tool: str, path: str, params: dict, summary: str, cache: bool = True) -> dict:
        """GET {BASE}{path}. Returns the decoded JSON (status == '1'). Raises AmapError."""
        params = {k: v for k, v in params.items() if v not in (None, "")}
        h = self._hash(path, params)
        cache_file = CACHE_DIR / f"{h}.json"
        t0 = time.time()
        if cache and self.use_cache and cache_file.exists():
            try:
                data = json.loads(cache_file.read_text(encoding="utf-8"))
                self.stats["cached"] += 1
                store.log_call(tool, summary, True, (time.time() - t0) * 1000, True)
                return data
            except Exception:
                pass
        self.stats["calls"] += 1
        abroad = self._looks_abroad(params)
        tried: set[str] = set()
        last_err: AmapError | None = None
        net_failures = 0
        for attempt in range(8):
            ks = self._pick_key(abroad, tried)
            if ks is None:
                if last_err is None:
                    last_err = AmapError("no usable AMAP key (set AMAP_WEB_KEYS)", "NOKEY")
                break
            try:
                r = self._client.get(BASE + path, params={**params, "key": ks.key})
                data = r.json()
            except Exception as e:                                   # network / decode
                net_failures += 1
                last_err = AmapError(self._scrub(f"network: {type(e).__name__}"), "NET")
                if net_failures >= 3:
                    break
                time.sleep(0.6 * net_failures)
                continue
            status, info, code = str(data.get("status")), _s(data.get("info")), _s(data.get("infocode"))
            if status == "1":
                if cache and self.use_cache:
                    try:
                        tmp = cache_file.with_suffix(".tmp%d" % threading.get_ident())
                        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                        tmp.replace(cache_file)
                    except Exception:
                        pass
                store.log_call(tool, summary, True, (time.time() - t0) * 1000, False)
                return data
            last_err = AmapError(f"{info} ({code})", code)
            if code in QPS_CODES:
                ks.cool_until = time.time() + 1.2
                continue
            if code in DAILY_CODES:
                ks.cool_until = time.time() + 3600
                tried.add(ks.key)
                continue
            if code in ABROAD_CODES:
                ks.abroad_bad = True
                tried.add(ks.key)
                continue
            if code in DEAD_KEY_CODES:
                ks.dead = True
                tried.add(ks.key)
                continue
            break                                                    # business error, retrying will not help
        self.stats["errors"] += 1
        err = last_err or AmapError("unknown error")
        store.log_call(tool, summary, False, (time.time() - t0) * 1000, False, error=self._scrub(str(err)))
        raise err

    # ------------------------------------------------------------ POI / geocode
    def place_text(self, keywords: str, city: str | None = None, types: str | None = None,
                   page_size: int = 10, page: int = 1, city_limit: bool = True) -> list[dict]:
        params = {"keywords": keywords, "region": city, "types": types, "page_size": page_size, "page_num": page,
                  "city_limit": "true" if (city and city_limit) else None, "show_fields": "business,photos"}
        data = self.call("amap.place_text", "/v5/place/text", params,
                         f"关键词={keywords} 城市={city or '-'}" + (f" 类型={types}" if types else ""))
        return [normalize_poi(p) for p in data.get("pois", []) if isinstance(p, dict)]

    def place_around(self, lng: float, lat: float, keywords: str | None = None, types: str | None = None,
                     radius: int = 3000, page_size: int = 10, sortrule: str = "weight") -> list[dict]:
        params = {"location": fmt_loc(lng, lat), "keywords": keywords, "types": types, "radius": radius,
                  "sortrule": sortrule, "page_size": page_size, "show_fields": "business,photos"}
        data = self.call("amap.place_around", "/v5/place/around", params,
                         f"周边 {lng:.4f},{lat:.4f} 关键词={keywords or '-'} 类型={types or '-'} 半径={radius}")
        return [normalize_poi(p) for p in data.get("pois", []) if isinstance(p, dict)]

    def input_tips(self, keywords: str, city: str | None = None, location: str | None = None) -> list[dict]:
        params = {"keywords": keywords, "city": city, "location": location, "datatype": "all", "citylimit": "true" if city else None}
        data = self.call("amap.input_tips", "/v3/assistant/inputtips", params, f"关键词={keywords} 城市={city or '-'}")
        out = []
        for t in data.get("tips", []):
            loc = parse_loc(_s(t.get("location")))
            if not loc:
                continue
            out.append({"amap_id": _s(t.get("id")), "name": _s(t.get("name")), "district": _s(t.get("district")),
                        "address": _s(t.get("address")), "lng": loc[0], "lat": loc[1], "typecode": _s(t.get("typecode"))})
        return out

    def geocode(self, address: str, city: str | None = None) -> dict | None:
        params = {"address": address, "city": city}
        data = self.call("amap.geocode", "/v3/geocode/geo", params, f"地址={address} 城市={city or '-'}")
        for g in data.get("geocodes", []):
            loc = parse_loc(_s(g.get("location")))
            if loc:
                return {"name": address, "formatted_address": _s(g.get("formatted_address")), "lng": loc[0], "lat": loc[1],
                        "adcode": _s(g.get("adcode")), "citycode": _s(g.get("citycode")),
                        "city": _s(g.get("city")) or _s(g.get("province")), "level": _s(g.get("level"))}
        return None

    def regeo(self, lng: float, lat: float) -> dict | None:
        params = {"location": fmt_loc(lng, lat), "extensions": "base"}
        data = self.call("amap.regeo", "/v3/geocode/regeo", params, f"逆地理 {lng:.4f},{lat:.4f}")
        comp = (data.get("regeocode") or {}).get("addressComponent") or {}
        if not comp:
            return None
        city = _s(comp.get("city")) or _s(comp.get("province"))
        return {"city": city, "citycode": _s(comp.get("citycode")), "adcode": _s(comp.get("adcode")),
                "district": _s(comp.get("district"))}

    # ------------------------------------------------------------ routes
    def walking(self, o: tuple[float, float], d: tuple[float, float]) -> dict:
        params = {"origin": fmt_loc(*o), "destination": fmt_loc(*d), "show_fields": "cost,polyline"}
        data = self.call("amap.walking", "/v5/direction/walking", params, f"步行 {o[0]:.4f},{o[1]:.4f}→{d[0]:.4f},{d[1]:.4f}")
        paths = (data.get("route") or {}).get("paths") or []
        if not paths:
            raise AmapError("no walking path", "NOROUTE")
        p = paths[0]
        pts: list[list[float]] = []
        for st in p.get("steps", []):
            pts += parse_polyline(st.get("polyline", ""))
        meters = _num(p.get("distance")) or 0
        secs = _num((p.get("cost") or {}).get("duration"))
        if secs is None:
            secs = meters / 1.25
        return {"mode": "walking", "minutes": max(1, round(secs / 60)), "meters": int(meters), "cost_cny": 0,
                "walk_m": int(meters), "polyline": simplify(pts),
                "summary": f"步行 {int(meters)} 米，约 {max(1, round(secs / 60))} 分钟"}

    def driving(self, o: tuple[float, float], d: tuple[float, float]) -> dict:
        params = {"origin": fmt_loc(*o), "destination": fmt_loc(*d), "show_fields": "cost,polyline", "strategy": 32}
        data = self.call("amap.driving", "/v5/direction/driving", params, f"驾车 {o[0]:.4f},{o[1]:.4f}→{d[0]:.4f},{d[1]:.4f}")
        route = data.get("route") or {}
        paths = route.get("paths") or []
        if not paths:
            raise AmapError("no driving path", "NOROUTE")
        p = paths[0]
        pts: list[list[float]] = []
        for st in p.get("steps", []):
            pts += parse_polyline(st.get("polyline", ""))
        meters = _num(p.get("distance")) or 0
        secs = _num((p.get("cost") or {}).get("duration")) or meters / 8.0
        taxi = _num(route.get("taxi_cost"))
        tolls = _num((p.get("cost") or {}).get("tolls")) or 0
        cost = taxi if taxi is not None else tolls
        return {"mode": "driving", "minutes": max(1, round(secs / 60)), "meters": int(meters),
                "cost_cny": round(cost, 1) if cost is not None else None, "walk_m": 0,
                "polyline": simplify(pts),
                "summary": f"驾车 {meters / 1000:.1f} 公里，约 {max(1, round(secs / 60))} 分钟（打车约 {int(cost)} 元）" if cost else
                           f"驾车 {meters / 1000:.1f} 公里，约 {max(1, round(secs / 60))} 分钟"}

    def transit(self, o: tuple[float, float], d: tuple[float, float], city1: str, city2: str,
                date: str | None = None, time_hm: str | None = None) -> dict:
        params = {"origin": fmt_loc(*o), "destination": fmt_loc(*d), "city1": city1, "city2": city2,
                  "show_fields": "cost,polyline", "strategy": 0, "AlternativeRoute": 1,
                  "date": date, "time": time_hm}
        try:
            data = self.call("amap.transit", "/v5/direction/transit/integrated", params,
                             f"公交 {o[0]:.4f},{o[1]:.4f}→{d[0]:.4f},{d[1]:.4f}" + (f" {date} {time_hm}" if date else ""))
        except AmapError as e:
            if date and e.code not in {"NET", "NOKEY"} and e.code not in QPS_CODES | DAILY_CODES | ABROAD_CODES:
                params.pop("date"); params.pop("time")                # date out of range -> ask without it
                data = self.call("amap.transit", "/v5/direction/transit/integrated", params,
                                 f"公交 {o[0]:.4f},{o[1]:.4f}→{d[0]:.4f},{d[1]:.4f}")
            else:
                raise
        transits = (data.get("route") or {}).get("transits") or []
        if not transits:
            raise AmapError("no transit plan", "NOROUTE")
        tr = transits[0]                                              # first plan, as specified
        pts: list[list[float]] = []
        parts: list[str] = []
        for seg in tr.get("segments", []):
            w = seg.get("walking") or {}
            for st in w.get("steps", []) if isinstance(w, dict) else []:
                pts += parse_polyline((st.get("polyline") or {}).get("polyline", "") if isinstance(st.get("polyline"), dict) else st.get("polyline", ""))
            bus = seg.get("bus") or {}
            for bl in bus.get("buslines", []) if isinstance(bus, dict) else []:
                pl = bl.get("polyline")
                pts += parse_polyline(pl.get("polyline", "") if isinstance(pl, dict) else pl)
                nm = _s(bl.get("name"))
                a, b = (bl.get("departure_stop") or {}).get("name", ""), (bl.get("arrival_stop") or {}).get("name", "")
                parts.append(f"{nm.split('(')[0]}（{a}→{b}）" if a and b else nm)
                break                                                 # first of alternative lines in a segment
            rw = seg.get("railway") or {}
            if isinstance(rw, dict) and rw.get("name"):
                parts.append(_s(rw.get("name")))
                for key in ("polyline",):
                    pl = rw.get(key)
                    pts += parse_polyline(pl.get("polyline", "") if isinstance(pl, dict) else pl)
        secs = _num((tr.get("cost") or {}).get("duration")) or 0
        fee = _num((tr.get("cost") or {}).get("transit_fee"))
        walk_m = _num(tr.get("walking_distance")) or 0
        meters = _num(tr.get("distance")) or 0
        mins = max(1, round(secs / 60))
        summary = " → ".join(parts) if parts else "公共交通"
        return {"mode": "transit", "minutes": mins, "meters": int(meters), "cost_cny": fee if fee is not None else None,
                "walk_m": int(walk_m), "polyline": simplify(pts),
                "summary": f"{summary}，约 {mins} 分钟，步行 {int(walk_m)} 米" + (f"，票价约 {fee:g} 元" if fee is not None else "")}


_client: AmapClient | None = None
_client_lock = threading.Lock()


def get_client() -> AmapClient:
    global _client
    with _client_lock:
        if _client is None:
            _client = AmapClient()
        return _client
