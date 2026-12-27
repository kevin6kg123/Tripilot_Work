"""Experiment-only AMap transport. Never persist URLs, request headers or raw exceptions."""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from math import ceil
from pathlib import Path

import httpx
from dotenv import dotenv_values

from backend.app.tools.amap import (BASE, DAILY_CODES, DEAD_KEY_CODES, QPS_CODES,
                                    fmt_loc, normalize_poi, parse_polyline, simplify)

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "cache" / "exp"
LOCAL = timezone(timedelta(hours=8))


def stamp():
    return datetime.now(LOCAL).isoformat(timespec="seconds")


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                   encoding="utf-8")
    tmp.replace(path)


class DataError(Exception):
    """Only safe, locally constructed error codes may be exposed."""


class AMap:
    def __init__(self, snapshot, offline=False):
        raw = dotenv_values(ROOT / ".env", interpolate=False, encoding="utf-8-sig")
        self.keys = list(dict.fromkeys(k.strip() for k in (raw.get("AMAP_WEB_KEYS") or "").split(",")
                                       if k.strip()))
        self.root = CACHE / snapshot
        self.offline = offline
        self.recorded_edges = {}
        self.frozen_edges = None
        self.calls = self.hits = self.index = 0
        self.available = [0.] * len(self.keys)
        self.http = httpx.Client(timeout=httpx.Timeout(15, connect=6))

    def counts(self):
        return self.calls, self.hits

    def scrub(self, text):
        for key in self.keys:
            text = text.replace(key, "[redacted]")
        return text

    def call(self, path, **params):
        signature = json.dumps([path, params], sort_keys=True).encode()
        digest = hashlib.sha256(signature).hexdigest()
        file = self.root / f"{digest}.json"
        if file.exists():
            self.hits += 1
            return json.loads(file.read_text(encoding="utf-8"))["response"]
        if self.offline:
            raise DataError("AMAP_CACHE_MISS")
        if not self.keys:
            raise DataError("AMAP_KEYS_MISSING")
        for attempt in range(max(6, 2 * len(self.keys))):
            i = min(range(len(self.keys)), key=lambda j: (self.available[j], (j-self.index) % len(self.keys)))
            if self.available[i] == float("inf"):
                raise DataError("AMAP_KEYS_UNAVAILABLE")
            time.sleep(max(0, self.available[i] - time.monotonic()))
            self.index = (i + 1) % len(self.keys)
            self.available[i] = time.monotonic() + .45
            self.calls += 1
            try:
                response = self.http.get(BASE + path, params={**params, "key": self.keys[i]})
            except httpx.HTTPError as exc:
                if attempt >= 2:
                    raise DataError("AMAP_NET_" + type(exc).__name__) from None
                time.sleep(.5 * (attempt + 1))
                continue
            body = self.scrub(response.text)
            try:
                data = json.loads(body)
            except ValueError:
                data = body
            record = dict(path=path, params=params, fetched_at=stamp(), http=response.status_code,
                          response=data)
            if response.is_success and isinstance(data, dict) and str(data.get("status")) == "1":
                save(file, record)
                return data
            save(self.root / "errors" / f"{digest}-{time.time_ns()}.json", record)
            code = str(data.get("infocode", "")) if isinstance(data, dict) else ""
            if code in QPS_CODES or response.status_code == 429:
                self.available[i] = time.monotonic() + 1.5
            elif code in DAILY_CODES | DEAD_KEY_CODES:
                self.available[i] = float("inf")
            elif response.status_code >= 500 and attempt < 2:
                time.sleep(1)
            else:
                raise DataError("AMAP_" + (code if code.isdigit() else f"HTTP_{response.status_code}"))
        raise DataError("AMAP_RETRY_LIMIT")

    def search(self, query):
        data = self.call("/v5/place/text", keywords=query, region="广州", city_limit="true",
                         page_size=10, page_num=1, show_fields="business,photos")
        return [normalize_poi(p) for p in data["pois"]]


def line_points(part):
    value = part.get("polyline", "")
    return parse_polyline(value.get("polyline") if isinstance(value, dict) else value)


def leg_of(path, mode):
    walk = mode == "walking"
    try:
        cost = path["cost"]
        seconds = int(cost["duration"])
        meters = int(path["distance"])
        walk_m = meters if walk else int(path["walking_distance"])
        if min(seconds, meters) <= 0 or walk_m < 0:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise DataError("AMAP_INCOMPLETE_" + mode) from None
    points, lines = [], []
    for step in path.get("steps", []):
        points.extend(line_points(step))
    for seg in path.get("segments", []):
        for step in (seg.get("walking") or {}).get("steps", []):
            points.extend(line_points(step))
        for bus in (seg.get("bus") or {}).get("buslines", [])[:1]:
            lines.append(bus["name"].split("(")[0])
            points.extend(line_points(bus))
        if seg.get("railway"):
            lines.append(seg["railway"].get("name") or "铁路")
            points.extend(line_points(seg["railway"]))
    fee = cost.get("transit_fee")
    label = "步行" if walk else " → ".join(lines) or "公共交通"
    return dict(mode=mode, source="amap", seconds=seconds, minutes=ceil(seconds / 60),
                meters=meters, walk_m=walk_m, transfers=max(0, len(lines)-1),
                cost_cny=0 if walk else (float(fee) if fee else None),
                summary=f"{label}，{ceil(seconds / 60)} 分钟，步行 {walk_m} 米",
                polyline=simplify(points))


class Matrix(dict):
    """Lazy directed OD lookup for both optimizer.route() and harness.Routes."""
    def __init__(self, api, config, problem):
        super().__init__()
        self.api, self.cfg = api, config
        self.places = problem["places"]
        self.error = None
        self.home = problem["end"]["place_id"]
        self.terminal_only = self.home != problem["start"]["place_id"]

    def lookup(self, a, b, mode=None, depart=None):
        return self.get(a["id"] + "|" + b["id"])

    def get(self, key, default=None):
        a, b = key.split("|")
        if a == b or (self.terminal_only and a == self.home):
            return default
        if self.error:
            raise self.error
        if key not in self:
            try:
                if self.api.frozen_edges is not None:
                    if key not in self.api.frozen_edges:
                        raise DataError("REPLAY_MISSING_EDGE_" + key)
                    self[key] = self.api.frozen_edges[key]
                    self.api.hits += 1
                else:
                    self[key] = self.fetch(self.places[a], self.places[b])
                self.api.recorded_edges[key] = self[key]
            except Exception as exc:
                # harness.Routes catches provider exceptions. Propagate after the audit
                # as well so missing data cannot silently become a successful method.
                self.error = exc
                raise
        return self[key]

    def fetch(self, a, b):
        params = dict(origin=fmt_loc(a["lng"], a["lat"]), destination=fmt_loc(b["lng"], b["lat"]),
                      show_fields="cost,polyline")
        data = self.api.call("/v5/direction/walking", **params)
        paths = data.get("route", {}).get("paths") or []
        if paths and int(paths[0]["distance"]) <= self.cfg["walk_limit_m"]:
            return leg_of(paths[0], "walking")
        city = self.cfg["transit_city"]
        data = self.api.call("/v5/direction/transit/integrated", **params, city1=city, city2=city,
                             strategy=0, AlternativeRoute=1, date=self.cfg["date"],
                             time=self.cfg["transit_depart"])
        routes = data.get("route", {}).get("transits") or []
        if not routes:
            raise DataError(f"AMAP_NO_TRANSIT_{a['id']}_{b['id']}")
        return leg_of(routes[0], "transit")
