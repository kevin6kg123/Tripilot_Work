"""Live Tripilot walkthrough. Run from the repository with py -3.11 tests/e2e_walkthrough.py."""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from docx import Document
from playwright.sync_api import TimeoutError as PlaywrightTimeout, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.getenv("TRIPILOT_URL", "http://127.0.0.1:8765").rstrip("/")
NEED = "明天两个人从琶洲出发，在广州玩一天。喜欢摄影和美食，想慢慢逛，一定要去沙面，不去广州塔。预算 600 元，晚上 9 点前回到琶洲。"
LATE = "晚出发 60 分钟"
PRIVATE = re.compile(r"(?i)(?:(?<![a-z])[a-z]:[\\/]|file:/+|/Users/|/home/)[^\s]+|(?:key|token|secret|securityJsCode)\s*[=:]\s*[^&\s]+|\b[a-z0-9_-]{30,}\b|[\w.+-]+@[\w.-]+\.\w+|(?<!\d)1[3-9]\d{9}(?!\d)")


def clean(value):
    s = re.sub(r"(https?://[^\s?#]+)[?#][^\s]*", r"\1", str(value))
    return PRIVATE.sub("[已隐去]", s).replace("|", "／").replace("\n", " ")[:400]


@contextmanager
def session(folder, size, video=False):
    """Use a new, disposable profile so no personal history enters the capture."""
    folder.mkdir(parents=True, exist_ok=True)
    opts = {}
    if video:
        opts.update(record_video_dir=folder, record_video_size=size)
    if exe := os.getenv("TRIPILOT_TEST_CHROME"):
        opts.update(executable_path=exe, args=["--single-process", "--in-process-gpu",
                                              "--use-angle=swiftshader", "--disable-features=MojoIpcz"])
    with tempfile.TemporaryDirectory(dir=folder, ignore_cleanup_errors=True) as profile, sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            profile, viewport=size, locale="zh-CN", timezone_id="Asia/Shanghai",
            accept_downloads=True, downloads_path=folder / "downloads", **opts)
        try:
            page = ctx.pages[0]
            page.set_default_timeout(12_000)
            yield page
        finally:
            ctx.close()


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def link(page, name):
    return page.get_by_role("link", name=name, exact=True)


def timeline(page):
    return page.locator(".timeline .node").evaluate_all(r"""nodes => nodes.map(n =>
        [n.querySelector('time').textContent, n.querySelector('strong').textContent,
         n.querySelector('small').textContent.match(/至 (\d\d:\d\d)/)?.[1]])""")


def choose_visit(page):
    nodes = page.locator(".node:not(.is-active)").filter(has_text="游览")
    check(nodes.count(), "没有可切换的游览节点")
    match = nodes.filter(has_text="沙面")
    node = (match if match.count() else nodes).first
    number = node.locator(".dot").inner_text()
    name = node.locator("strong").inner_text()
    node.click()
    return number, name


def verify_pin(page, number, name):
    pin = page.locator(".map .pin.is-active").first
    pin.wait_for(timeout=25_000)
    check(number in pin.inner_text().split("·") and pin.get_attribute("aria-label") == name,
          f"时间轴选中 {number} {name}，地图选中 {pin.inner_text()} {pin.get_attribute('aria-label')}")
    check(page.locator(".node.is-active .dot").inner_text() == number and
          page.locator(".detail h2").inner_text() == name, "时间轴与详情不一致")


def download_word(page, target):
    with getattr(page, "page", page).expect_download(timeout=150_000) as pending:
        link(page, "导出 Word").click()
    dl = pending.value
    check(dl.suggested_filename.lower().endswith(".docx"), "下载扩展名不是 docx")
    dl.save_as(target)
    check(dl.failure() is None and target.stat().st_size > 0, "下载未完成或文件为空")
    doc = Document(target)
    check(doc.paragraphs or doc.tables, "文档没有段落和表格")
    return f"{target.stat().st_size:,} 字节，python-docx 打开成功，{len(doc.paragraphs)} 段、{len(doc.tables)} 张表"


