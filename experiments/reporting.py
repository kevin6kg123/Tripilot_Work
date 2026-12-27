"""Render the submission tables directly from the recorded observations."""
from itertools import pairwise, permutations
from statistics import median

from backend.app.optimizer.common import active, minute, stay_bounds


def val(x):
    return "—" if x is None else str(x)


def signed(x):
    return "—" if x is None else f"{x:+d}"


def ratio(ok, total):
    return f"{ok}/{total}" if total else "—"


def sample(x):
    return x["case"] if x["method"] in "CD" else f"{x['case']}·{x['repeat']}"


def repair_section(run, by_id):
    out = ["## 把 B 的行程交给 harness 修复", "",
           "E 复制同场景、同次采样的 B，重新运行核验和自动修复。"
           "脚本逐条核对 E 初检与 B 末检是否一致。"
           "修复成功率 = 最终无 FAIL 的初检失败行程数 / 初检失败行程数。"
           "初检通过和无具体行程的样本不参与计算，修不好的行程仍计入分母。", ""]
    for method in ("E", "D"):
        group = run["repair_summary"][method]
        n, ok = group["initial_failures"], group["repair_successes"]
        if n:
            out.append(f"- **{method} 修复成功率为 {ok}/{n}（{ok/n:.1%}）**，{n-ok} 份仍有 FAIL。")
        else:
            out.append(f"- {method} 没有初检失败且有具体行程的样本，修复成功率无法计算。")
    out += ["", "箭头左侧为初检，右侧为末检。场景后的数字是采样序号。"
            "轮数只计写回行程的修复，尝试后未找到可行方案记 0 轮。", "",
            "|场景·采样|方法|时间冲突|硬约束违反|修复轮数|成功|丢掉|保留|返程余量（分）|变化（分）|",
            "|---|---|---:|---:|---:|---|---:|---:|---:|---:|"]
    measured = []
    for method in ("E", "D"):
        for r in run["results"]:
            if r["method"] != method:
                continue
            x = r["metrics"]
            success = {None: "—", 1: "是", 0: "否"}[x["repair_success_rate"]]
            out.append(f"|{sample(x)}|{method}|{val(x['conflicts_before'])} → {val(x['conflicts_after'])}|"
                       f"{val(x['hard_violations_before'])} → {val(x['hard_violations_after'])}|"
                       f"{val(x['repair_rounds'])}|{success}|{val(x['dropped_visits'])}|{val(x['retained_visits'])}|"
                       f"{signed(x['return_slack_before_min'])} → {signed(x['return_slack_after_min'])}|"
                       f"{signed(x['return_slack_delta_min'])}|")
            if method == "E" and x["repair_success_rate"] is not None:
                measured.append(x)
    if not measured:
        return out

    def total(key):
        return sum(x[key] for x in measured)

    deltas = [x["return_slack_delta_min"] for x in measured if x["return_slack_delta_min"] is not None]
    out += ["", f"E 初检失败的 {len(measured)} 份行程合计有 {total('conflicts_before')} 条时间冲突，"
            f"末检剩 {total('conflicts_after')} 条。硬约束违反从 {total('hard_violations_before')} 条"
            f"变为 {total('hard_violations_after')} 条。共接受 {total('repair_rounds')} 轮修复，"
            f"原有 {total('visits_before')} 次到访，保留 {total('retained_visits')} 次、"
            f"丢掉 {total('dropped_visits')} 次。"]
    if deltas:
        out[-1] += f"计入未修好的样本后，返程余量变化的中位数为 {median(deltas):+g} 分钟。"
    out += ["", "保留按原到访地点及出现次数逐一匹配，包含用餐和已开始的游览。"
            "新增点不能抵消删点。保留地点仍可能缩短停留，余量增加不等于游览体验改善。"]
    for x in measured:
        record = by_id[x["case"], "E", x["repeat"]]
        e = record["plan"]
        if x["dropped_visits"]:
            dropped = record["visit_changes"]["dropped"]
            names = "、".join(e["places"][pid]["name"] for pid in dropped)
            out += ["", f"{sample(x)} 删去{names}，保留 {x['retained_visits']} 次到访。"]
        if x["repair_success_rate"] == 0:
            failed = [c["issue"] for c in e["harness"]["rounds"][-1]["checks"] if c["status"] == "FAIL"]
            out += ["", f"{sample(x)} 未修好，必去覆盖率 {x['must_coverage']:.0%}。"
                    f"末检仍报告“{'”、“'.join(failed)}”。"]
    return out


