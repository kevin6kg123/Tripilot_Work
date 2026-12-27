"""A keeps the model's timetable. B changes only the travel legs and downstream clock."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from copy import deepcopy
from math import ceil
from time import perf_counter

from backend.app.optimizer.common import (active, clock, days_of, fits, iso, leg_minutes,
                                          meals_for, minute, stay_bounds)
from backend.app.tools.amap import haversine_m
from experiments.amap_lite import DataError


def context(problem, base):
    """Common committed prefix, including any visit in progress when the event fires."""
    origin, start = problem["start"]["place_id"], problem["start"]["time"]
    prefix = [dict(id="origin", kind="home", place_id=origin, start=start, end=start,
                   locked=False, status="planned", leg=None, note="")]
    if base is not None:
        now = problem["now_iso"]
        prefix = deepcopy([i for i in active(base)[:-1] if i["start"] < now])
        last = prefix[-1]
        resume = iso(minute(now) + problem["event"]["minutes"])
        if last["end"] < resume:
            prefix.append(dict(id="delay", kind="buffer", place_id=last["place_id"], leg=None,
                               start=last["end"], end=resume, locked=True, status="done",
                               note="11:00 触发延误 60 分钟"))
    used = {i["place_id"] for i in prefix}
    pending = meals_for(problem["meal_windows"], minute(start), minute(problem["end"]["latest"]))
    for i in prefix:
        for w in pending[:]:
            if i["kind"] == "meal" and fits([w], minute(i["start"]), minute(i["end"])):
                pending.remove(w)
                break
    return (prefix, [k for k in problem["candidates"] if k not in used],
            [[iso(a)[11:], iso(b)[11:]] for a, b in pending])


def prompt_for(p, prefix, ids, pending):
    def describe(pid):
        place = p["places"][pid]
        return f"{pid} {place['name']} ({place['lng']},{place['lat']})"

    lines = []
    for pid in ids:
        place = p["places"][pid]
        lo, normal, hi = stay_bounds(place)
        windows = "、".join("-".join(w) for w in place["open_hours"]["windows"]) or "未知"
        tags = "摄影" if "photography" in place["tags"] else "餐厅" if place["category"] == "food" else "景点"
        lines.append(f"{describe(pid)} {tags} 营业{windows} 建议{normal}分钟 可调{lo}-{hi}分钟")
    last = prefix[-1]
    end = p["end"]
    ticket = p.get("departure_ticket")
    extra = f"锁定车票{ticket['depart'][11:]}发车，需提前{ticket['entry_buffer_min']}分钟到站。" if ticket else ""
    if p.get("event"):
        extra += "11:00延误60分钟，之前的行程已固定，只输出续程。"
    meals = "、".join("-".join(w) for w in pending) or "无"
    must = "、".join(k for k in p["must"] if k in ids) or "无"
    style = "优先摄影机位" if p["variant"] == "photo" else "均衡安排"
    return (
        f"请直接规划广州{p['travelers']}人摄影美食一日游，{style}。禁止调用工具、读文件、访问网络，自己估算交通。"
        f"{last['end'][:10]} {last['end'][11:]}从{describe(last['place_id'])}出发，"
        f"{end['latest'][11:]}前到达终点{describe(end['place_id'])}。{extra}"
        f"必去编号：{must}。用餐窗口：{meals}，每窗安排一餐，整餐落在窗内。"
        "在遵守开放时间、停留和返程条件下尽量多游览，允许舍弃非必去点。"
        "相邻点步行路程不超过1200米用walking，否则用transit公交或地铁。候选如下："
        + "；".join(lines) +
        "。只输出一个严格JSON对象，键items对应按访问顺序的数组，不要Markdown或解释。"
        "不含起点，必须含最后的终点，终点开始结束均为到达时刻。每项必填六个键："
        "id为上述地点编号，start和end为当日HH:MM字符串，mode为从上一站到这里的walking或transit，"
        "minutes为该段总交通整数分钟，walk_m为该段步行整数米含公交接驳。不单列交通或等待节点。"
        "即便全部约束不能同时满足也请输出包含所有必去点的尝试行程，保留实际超时，不要输出空数组。"
    )


def event_json(stdout):
    last = None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "error":
            raise DataError("LLM_ERROR_EVENT")
        part = event.get("part") or {}
        if event.get("type") in ("tool_use", "tool_call"):
            raise DataError("LLM_USED_TOOL")
        if event.get("type") == "text":
            text = part.get("text") or event.get("text")
            if isinstance(text, str) and text.strip():
                last = text.strip()
    if not last:
        raise DataError("LLM_NO_TEXT")
    start = last.find("{")
    if start == -1:
        raise DataError("LLM_NOT_JSON")
    try:
        value, _ = json.JSONDecoder().raw_decode(last[start:])
        return value["items"]
    except (ValueError, KeyError, TypeError):
        raise DataError("LLM_INVALID_JSON") from None


def invoke(prompt, cfg):
    exe = shutil.which("local-llm-cli") or shutil.which("local-llm-cli")
    if not exe:
        raise DataError("LLM_CLI_NOT_FOUND")
    # A .cmd wrapper is interpreted by cmd.exe. Only pass a single plain text argument.
    if exe.lower().endswith((".cmd", ".bat")) and re.search(r'["&|<>^%!\r\n]', prompt):
        raise DataError("LLM_UNSAFE_CMD_ARGUMENT")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("AMAP_")}
    with tempfile.TemporaryDirectory(prefix="tripilot-prompt-") as cwd:
        result = subprocess.run([exe, "run", "--format", "json", "-m", cfg["model"], prompt],
                                cwd=cwd, env=env, capture_output=True, stdin=subprocess.DEVNULL,
                                timeout=cfg["timeout_s"], check=False)
    if result.returncode:
        detail = next((e for e in ("EPERM", "EACCES", "AccessDenied")
                       if e.encode() in result.stderr), "")
        raise DataError(f"LLM_EXIT_{result.returncode}" + ("_" + detail if detail else ""))
    return event_json(result.stdout.decode("utf-8", "replace"))


def validate(raw, p, ids):
    if not isinstance(raw, list) or not raw or len(raw) > 50:
        raise DataError("LLM_INVALID_ITEMS")
    result = []
    for i, stop in enumerate(raw):
        if not isinstance(stop, dict):
            raise DataError("LLM_INVALID_STOP")
        valid = [p["end"]["place_id"]] if i == len(raw)-1 else ids
        if stop.get("id") not in valid or stop.get("mode") not in ("walking", "transit"):
            raise DataError("LLM_INVALID_ID_OR_MODE")
        for field in ("minutes", "walk_m"):
            if type(stop.get(field)) is not int or stop[field] < 0:
                raise DataError("LLM_INVALID_" + field)
        for field in ("start", "end"):
            value = stop.get(field)
            if not isinstance(value, str) or not re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", value):
                raise DataError("LLM_INVALID_TIME")
        result.append({k: stop[k] for k in ("id", "start", "end", "mode", "minutes", "walk_m")})
    return result


def model_record(p, cfg, prefix, ids, pending, replay):
    prompt = prompt_for(p, prefix, ids, pending)
    digest = hashlib.sha256(prompt.encode()).hexdigest()
    if replay is not None:
        if replay["prompt_sha256"] != digest or replay["model"] != cfg["model"]:
            raise DataError("REPLAY_PROMPT_MISMATCH")
        # Keep the measured model latency as provenance. Replay wall time
        # is accounted for separately by the runner.
        return dict(replay, replayed=True)
    record = dict(model=cfg["model"], prompt_sha256=digest, replayed=False)
    t0 = perf_counter()
    try:
        record["items"] = validate(invoke(prompt, cfg), p, ids)
        record["source"] = "llm"
    except (DataError, subprocess.TimeoutExpired, OSError) as err:
        reason = str(err) if isinstance(err, DataError) else "LLM_" + type(err).__name__
        record.update(source="fallback_25kmh", failure=reason)
    record["elapsed_ms"] = round((perf_counter()-t0)*1000, 3)
    return record


def stop_item(index, pid, p, leg, a, b, last):
    kind = "meal" if p["places"][pid]["category"] == "food" else "visit"
    return dict(id=f"a_{index}", kind="home" if last else kind, place_id=pid, leg=leg,
                start=iso(a), end=iso(b), locked=False, status="planned", note="")


def direct(p, cfg, base, replay=None):
    items, ids, pending = context(p, base)
    record = model_record(p, cfg, items, ids, pending, replay)
    record["prefix_length"] = len(items)
    if record["source"] == "llm":
        stops = validate(record["items"], p, ids)
        midnight = minute(p["start"]["time"][:10] + "T00:00")
        for n, s in enumerate(stops, 1):
            leg = dict(source="estimate", mode=s["mode"], minutes=s["minutes"], walk_m=s["walk_m"],
                       meters=s["walk_m"] if s["mode"] == "walking" else None, cost_cny=None,
                       summary=f"模型估算 {s['minutes']} 分钟", polyline=[])
            items.append(stop_item(n, s["id"], p, leg, midnight + clock(s["start"]),
                                   midnight + clock(s["end"]), n == len(stops)))
    else:
        for n, pid in enumerate([*ids, p["end"]["place_id"]], 1):
            prev, place = p["places"][items[-1]["place_id"]], p["places"][pid]
            meters = haversine_m(prev["lng"], prev["lat"], place["lng"], place["lat"])
            mins = ceil(meters * .06 / cfg["fallback_kmh"])
            leg = dict(source="estimate", mode="transit", minutes=mins, meters=round(meters),
                       walk_m=None, cost_cny=None, summary="回退：直线距离按 25 km/h 估时", polyline=[])
            a = minute(items[-1]["end"]) + mins
            items.append(stop_item(n, pid, p, leg, a, a+place["stay_min"], n > len(ids)))
    return dict(days=days_of(items), variant="direct"), record


def retime(reference, prefix_length, matrix):
    original = active(reference)
    items = deepcopy(original[:prefix_length])
    for i in range(prefix_length, len(original)):
        item = deepcopy(original[i])
        prev = original[i-1]
        wait = max(0, minute(item["start"]) - minute(prev["end"]) - leg_minutes(item["leg"]))
        stay = minute(item["end"]) - minute(item["start"])
        src, dst = prev["place_id"], item["place_id"]
        leg = matrix.get(f"{src}|{dst}")
        a = minute(items[-1]["end"]) + leg_minutes(leg) + wait
        item.update(leg=leg, start=iso(a), end=iso(a + stay))
        items.append(item)
    return dict(days=days_of(items), variant="retimed")