def replan(page, label, on_card=None):
    with getattr(page, "page", page).expect_response(
            lambda r: urlsplit(r.url).path == "/api/replan" and r.request.method == "POST",
            timeout=150_000) as pending:
        button(page, label).click()
        if label == "完成打卡" and page.locator("#ci-note").is_visible():
            if on_card:
                on_card()
            button(page, "确认打卡").click()
    response = pending.value
    check(response.ok, f"/api/replan 返回 HTTP {response.status}")
    event = response.request.post_data_json["event"]
    expected = {LATE: "delay", "出发": "done", "完成打卡": "done", "多玩 15 分钟": "extend", "跳过": "skip"}
    check(event["type"] == expected[label], f"{label} 发出了错误的事件类型")
    if label in (LATE, "多玩 15 分钟"):
        check(event.get("minutes") == (60 if label == LATE else 15), "请求中的分钟数不符")
    data = response.json()
    page.locator(".go-head [role=status], .replan .log:text('正在重新计算')").first.wait_for(state="hidden")
    page.wait_for_timeout(350)
    return data, event


def mobile_action(page, label, on_card=None):
    card = page.locator(".go-card")
    before = card.locator("h1").inner_text()
    def duration():
        times = re.findall(r"(\d\d):(\d\d)", card.locator(".eyebrow").inner_text())
        start, end = (int(h) * 60 + int(m) for h, m in times)
        return (end - start) % 1440
    stay = duration()
    data, event = replan(page, label, on_card)
    items = [it for day in data["days"] for it in day["items"]]
    item = next((it for it in items if it["id"] == event["item_id"]), None)
    after = card.locator("h1").inner_text()
    log = clean((data.get("replan_log") or [""])[-1])
    if (event["type"] in {"skip", "extend"} and not data.get("feasible", True)
            and before == after and duration() == stay and "无法重排" in log
            and page.locator(".go .log").is_visible()):
        return "保留原行程。" + log
    if event["type"] == "done":
        check(item and item["status"] == "done" and before != after, f"打卡后未完成或未切站。{log}")
    elif event["type"] == "skip":
        check((not item or item["status"] == "skipped") and before != after, f"跳过后仍是 {after}。{log}")
    else:
        check(before == after and duration() == stay + 15, f"{before} 未按预期增加 15 分钟。{log}")
        return f"{before} 停留 {stay} → {duration()} 分钟"
    return f"{before} → {after}"


