"""Intercity rail planning for the pipeline: pick one outbound and one return train from the 12306 public timetable.

Only used when the destination city differs from the origin city. Trains the user typed in always win (per leg).
Nothing is invented: if 12306 is unreachable or returns no train, the caller keeps the user-import mode and gets a reason.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from . import candidates as C
from . import matrix as M
from . import store
from .tools import amap as A
from .tools import rail

K_OPTIONS = 5               # alternatives offered per leg (besides the selected train)
ARRIVAL_SLACK_MIN = 40       # same return buffer the optimizer uses when a ticket is present
BOARD_BUFFER_MIN = 30


def needs_rail(req: dict) -> bool:
    org, dest = req.get("origin_city") or "", req.get("dest_city") or ""
    return bool(org and dest and org != dest)


def _leg_of_user_ticket(t: dict, idx: int, org: str, dest: str) -> str:
    if str(t.get("from", "")).startswith(org) and not str(t.get("from", "")).startswith(dest):
        return "outbound"
    if str(t.get("from", "")).startswith(dest):
        return "return"
    return "outbound" if idx == 0 else "return"


def user_legs(req: dict) -> set[str]:
    """Which legs the user already covered with their own ticket (source != 12306_public)."""
    org, dest = req.get("origin_city") or "", req.get("dest_city") or ""
    out = set()
    for i, t in enumerate(req.get("tickets") or []):
        if t.get("source") != "12306_public":
            out.add(_leg_of_user_ticket(t, i, org, dest))
    return out


def option_of(t: dict, selected: bool = False) -> dict:
    o = {k: t.get(k) for k in ("code", "from", "to", "depart", "arrive", "duration_min", "bookable", "source", "verified")}
    if o.get("duration_min") is None and t.get("depart") and t.get("arrive"):
        o["duration_min"] = int((datetime.fromisoformat(t["arrive"]) - datetime.fromisoformat(t["depart"])).total_seconds() // 60)
    o["booking_url"] = rail.booking_url(o)
    if selected:
        o["selected"] = True
    return o


def ticket_of(t: dict, leg: str, tid: str) -> dict:
    """12306 train -> CONTRACT Ticket (+ extra fields: leg, bookable, booking_url)."""
    return {"id": tid, "kind": "rail", "code": t["code"], "from": t["from"], "to": t["to"], "depart": t["depart"],
            "arrive": t["arrive"], "source": "12306_public", "verified": True, "leg": leg,
            "bookable": t.get("bookable"), "duration_min": t.get("duration_min"), "booking_url": rail.booking_url(t)}


def _station_place(name: str, cli, city_code: str) -> dict | None:
    sp = C._station_pois(name, cli)
    return dict(sp, citycode=sp.get("citycode") or city_code) if sp else None


def _distinct(trains: list[dict]) -> list[dict]:
    """Keep the best-ranked entry per (code, departure): one train often shows up once per terminal station pair."""
    seen, out = set(), []
    for t in trains:
        k = (t["code"], t["depart"])
        if k not in seen:
            seen.add(k)
            out.append(t)
    return out


def plan_rail(req: dict, say=lambda m: None) -> dict:
    """Returns {"tickets": [auto tickets], "options": {"outbound": [...], "return": [...]}, "meta": {...}, "unverified": [...],
    "notes": [...], "ok": bool}. Never raises on network problems."""
    org, dest = req["origin_city"], req["dest_city"]
    have = user_legs(req)
    res = {"tickets": [], "options": {"outbound": [], "return": []}, "meta": {}, "unverified": [], "notes": [], "ok": False}
    need = [l for l in ("outbound", "return") if l not in have]
    if not need:
        res.update(ok=True)
        res["notes"].append("去程、返程车次均由用户提供，未自动选车")
        return res
    d_out = req["date_start"]
    d_ret = (req.get("latest_home") or "")[:10] or (date.fromisoformat(d_out) + timedelta(days=max(int(req.get("days", 1)) - 1, 0))).isoformat()
    cli = A.get_client()
    try:
        org_names = rail.city_stations(org)[:3]
        dest_names = rail.city_stations(dest)[:2]
    except Exception as e:
        res["unverified"].append(f"12306 站点表不可用（{type(e).__name__}），未能自动选车，请自行在 12306 查询并导入车次")
        return res
    if not org_names or not dest_names:
        res["unverified"].append(f"未找到 {org if not org_names else dest} 的铁路客运站，未能自动选车")
        return res

    home = {"name": req["home"]["name"], "lng": req["home"]["lng"], "lat": req["home"]["lat"], "citycode": req.get("origin_citycode", "")}
    st_cache: dict[str, tuple[int, int] | None] = {}

    def station_minutes(name: str) -> tuple[int, int] | None:
        """(home -> station, station -> home) minutes by AMap, for the station a train really uses. None = cannot verify."""
        if name not in st_cache:
            st_cache[name] = None
            sp = _station_place(name if name.endswith("站") else name, cli, req.get("origin_citycode", ""))
            if sp and sp.get("lng") is not None:
                try:
                    st_cache[name] = (int(M.matrix_fn(home, sp, None, req["earliest_depart"])["minutes"]),
                                      int(M.matrix_fn(sp, home, None, req.get("latest_home"))["minutes"]))
                except Exception:
                    pass
        return st_cache[name]

    say(f"计算 {org} 各车站到站时间")
    known = {n: station_minutes(n) for n in org_names}
    known = {n: v for n, v in known.items() if v}
    if not known:
        res["unverified"].append(f"{org} 的车站未能经高德核验或算不出到站时间，未能自动选车")
        return res
    min_acc, min_egr = min(v[0] for v in known.values()), min(v[1] for v in known.values())

    out_trains, ret_trains = [], []
    for nm in known:
        say(f"查询 12306：{nm}⇄{'/'.join(dest_names)}")
        for dn in dest_names:
            try:
                if "outbound" in need:
                    out_trains += rail.query(d_out, nm, dn, log=store.log_call)
                if "return" in need:
                    ret_trains += rail.query(d_ret, dn, nm, log=store.log_call)
            except Exception as e:
                res["unverified"].append(f"12306 查询失败（{type(e).__name__}）")
    # de-duplicate (a train can appear in several queries), then re-check each candidate with ITS OWN station's access time
    uniq = lambda ts: list({(t["code"], t["depart"], t["from"], t["to"]): t for t in ts}.values())
    # Rank EVERY catchable train (not just the first few the timetable lists): feasible = we reach the station in time with
    # the boarding buffer (outbound) / get home on time with the arrival slack (return). Best first; the first one is the
    # locked ticket, the following K_OPTIONS are the "换一班" candidates.
    outs, rets = [], []
    t_early, t_home = datetime.fromisoformat(req["earliest_depart"]), datetime.fromisoformat(req["latest_home"])
    if "outbound" in need:
        scored = []
        for t in uniq(out_trains):
            m = station_minutes(t["from"])
            if not m:
                continue
            slack = (datetime.fromisoformat(t["depart"]) - t_early).total_seconds() / 60 - (m[0] + BOARD_BUFFER_MIN)
            if slack < 0:
                continue
            arr_min = (datetime.fromisoformat(t["arrive"]) - t_early).total_seconds() / 60
            scored.append((arr_min + (0 if t["bookable"] else 600) + (45 if slack < 15 else 0) + 0.3 * (t.get("duration_min") or 0), t["depart"], t))
        outs = _distinct([x[2] for x in sorted(scored, key=lambda x: x[:2])])
    if "return" in need:
        scored = []
        for t in uniq(ret_trains):
            m = station_minutes(t["to"])
            if not m:
                continue
            margin = (t_home - datetime.fromisoformat(t["arrive"])).total_seconds() / 60 - (m[1] + ARRIVAL_SLACK_MIN)
            if margin < 0:
                continue
            gap = (t_home - datetime.fromisoformat(t["depart"])).total_seconds() / 60     # later departure = more time at the destination
            scored.append((gap + (0 if t["bookable"] else 600) + (45 if margin < 15 else 0) + 0.3 * (t.get("duration_min") or 0), t["depart"], t))
        rets = _distinct([x[2] for x in sorted(scored, key=lambda x: x[:2])])
    outs, rets = outs[:K_OPTIONS + 1], rets[:K_OPTIONS + 1]
    if ("outbound" in need and not outs) or ("return" in need and not rets):
        if not res["unverified"]:
            res["unverified"].append(f"12306 未查到 {d_out}（去）/{d_ret}（返）满足时间的 {org}⇄{dest} 车次（可能超出预售期或网络不可用），请自行查询并导入车次")
        return res
    if outs:
        res["tickets"].append(ticket_of(outs[0], "outbound", "r_out"))
        res["options"]["outbound"] = [option_of(t) for t in outs[1:]]
    if rets:
        res["tickets"].append(ticket_of(rets[0], "return", "r_ret"))
        res["options"]["return"] = [option_of(t) for t in rets[1:]]
    first = outs[0] if outs else None
    last = rets[0] if rets else None
    res["meta"] = {"origin_station": (first or {}).get("from") or (last or {}).get("to"), "dest_stations": dest_names,
                   "origin_stations": list(known), "outbound_date": d_out, "return_date": d_ret,
                   "access_min": known.get((first or {}).get("from"), (None,))[0] if first else None,
                   "egress_min": known.get((last or {}).get("to"), (None, None))[1] if last else None}
    res["ok"] = True
    return res


def find_train(leg: str, code: str, depart: str, plan: dict) -> dict | None:
    """Look the requested train up in rail_options first, then in a fresh 12306 query for that day."""
    for o in (plan.get("rail_options") or {}).get(leg, []):
        if o["code"] == code and o["depart"] == depart:
            return o
    meta = plan.get("rail_meta") or {}
    if not meta:
        return None
    day = depart[:10]
    for org_st in meta.get("origin_stations") or [meta["origin_station"]]:
        for d in meta["dest_stations"]:
            a, b = (org_st, d) if leg == "outbound" else (d, org_st)
            for t in rail.query(day, a, b, log=store.log_call):
                if t["code"] == code and t["depart"] == depart:
                    return t
    return None