def report(run, edges):
    cfg, results = run["config"], run["results"]
    by_id = {(r["case"], r["method"], r["repeat"]): r for r in results}
    rows = [r["metrics"] for r in results]
    a = [x for x in rows if x["method"] == "A"]
    models = [x for x in a if x["baseline"] == "llm" and x["a_gap_min"] is not None]
    fallback = [x for x in a if x["baseline"] == "fallback_25kmh"]
    errors = [x for x in rows if x["status"] == "error"]
    prep = run["preparation"]
    total = run["amap"]
    date = cfg["date"]
    source = "离线回放" if run["replay"] else "在线实验"
    out = [
        "# 广州一日游行程对比实验",
        "",
        f"**原型实验 · {source}**　行程日 {date}（广州当地时间）　运行起点 {run['created_at']}",
        "",
        f"**样本量很小。** 只测试广州 {len(cfg['cases'])} 个场景，每个场景用相同提示词分别采样"
        f" {cfg['llm_repeats']} 次。A、B、E 各 {len(a)} 份，C、D 各 {len(cfg['cases'])} 份，共 {len(rows)} 行。"
        f"A 有 {len(models)} 条模型输出完成路网对照，{len(fallback)} 条回退。"
        f"数据或运行错误共 {len(errors)} 行，全数保留。",
    ]
    for r in results:
        for retry in r.get("llm", {}).get("retries", []):
            out += ["", f"{sample(r)} 采样时模型进程异常退出（{retry['failure']}），未取得行程，随后重试。"
                    "该次调用失败单独记录，不计作行程样本。"]
    out += ["", *repair_section(run, by_id), "",
        "## 相同访问顺序下的交通估时偏差",
        "",
        "差值 = 高德规划分钟 − A 声称分钟。正值表示低估，负值表示高估。"
        "S4 只比较延误后新估算的路段，已经开始的行程不重复计入差值。",
        "",
        "|场景|A 来源|估时段数|A 声称（分）|高德（分）|差值（分）|A 返程余量（分）|B 返程余量（分）|",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for x in a:
        cid = x["case"]
        b = by_id[cid, "B", x["repeat"]]["metrics"]
        origin = {"llm": "LLM", "fallback_25kmh": "25 km/h 回退"}.get(x["baseline"], "缺测")
        out.append(f"|{sample(x)}|{origin}|{val(x['a_estimated_legs'])}|{val(x['a_claimed_travel_min'])}|"
                   f"{val(x['a_amap_travel_min'])}|{signed(x['a_gap_min'])}|"
                   f"{signed(x['return_slack_min'])}|{signed(b['return_slack_min'])}|")
    if models:
        gaps = [x["a_gap_min"] for x in models]
        legs = [leg for x in models for leg in by_id[x["case"], "A", x["repeat"]]["leg_comparison"]]
        same_mode = sum(leg["claimed_mode"] == leg["amap_mode"] for leg in legs)
        out.extend(["", f"在完成对照的 {len(models)} 条 LLM 输出中，{sum(g>0 for g in gaps)} 条低估、"
                    f"{sum(g<0 for g in gaps)} 条高估、{gaps.count(0)} 条相同。"
                    f"差值中位数为 {median(gaps):g} 分钟。回退样本不纳入此统计。"
                    f"共比较 {len(legs)} 段，其中 {same_mode} 段的交通方式一致。"])
        if same_mode < len(legs):
            out.append("部分差值包含交通方式选择的影响。")
        for n in range(1, cfg["llm_repeats"]+1):
            train = [by_id["S2", m, n] for m in "ABE"]
            if all(r["metrics"]["status"] == "ok" and r["plan"] and active(r["plan"]) for r in train):
                a2, b2, e2 = [active(r["plan"])[-1]["end"][11:] for r in train]
                out += ["", f"S2·{n} 中，A 预计 {a2} 到广州南站，B 按相同顺序重算为 {b2}，"
                        f"E 末检行程的到站时间为 {e2}。到站期限为 17:30。"]
    else:
        out.extend(["", "本次没有可用于推断模型估时偏差的输出。"])
    out += [
        "", "## 全部场景与方法", "",
        "|场景|方法|可执行|时间冲突|硬约束违反|到访|交通（分）|步行（米）|必去覆盖|返程余量（分）|修复轮|修复成功|耗时（毫秒）|调用|命中|",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|",
    ]
    yes = {1: "是", 0: "否", None: "—"}
    for x in rows:
        cid, m = x["case"], x["method"]
        cov = x["must_coverage"]
        coverage = f"{cov:.0%}" if cid == "S5" and cov is not None else "—"
        status = {"infeasible": "无解", "error": "缺测"}.get(x["status"], yes[x["feasible_rate"]])
        if x["status"] == "fallback":
            m += "（回退）"
        out.append(f"|{sample(x)}|{m}|{status}|{val(x['conflicts'])}|{val(x['hard_violations'])}|"
                   f"{val(x['n_visits'])}|{val(x['total_travel_min'])}|{val(x['walk_m'])}|{coverage}|"
                   f"{signed(x['return_slack_min'])}|{val(x['repair_rounds'])}|{yes[x['repair_success_rate']]}|"
                   f"{x['elapsed_ms']:.3f}|{x['amap_calls']}|{x['amap_cache_hits']}|")
    if errors or fallback:
        out += ["", "### 失败与回退", ""]
        for x in errors + fallback:
            out.append(f"- {sample(x)} {x['method']} 记录为 {x['status']}，原因为 \u0060{x['failure']}\u0060。")
    out += ["", "### 按方法汇总", "",
            "|方法|可执行 / 已评测|无解|缺测|有行程且初检失败|实际接受修复的方案|",
            "|---|---:|---:|---:|---:|---:|"]
    for m in "ABCDE":
        group = [x for x in rows if x["method"] == m]
        rated = [x for x in group if x["feasible_rate"] is not None]
        ok = sum(x["feasible_rate"] for x in rated)
        empty = sum(x["status"] == "infeasible" for x in rated)
        bad = sum(bool(x["initial_failures"]) and x["status"] != "infeasible" for x in rated)
        edits = sum(bool(x["repair_rounds"]) for x in rated)
        out.append(f"|{m}|{ratio(ok,len(rated))}|{empty}|{len(group)-len(rated)}|{bad}|{edits}|")
    out += ["", "## 场景与冲突核验", ""]
    for s in cfg["cases"]:
        cid = s["id"]
        if cid == "S4":
            out.append("- S4 共用 S1 的 C 行程。11:00 触发 delay 60，已开始的节点保留，"
                       "最早 12:00 续程。A 重新生成余程，B 重算该余程，E 只修复余程，C、D 调用 replan。")
            base_plan = by_id["S1", "C", 1]["plan"]
            if base_plan:
                now = date + "T" + s["now"]
                for item in active(base_plan):
                    if item["start"] < now < item["end"]:
                        name = base_plan["places"][item["place_id"]]["name"]
                        delay = max(0, minute(now)+s["event"]["minutes"]-minute(item["end"]))
                        out[-1] += (f"触发时已在{name}，该段原定 {item['end'][11:]} 结束，"
                                    f"实际新增等待 {delay} 分钟。")
            continue
        windows = ("用餐窗口为" + "、".join("–".join(w) for w in s["meal_windows"])
                   if s["meal_windows"] else "无强制用餐窗口")
        end = "广州南站" if cid == "S2" else "琶洲"
        extra = "18:05 发车为题设锁定条件，提前 35 分钟到站，未查询车次或余票。" if cid == "S2" else ""
        out.append(f"- {cid} {s['title']}。{s['start'][1]} 琶洲出发，{s['end'][1]} 前到{end}。"
                   f"{windows}。{extra}")
    s5 = by_id["S5", "C", 1]
    if s5.get("certificate"):
        plan = s5["plan"]
        places = plan["places"]
        cert = s5["certificate"]
        hours = places["church"]["open_hours"]
        names = lambda ids: "、".join(places[k]["name"] for k in ids) or "空集"
        sets = cert["minimum_cardinality_sets"]
        out += ["", "### S5 最小冲突集", "",
                f"高德 POI {places['church']['amap_id']} 的营业周历在 {date} 匹配"
                f"“{'；'.join(hours['matched'])}”。完整周历见 test_cases.json。"
                f"四个必去点为{names(plan['constraints']['must'])}。"]
        if sets:
            core = plan["conflicts"]["must"]
            out += ["", f"优化器判定无解，逐项删除所得不可再缩减的集合为 **{names(core)}**。"
                    f"固定起终点、五小时期限、路网与营业窗口，将取消必去的地点保留为可选点，"
                    f"用精确可行性 DP 枚举全部 {len(cert['subsets'])} 个子集。"
                    f"最少 {len(sets[0])} 个必去点即会冲突，共 {len(sets)} 组同样大小的最小冲突集。", ""]
            if sets != [core]:
                out += [f"- {names(group)}" for group in sets]
            # Independent lower bound for this case: all candidates are mandatory.
            must = plan["constraints"]["must"]
            req = plan["request"]
            if set(must) == set(plan["constraints"]["candidates"]):
                travel = [sum(edges[f"{a}|{b}"]["minutes"] for a, b in pairwise(
                          [req["origin"]["place_id"], *order, req["home"]["place_id"]]))
                          for order in permutations(must)]
                stay = sum(stay_bounds(places[k])[0] for k in must)
                limit = minute(req["latest_home"]) - minute(req["earliest_depart"])
                if min(travel) + stay > limit:
                    out.append(f"另行枚举 {len(travel)} 种访问顺序，往返交通最短为 {min(travel)} 分钟，"
                               f"四点最短停留合计 {stay} 分钟。即使忽略营业窗口和等待，"
                               f"也至少需要 **{min(travel)+stay} 分钟**，超过可用的 {limit} 分钟。"
                               "因此不能把无解单独归因于教堂限时。")
            out += ["", "逐子集结果保存在 results.json 的 S5 / C / certificate 中。"
                    "空行程的时间线、缺少返程和遗漏必去点等核验项可同时失败，不能把这些计数解释为独立成因。"]
        else:
            out += ["", "本次真实输入未重现预期冲突。"]
    else:
        out += ["", "S5 未完成子集核验，不能断言最小冲突集。"]
    out += [
        "", "## 口径与限制", "",
        f"- A 使用 {cfg['model']}，输入 POI 名称、坐标、营业窗口、建议停留和约束。"
        "模型估时标为 estimate，调用或结构解析失败才按原序和直线距离 25 km/h 回退。"
        "B 仅替换交通用时，保留 A 的顺序、停留和非负等待，不额外优化。",
        "- C 用精确动态规划，S3 用 photo，其余用 balanced。D 从同一输入重新求解并启用自动修复，"
        "E 从对应 B 开始。最多三轮核验（含初检）。修复时按窗口顺延、调整停留或重排，"
        "必要时按效用从低到高删除可选景点。禁止删除必去点或改写已开始的历史。只有无 FAIL 的候选才写回。",
        f"- 步行首条路线不超过 {cfg['walk_limit_m']} 米时采用步行，否则用高德 integrated 首条公交方案。"
        f"按方向独立请求，按段向上取整到分钟。公交固定 {date} {cfg['transit_depart']}，"
        "属于高德路网规划快照，无法代表逐时路况、真实排队和实地出行实耗。",
        "- 所有方法共用九项 harness。无 FAIL 即可执行，WARNING 和 UNKNOWN 仍保留。"
        "硬约束违反为对应轮次的 FAIL 条数，时间冲突是其中 timeline、hours、route、transfer、return 的条数，"
        "含估时偏差超过 30% 的路段。返程余量为截止时间减末节点结束时间，没有额外默认缓冲。",
        "- 到访含餐厅。A 新排路段的步行米数来自模型，保留的历史路段及 B/C/D/E 来自高德并含公交接驳。"
        "必去覆盖只在 S5 有区分度，无必去时 CSV 沿用 harness 的 1。"
        "无解计为不可执行，交通、步行和余量缺测。破折号表示缺测或不适用。",
        f"- 共享 POI 准备另计 {prep['amap_calls']} 次请求、{prep['amap_cache_hits']} 次命中。"
        f"全程含准备共 {total['calls']} 次高德 HTTP 请求、{total['cache_hits']} 次缓存命中。"
        + ("使用随附的高德快照，每个方法每次采样对同一有向路段只计一次命中。"
           if run["route_source"] == "snapshot" else "按原始高德响应文件的读取次数统计命中。"),
        "- 耗时包含路网查询和核验。B 加回 A 的生成时间，E 加回 B 的耗时。"
        + ("本次为离线回放，只计重建行程的时间。llm_ms 单列原采样耗时。" if run["replay"] else
           "本次重新采样，耗时包括模型调用。") + "各方法共享缓存，不作速度排名。",
        "- 实验仅覆盖广州单日的少量手工场景，部分场景共享候选或历史，样本不独立。"
        "停留、摄影标签和偏好是实验设定。两次采样仍不足以衡量模型输出的波动，"
        "不讨论统计显著性，也不据此推断其他日期、城市或模型的总体表现。",
    ]
    return "\n".join(out) + "\n"