class Walkthrough:
    def __init__(self, folder):
        self.folder = folder
        self.steps, self.events, self.issues = [], [], []
        self.stage, self.trip, self.version = "首页", "", ""

    def watch(self, page):
        self.page = page
        self.version = page.evaluate("navigator.userAgent.match(/(?:Headless)?Chrome\\/([\\d.]+)/)?.[1] || ''")
        def log(kind, detail, url=""):
            self.events.append(dict(time=datetime.now().isoformat(timespec="seconds"),
                                    step=self.stage, kind=kind, detail=clean(detail),
                                    url=clean(url.split("?")[0].split("#")[0])))
        page.on("pageerror", lambda err: log("pageerror", err))
        page.on("crash", lambda _: log("crash", "页面崩溃"))
        page.on("console", lambda m: log("console", m.text, m.location.get("url", "")) if m.type == "error" else None)
        page.on("requestfailed", lambda req: log("requestfailed", req.failure, req.url))
        page.on("response", lambda r: log("http", f"HTTP {r.status}", r.url) if r.status >= 400 else None)

    def shot(self, name, detail="", full=False):
        p = self.page
        p.wait_for_timeout(350)
        file = self.folder / f"{len(self.steps)+1:02d}-{name}.png"
        p.screenshot(path=file, full_page=full, timeout=25_000)
        shot = file.relative_to(ROOT).as_posix()
        self.steps.append((self.stage, clean(detail), shot))
        overflow = p.evaluate("document.documentElement.scrollWidth - innerWidth")
        if overflow > 1:
            self.issues.append((2, self.stage, f"页面横向溢出 {overflow}px", shot))
        print(self.stage, clean(detail), shot, flush=True)
        return shot

    @contextmanager
    def step(self, title, severity=1):
        self.stage = title
        try:
            yield
        except Exception as exc:
            msg = clean(str(exc).split("Call log:")[0])
            try:
                extra = self.page.locator(".message, .map-error, #toast, .progress [role=status]").all_inner_texts()
                msg += " " + clean(" ".join(extra))
                shot = self.shot("failed", msg)
            except Exception:
                shot = ""
            self.issues.append((severity, title, msg, shot))
        finally:
            if not self.page.is_closed() and self.page.locator("dialog[open]").count():
                self.page.keyboard.press("Escape")
            self.report()
            if self.page.is_closed():
                raise RuntimeError("浏览器已退出，详情见事件记录")

    def home(self):
        self.page.goto(BASE + "/", wait_until="commit")
        self.page.locator("#need").wait_for(timeout=35_000)

    def run(self):
        p = self.page
        with self.step("首页填写广州一日游需求并生成", 0):
            self.home()
            p.locator("#need").fill(NEED)
            self.shot("home", NEED, True)
            started = time.monotonic()
            p.locator("form:visible button[type=submit]").click()
            p.locator(".step, .workbench, .message").first.wait_for(timeout=30_000)
            if p.locator(".progress").count():
                self.shot("generating", "已提交，页面显示真实任务进度")
            p.locator(".workbench, .message, .progress h1:text('这次没有排成')").first.wait_for(timeout=300_000)
            if not p.locator(".workbench").count():
                raise AssertionError(p.locator("main").first.inner_text())
            self.trip = p.url.split("/trip/")[-1]
            elapsed = time.monotonic() - started
            p.wait_for_timeout(2500)
            self.shot("workbench", f"{self.trip}，生成耗时 {elapsed:.1f} 秒，{len(timeline(p))} 个节点")
        if self.trip:
            self.desktop()
            self.phone()
        self.audit()

    def desktop(self):
        p = self.page
        with self.step("工作台点击另一个游览节点，核对地图编号和景点详情"):
            number, name = choose_visit(p)
            p.wait_for_timeout(900)
            verify_pin(p, number, name)
            self.shot("map", f"选中 {number} 号 {name}，地图高亮与详情一致")
        with self.step("点击景点详情中的「去看拍照姿势」", 2):
            guide = button(p, "去看拍照姿势")
            if guide.count():
                guide.click()
                self.shot("guide", "打开景点拍照指南")
                p.locator(".guide .guide-loading").wait_for(state="hidden", timeout=150_000)
                poses = p.locator(".guide .poses li")
                check(poses.count(), "打开后没有姿势卡片。" + p.locator(".guide-body").inner_text()[:120])
                poses.first.scroll_into_view_if_needed()
                self.shot("poses", f"加载 {poses.count()} 张姿势卡片")
                p.locator(".guide").get_by_text("关闭", exact=True).click()
            else:
                self.shot("no-guide", "未显示该入口，跳过")
        with self.step("点击底部行程体检并查看检查明细"):
            p.locator(".metrics button.status").click()
            p.locator(".drawer[open] .checks li").first.wait_for()
            self.shot("checks", f"{p.locator('.drawer .checks li').count()} 条检查明细")
            button(p, "关闭").click()
        with self.step("工作台点击「晚出发 60 分钟」，对照调整前后时间轴"):
            before = timeline(p)
            self.shot("before-delay", "调整前时间轴")
            data, _ = replan(p, LATE)
            after = timeline(p)
            (self.folder / "timeline.json").write_text(json.dumps(dict(before=before, after=after), ensure_ascii=False, indent=2), encoding="utf-8")
            log = clean((data.get("replan_log") or [""])[-1])
            check(after and before != after, f"时间轴没有变化。{log}")
            self.shot("after-delay", f"节点 {len(before)} → {len(after)}。{log}")
        with self.step("点击「对比」，查看两列路线和指标"):
            link(p, "对比").click()
            p.locator(".compare-grid, .message").first.wait_for(timeout=150_000)
            check(p.locator(".compare-col .facts").count() == 2, "未显示两列方案指标")
            p.wait_for_timeout(2300)
            self.shot("compare", "普通排法与 Tripilot 两列均可见", True)
            link(p, "返回工作台").click()
        with self.step("返回工作台，点击「导出 Word」并用 python-docx 打开"):
            if "/trip/" not in p.url:
                p.goto(f"{BASE}/#/trip/{self.trip}", wait_until="commit")
            info = download_word(p, self.folder / "trip.docx")
            self.shot("word", info)

    def phone(self):
        p = self.page
        with self.step("切换到 375×812，进入出行模式"):
            p.set_viewport_size(dict(width=375, height=812))
            link(p, "进入出行模式").click()
            p.locator(".go-card").wait_for()
            self.shot("phone", "当前站与底部操作栏")
        retry = []
        for label, slug in [("出发", "start"), ("完成打卡", "checkin"), ("跳过", "skip"), ("多玩 15 分钟", "extend")]:
            if label == "出发" and not button(p, label).count():
                continue
            with self.step(f"375 宽出行模式点击「{label}」"):
                result = mobile_action(p, label, lambda: self.shot("card", "打卡确认框"))
                self.shot(slug, result)
                if result.startswith("保留原行程"):
                    retry.append((label, slug))
        if retry and "用餐" in p.locator(".go-card .eyebrow").inner_text():
            with self.step("完成用餐打卡，在后续景点复测受限操作"):
                self.shot("finish-meal", mobile_action(p, "完成打卡"))
                for label, slug in retry:
                    self.shot(slug + "-visit", label + "，" + mobile_action(p, label))

    def audit(self):
        p = self.page
        with self.step("返回首页，检查「我已经有攻略」和「体检并修复」"):
            p.set_viewport_size(dict(width=1440, height=960))
            self.home()
            tab = button(p, "我已经有攻略")
            try:
                tab.wait_for(timeout=5000)
            except PlaywrightTimeout:
                self.shot("no-audit", "首页未显示攻略体检入口，跳过", True)
                return
            tab.click()
            sample = ROOT / "examples/audit_sample.txt"
            check(sample.exists(), "攻略体检入口可见，缺少 examples/audit_sample.txt")
            p.locator("#guide-text").fill(sample.read_text(encoding="utf-8-sig"))
            self.shot("audit-input", "粘贴 examples/audit_sample.txt")
            with p.expect_response(lambda r: urlsplit(r.url).path == "/api/audit", timeout=240_000) as info:
                button(p, "体检并修复").click()
            check(info.value.ok, f"攻略体检返回 HTTP {info.value.status}")
            p.locator(".workbench").wait_for(timeout=240_000)
            self.shot("audit-trip", "攻略体检工作台")
            p.locator(".metrics button.status").click()
            p.locator(".drawer .checks").first.wait_for()
            self.shot("audit-result", f"{p.locator('.drawer .checks').count()} 轮检查，{p.locator('.drawer .fixes li').count()} 条修复动作")

    def report(self):
        folder = self.folder.relative_to(ROOT).as_posix()
        (self.folder / "events.json").write_text(json.dumps(self.events, ensure_ascii=False, indent=2), encoding="utf-8")
        issues = self.issues.copy()
        counts = Counter(e["kind"] for e in self.events)
        groups = Counter((e["kind"], e["detail"], e["url"]) for e in self.events
                         if not (e["kind"] == "requestfailed" and "ABORTED" in e["detail"]
                                 and (urlsplit(e["url"]).hostname or "").endswith(".amap.com")))
        for (kind, detail, url), count in groups.items():
            event = next(e for e in self.events if (e["kind"], e["detail"], e["url"]) == (kind, detail, url))
            shot = next((s for step, _, s in self.steps if step == event["step"]), "")
            level = 1 if kind in ("pageerror", "crash") else 3 if "ABORTED" in detail else 2
            issues.append((level, event["step"], f"{kind} {detail} {url}（{count} 次）", shot))
        lines = ["# Tripilot 端到端走查", "", f"{datetime.now():%Y-%m-%d %H:%M} · {BASE} · Chromium {self.version} · 1440×960 / 375×812",
                 "", f"行程 `{self.trip or '未生成'}`。控制台错误 {counts['console']} 条，页面异常 {counts['pageerror'] + counts['crash']} 条，HTTP 错误 {counts['http']} 次，网络失败或取消 {counts['requestfailed']} 次。",
                 f"脱敏事件见 `{folder}/events.json`。下表按执行顺序列出操作，同一请求可能同时触发网络和控制台事件。", "", "## 按严重程度排序的问题", ""]
        for i, (level, step, msg, shot) in enumerate(sorted(issues, key=lambda it: it[0]), 1):
            lines += [f"### {i}. P{level} · {step}", "", f"按下表从首页操作到「{step}」。{msg}", "",
                      f"截图 `{shot}`" if shot else "该步未取得截图。", ""]
        if not issues:
            lines += ["已执行的步骤中未发现异常。", ""]
        canceled = len(self.events) - sum(groups.values())
        if canceled:
            lines += [f"另有 {canceled} 次高德请求被浏览器取消，已逐条记录在 events.json。", ""]
        lines += ["## 操作与证据", "", "| 操作 | 观察结果 | 截图路径 |", "|---|---|---|"]
        lines += [f"| {stage} | {detail} | `{shot}` |" for stage, detail, shot in self.steps]
        (ROOT / "docs/E2E_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    folder = ROOT / "runs/e2e" / datetime.now().strftime("%Y%m%d-%H%M%S")
    walk = Walkthrough(folder)
    with session(folder, dict(width=1440, height=960)) as page:
        walk.watch(page)
        walk.run()
        walk.report()
    return int(bool(walk.issues or any(e["kind"] in ("pageerror", "crash") for e in walk.events)))


if __name__ == "__main__":
    raise SystemExit(main())
