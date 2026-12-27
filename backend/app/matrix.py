"""Asymmetric travel-cost matrix on top of AMap routes.

matrix_fn(a, b, mode=None, depart=None) -> {"mode","minutes","meters","cost_cny","source","summary","polyline", ...}
  * straight line <= 1.2 km  -> walking
  * longer                   -> transit (integrated, first plan); driving is fetched as a comparison and kept
                                under leg["drive"] (with its own polyline)
  * transit unavailable      -> driving (leg["fallback"] = "transit_unavailable"); nothing at all -> estimate
Results are cached per (from, to, mode); the AMap client adds a disk cache beneath.
"""
from __future__ import annotations

import contextvars
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from .tools import amap as A

WALK_LIMIT_M = 1200
_travelers: contextvars.ContextVar[int] = contextvars.ContextVar("tripilot_travelers", default=1)


class travelers_scope:
    """Public transit fares are per person: legs returned inside this scope carry the group total."""

    def __init__(self, n: int):
        self.n = max(1, int(n or 1))

    def __enter__(self):
        self._tok = _travelers.set(self.n)
        return self

    def __exit__(self, *exc):
        _travelers.reset(self._tok)


def _scale(r: dict) -> dict:
    n = _travelers.get()
    out = dict(r)
    if n > 1 and out.get("mode") == "transit" and out.get("cost_cny") is not None and out.get("source") == "amap":
        out["cost_per_person"] = out["cost_cny"]
        out["cost_cny"] = round(out["cost_cny"] * n, 1)
    return out
_mem: dict[tuple, dict] = {}
_mem_lock = threading.Lock()
_city_cache: dict[tuple, tuple[str, str]] = {}
_MODE_ZH = {"transit": "公交", "walking": "步行", "driving": "驾车"}


def _key(p: dict) -> tuple[float, float]:
    return (round(float(p["lng"]), 5), round(float(p["lat"]), 5))


def _dist(a: dict, b: dict) -> float:
    return A.haversine_m(float(a["lng"]), float(a["lat"]), float(b["lng"]), float(b["lat"]))


def _citycode(p: dict) -> str:
    cc = str(p.get("citycode") or "")
    if cc:
        return cc
    lng, lat = float(p["lng"]), float(p["lat"])
    if A.place_is_hk_mo(p):
        return "1853" if lng < 113.7 else "1852"
    k = (round(lng, 2), round(lat, 2))
    if k not in _city_cache:
        try:
            r = A.get_client().regeo(lng, lat) or {}
            _city_cache[k] = (r.get("citycode", ""), r.get("city", ""))
        except A.AmapError:
            _city_cache[k] = ("", "")
    return _city_cache[k][0]


def estimate_leg(a: dict, b: dict, mode: str | None = None) -> dict:
    """Straight-line based estimate. Always flagged source='estimate'; never presented as a real route."""
    d = _dist(a, b)
    road = d * 1.3
    if mode == "walking" or (mode is None and d <= WALK_LIMIT_M):
        mins, md, cost, text = road / 75.0, "walking", 0, "步行"
    elif mode == "driving":
        mins, md, cost, text = road / 450.0 + 3, "driving", round(10 + road / 1000 * 2.6, 1), "驾车"
    else:
        mins, md, cost, text = road / 300.0 + 10, "transit", None, "公共交通"
    mins = max(1, round(mins))
    return {"mode": md, "minutes": mins, "meters": int(road), "cost_cny": cost, "source": "estimate",
            "walk_m": int(road) if md == "walking" else 0,
            "summary": f"{text}（直线距离估算）约 {mins} 分钟，未取得高德路径",
            "polyline": [[float(a["lng"]), float(a["lat"])], [float(b["lng"]), float(b["lat"])]]}


def _depart_parts(depart: str | None, abroad: bool = False) -> tuple[str | None, str | None]:
    """Bucket the departure into 4 coarse periods so identical requests share the disk cache."""
    if abroad or not depart or "T" not in depart:
        return None, None
    d, t = depart.split("T")[:2]
    try:
        h = int(t[:2])
    except ValueError:
        return None, None
    bucket = "09:00" if 6 <= h < 11 else "13:00" if 11 <= h < 16 else "18:00" if 16 <= h < 21 else "22:00"
    return d, bucket


def _drive_brief(r: dict) -> dict:
    return {"minutes": r["minutes"], "meters": r["meters"], "cost_cny": r["cost_cny"],
            "summary": r["summary"], "polyline": A.simplify(r["polyline"], tol=8e-5, cap=80)}


def _route_by(cli: A.AmapClient, how: str, a: dict, b: dict, depart: str | None) -> dict:
    ao, bo = (float(a["lng"]), float(a["lat"])), (float(b["lng"]), float(b["lat"]))
    if how == "walking":
        return cli.walking(ao, bo)
    if how == "driving":
        return cli.driving(ao, bo)
    d, t = _depart_parts(depart, A.place_is_hk_mo(a) or A.place_is_hk_mo(b))
    return cli.transit(ao, bo, _citycode(a), _citycode(b), d, t)


def _edge(a: dict, b: dict, mode: str | None, depart: str | None, with_drive: bool) -> dict:
    cli = A.get_client()
    dist = _dist(a, b)
    auto_mode = "walking" if dist <= WALK_LIMIT_M else "transit"
    chosen = mode or ("walking" if dist <= WALK_LIMIT_M else "transit")
    # Bus/metro timetables depend on the hour of departure: keep one memory entry per departure bucket.
    bucket = _depart_parts(depart)[1] if chosen == "transit" and mode in (None, "transit") else None
    ck = (_key(a), _key(b), "auto" if mode in (None, auto_mode) else mode, bucket)
    with _mem_lock:
        hit = _mem.get(ck)
    if hit is not None and (not with_drive or "drive" in hit or hit["mode"] in ("walking", "driving")
                            or hit["source"] == "estimate"):
        return hit

    res: dict | None = None
    fallback = ""
    fail = ""
    try:
        res = _route_by(cli, chosen, a, b, depart)
    except A.AmapError as e:
        fail = f"{chosen}:{e.code or 'ERR'}"
        ladder = {"transit": ["driving", "walking"], "walking": ["transit", "driving"], "driving": ["transit", "walking"]}[chosen]
        for alt in ladder:
            if alt == "walking" and dist > 5000:
                continue
            try:
                res = _route_by(cli, alt, a, b, depart)
                fallback = f"{chosen}_unavailable"
                break
            except A.AmapError:
                continue
    if res is None:
        out = estimate_leg(a, b, chosen)
        out["fallback"] = f"{chosen}_unavailable"
        out["error"] = fail
        with _mem_lock:
            _mem[ck] = out
        return out
    res = dict(res)
    res["source"] = "amap"
    if fallback:
        res["fallback"] = fallback
        res["summary"] = f"{res['summary']}（{_MODE_ZH[chosen]}查询不到，改用{_MODE_ZH[res['mode']]}）"
    if with_drive and res["mode"] == "transit" and not (A.place_is_hk_mo(a) or A.place_is_hk_mo(b)):
        try:
            res["drive"] = _drive_brief(cli.driving((float(a["lng"]), float(a["lat"])), (float(b["lng"]), float(b["lat"]))))
        except A.AmapError:
            pass
    with _mem_lock:
        _mem[ck] = res
    return res


def matrix_fn(a: dict, b: dict, mode: str | None = None, depart: str | None = None) -> dict:
    """Public routing function handed to optimizer.replan / harness. Never raises."""
    try:
        return _scale(_edge(a, b, mode, depart, with_drive=True))
    except Exception as e:                                           # last-resort safety net
        out = estimate_leg(a, b, mode)
        out["error"] = type(e).__name__
        return out


def _entry(r: dict) -> dict:
    r = _scale(r)
    keep = ("minutes", "meters", "mode", "cost_cny", "cost_per_person", "source", "summary", "polyline", "walk_m", "drive", "fallback")
    return {k: r[k] for k in keep if k in r}


def knn_pairs(places: dict[str, dict], k: int) -> set[tuple[str, str]]:
    ids = list(places)
    pairs: set[tuple[str, str]] = set()
    for i in ids:
        near = sorted((j for j in ids if j != i), key=lambda j: _dist(places[i], places[j]))[:k]
        for j in near:
            pairs.add((i, j))
            pairs.add((j, i))
    return pairs


def _abroad(p: dict) -> bool:
    return A.place_is_hk_mo(p)


def build_matrix(places: dict[str, dict], k: int = 5, depart: str | None = None, workers: int = 4,
                 extra_pairs: set[tuple[str, str]] | None = None, abroad_k: int = 2,
                 progress: Callable[[int, int], None] | None = None) -> tuple[dict, dict]:
    """kNN pre-filter by straight line, real AMap routes for those edges, estimates for the rest.

    Hong Kong / Macau routing has a tiny quota on personal keys, so edges inside HK/MO use a smaller k
    (abroad_k) and the rest are refined lazily for the edges the solver actually picks (refine_edges).
    Returns (matrix {"i|j": entry}, stats).
    """
    ids = list(places)
    pairs = knn_pairs(places, k) | set(extra_pairs or ())
    ab = {i: places[i] for i in ids if _abroad(places[i])}
    if ab:
        keep_ab = knn_pairs(ab, abroad_k)
        pairs = {(i, j) for i, j in pairs if not (i in ab and j in ab) or (i, j) in keep_ab}
    todo = sorted((i, j) for i, j in pairs if i != j and i in places and j in places)
    matrix: dict[str, dict] = {}
    done = [0]
    lock = threading.Lock()
    cli = A.get_client()
    before = dict(cli.stats)

    def work(pair):
        i, j = pair
        r = _edge(places[i], places[j], None, depart, with_drive=False)
        with lock:
            matrix[f"{i}|{j}"] = _entry(r)
            done[0] += 1
            if progress:
                progress(done[0], len(todo))

    ctx = contextvars.copy_context()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(lambda p: ctx.copy().run(work, p), todo))

    real = sum(1 for v in matrix.values() if v["source"] == "amap")
    total = len(ids) * (len(ids) - 1)
    for i in ids:
        for j in ids:
            if i != j and f"{i}|{j}" not in matrix:
                matrix[f"{i}|{j}"] = _entry(estimate_leg(places[i], places[j]))
    stats = {"edges_total": total, "edges_requested": len(todo), "edges_real": real,
             "edges_estimated": total - real,
             "amap_calls": cli.stats["calls"] - before["calls"], "cache_hits": cli.stats["cached"] - before["cached"]}
    return matrix, stats


def refine_edges(places: dict[str, dict], matrix: dict, pairs: set[tuple[str, str]], depart: str | None = None,
                 workers: int = 4) -> int:
    """Replace estimated edges by real routes (used lazily for edges the solver actually picked)."""
    todo = [(i, j) for i, j in pairs if matrix.get(f"{i}|{j}", {}).get("source") != "amap"]
    changed = 0

    def work(pair):
        i, j = pair
        return pair, _edge(places[i], places[j], None, depart, with_drive=False)

    ctx = contextvars.copy_context()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for (i, j), r in ex.map(lambda p: ctx.copy().run(work, p), todo):
            matrix[f"{i}|{j}"] = _entry(r)
            if r.get("source") == "amap":
                changed += 1
    return changed
