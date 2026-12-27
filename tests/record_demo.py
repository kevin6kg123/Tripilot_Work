"""Record a new live Tripilot session. Trial is the default. --formal writes a separate file."""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import fitz
import imageio_ffmpeg as media
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from e2e_walkthrough import (
    ROOT, BASE, LATE, PRIVATE, session, check, button, link, timeline,
    choose_visit, verify_pin, download_word, replan,
)

OUT = ROOT / "runs/video"
SIZE = dict(width=1920, height=1080)
REQUEST = "明天两个人从琶洲出发，在广州玩一天。想拍照、吃粤菜，节奏悠闲。一定要去沙面，不去广州塔。两个人预算 600 元，晚上 9 点前回到琶洲。"
# Each cue starts on a real UI event. Times are minimum reading times, in seconds.
STORY = {
    "home": ("出发前", 9, "一天能逛几站，才赶得上晚上九点回家？"),
    "type": ("旅行需求", 4, "从琶洲出发，两个人在广州玩一天，必去沙面"),
    "budget": ("旅行需求", 5, "喜欢摄影和美食，预算 600 元，晚上九点前回到琶洲"),
    "generate": ("生成行程", 0, "提交需求，查看每一步的进度"),
    "waiting": ("生成行程", 0, "真实生成中（约 50 秒，已剪辑）"),
    "route": ("行程地图", 10, "左侧按时间排列停靠点，地图上的编号与时间轴对应"),
    "select": ("景点详情", 9, "点选「{place}」，地图和右侧详情一起切换"),
    "detail": ("景点详情", 6, "往下看景点介绍和下一站的交通信息"),
    "guide": ("拍照指南", 4, "打开「去看拍照姿势」，查看这个景点的拍摄建议"),
    "pose": ("拍照指南", 10, "查看示意图里的站位、朝向和拍摄距离"),
    "check": ("行程体检", 9, "展开体检明细，查看路线、营业时间和返程检查"),
    "proof": ("行程体检", 8, "展开本次生成的运行记录，查看每一步的实际用时"),
    "compare": ("方案对比", 9, "对照普通排法和 Tripilot 的冲突、返程余量与交通时间"),
    "sequence": ("方案对比", 7, "向下查看两份方案的核验结果和站点顺序"),
    "experiment": ("实验结果", 13, "这里汇总的是广州小样本实验，和刚才的单次行程分开统计"),
    "before": ("临时调整", 6, "回到工作台，先看原来的时间轴"),
    "delay": ("临时调整", 0, "选择「晚出发 60 分钟」，重新计算当天的行程"),
    "after": ("临时调整", 11, "对照时间轴上标出的调整，查看新的返程余量"),
    "export": ("旅行手册", 3, "点击「导出 Word」，下载调整后的行程"),
    "cover": ("旅行手册", 8, "打开刚下载的手册，从封面开始翻阅"),
    "overview": ("旅行手册", 9, "翻到行程总览，查看路线和全天安排"),
    "bookday": ("旅行手册", 9, "翻到当天的行程，查看站点介绍与拍摄建议"),
    "bookmore": ("旅行手册", 8, "继续翻阅手册中的景点和出行提示"),
    "mobile": ("出行模式", 7, "切换到手机视口，查看当前站和距最晚到家的时间"),
    "start": ("出行模式", 6, "点击「出发」，查看第一站"),
    "card": ("现场打卡", 6, "打开打卡卡片，核对计划时间，本次不添加照片"),
    "done": ("现场打卡", 6, "确认打卡，查看接下来的安排"),
    "extra": ("现场调整", 6, "点「多玩 15 分钟」，查看重排结果"),
    "skip": ("现场调整", 6, "点「跳过」，查看剩余行程能否重新安排"),
    "end": ("Tripilot", 8, "从出门到回家，当前站和返程时间都在这张卡片上"),
}

# A screen-sized parent keeps captions above modal dialogs, including inside the phone.
STAGE = """<!doctype html><html lang=zh-CN><meta charset=utf-8>
<style>
*{box-sizing:border-box}body{margin:0;background:#e5eeea;font-family:"Microsoft YaHei",sans-serif;overflow:hidden}
header{position:fixed;inset:0 0 auto;z-index:10;height:72px;background:#103f40;color:#fff;
display:grid;grid-template-columns:310px 1fr 310px;align-items:center;font-size:27px;letter-spacing:1px}
header b{padding-left:48px;font:600 27px Georgia;letter-spacing:1px}#caption{text-align:center}
#chapter{justify-self:end;margin-right:48px;font-size:20px;color:#b6e1d4}
main{position:absolute;inset:72px 0 0;display:grid;place-items:center}
iframe{width:100%;height:100%;border:none;background:#faf8f4;display:block}
main.phone{inset:0;background:radial-gradient(ellipse at center,#f6f7f0,#d5e4df)}
.phone #app{width:430px;height:932px;box-shadow:0 0 0 5px #173f40,0 18px 48px #12373739;border-radius:21px}
[hidden]{display:none!important}
</style><header><b>Tripilot</b><span id=caption></span><span id=chapter></span></header>
<main><iframe name=app id=app></iframe><iframe hidden name=card id=card></iframe></main></html>"""

CARD = """<!doctype html><html lang=zh-CN><meta charset=utf-8><style>
*{box-sizing:border-box} body{margin:0;color:#153d3e;background:#f7f6ef;
font-family:'Microsoft YaHei',sans-serif}section{width:1460px;margin:110px auto}
small{font-size:23px;letter-spacing:2px;color:#35766e}h1{font-size:55px;margin:25px 0 13px}
p{font-size:25px;line-height:1.7;color:#506868}article{display:flex;gap:32px;margin:60px 0}
article div{flex:1;background:white;padding:40px;border-top:6px solid #307767;border-radius:4px}
article div:last-child{border-color:#ad6a33}b{display:block;font:normal 90px Georgia;color:#0c5b50}
div:last-child b{color:#9d5628}h2{font-size:28px}footer{font-size:22px;color:#647975;line-height:1.8}
</style>"""


def metrics_html():
    source = ROOT / "experiments/metrics.csv"
    with source.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    sample = [r for r in rows if r["method"] == "E" and r["repair_success_rate"] != ""]
    check(sample and all(r["status"] == "ok" and float(r["initial_failures"]) > 0 for r in sample),
          "实验 E 的可评估样本为空或字段变化")
    check(all(float(r["repair_success_rate"]) == int(float(r["hard_violations_after"]) == 0) for r in sample),
          "实验 E 修复率和末检结果不一致")
    n = len(sample)
    ok = sum(float(r["repair_success_rate"]) == 1 for r in sample)
    cases = len({r["case"] for r in sample})
    return CARD + f"""<section><small>广州一日游　 /　自动修复实验</small>
    <h1>原本有冲突的攻略，修复后还有几份未通过？</h1>
    <p>方法 E 对同次采样的普通攻略（方法 B）执行核验与自动修复。</p>
    <article><div><b>{n}</b><h2>份初检未通过</h2><p>覆盖 {cases} 个广州场景</p></div>
    <div><b>{ok} / {n}</b><h2>份修复后没有 FAIL</h2><p>样本内修复成功率 {ok/n:.0%}</p></div>
    <div><b>{n-ok}</b><h2>份仍未通过</h2><p>保留在统计分母中</p></div></article>
    <footer>数据来源　experiments/metrics.csv　·　小样本离线回放<br>
    仅统计有具体行程且初检失败的样本。没有 FAIL 仍可能有警告或无法核验的项目。</footer></section></html>"""


def word_pdf(docx, pdf):
    import win32com.client
    word = win32com.client.DispatchEx("Word.Application")
    try:
        word.Visible = False
        word.DisplayAlerts = 0
        doc = word.Documents.Open(str(docx), ReadOnly=True, AddToRecentFiles=False, Visible=False)
        try:
            doc.ExportAsFixedFormat(str(pdf), 17, OpenAfterExport=False)
        finally:
            doc.Close(False)
    finally:
        word.Quit(0)


def make_book(docx, trial_office=None):
    pdf = docx.with_suffix(".pdf")
    if trial_office:
        profile = (docx.parent / "trial-profile").as_uri()
        subprocess.run([trial_office, "-env:UserInstallation=" + profile, "--headless",
                        "--convert-to", "pdf", "--outdir", docx.parent, docx], check=True, timeout=120)
    else:
        word_pdf(docx, pdf)
    pages, texts = [], []
    with fitz.open(pdf) as book:
        for i, page in enumerate(book):
            text = page.get_text()
            check(not PRIVATE.search(text), f"手册第 {i+1} 页可能包含私人信息，停止录制")
            texts.append(re.sub(r"\s+", "", text))
            pix = page.get_pixmap(matrix=fitz.Matrix(1.8, 1.8), alpha=False)
            name = f"page-{i+1:02}.jpg"
            pix.save(str(docx.parent / name), jpg_quality=91)
            pages.append(name)
    check(len(pages) >= 4, "手册页数不足，请检查导出")
    # Serve only the images from this run. No OS path or browser chrome is visible.
    html = CARD + """<style>
    body{display:flex;justify-content:center;align-items:center;height:100vh;gap:65px;background:#e1eae6}
    figure{margin:0;display:flex;align-items:center;gap:24px}img{height:91vh;box-shadow:0 7px 27px #153d3e2b}
    button{border:1px solid #a9bfba;font-size:22px;padding:16px 25px;border-radius:35px;
    color:#134847;background:white}button:disabled{opacity:.42}aside{text-align:center;font-size:19px}
    output{display:block;font-size:26px;margin:15px}
    </style><button id=prev>上一页</button><figure><img id=left><img id=right></figure>
    <aside><button id=next>下一页</button><output></output></aside><script>
    const pages=""" + json.dumps(pages) + """;
    let i=0;
    function show(){
      const n=i?Math.min(i+2,pages.length):1;
      left.src=pages[i];right.hidden=n===i+1;if(!right.hidden)right.src=pages[i+1];
      document.querySelector('output').textContent=(n===i+1? n : (i+1)+' – '+n)+' / '+pages.length;
      prev.disabled=i===0;next.disabled=n===pages.length;
    }
    prev.onclick=()=>{i=Math.max(0,i-2);show()};
    next.onclick=()=>{i+=i?2:1;show()};show();
    </script></html>"""
    (docx.parent / "book.html").write_text(html, encoding="utf-8")
    return texts


class Recorder:
    def __init__(self, page, folder, trial_office):
        self.page, self.folder, self.trial_office = page, folder, trial_office
        self.cuts, self.cues = [], []
        self.info = dict(scenes=self.cues, removed=self.cuts, request=REQUEST,
                         converter="LibreOffice (trial)" if trial_office else "Word COM")
        self.origin = time.monotonic()

    def now(self):
        return round(time.monotonic() - self.origin, 3)

    def save(self):
        (self.folder / "timeline.json").write_text(json.dumps(self.info, ensure_ascii=False, indent=2), encoding="utf-8")

    def cue(self, key, **values):
        chapter, _, caption = STORY[key]
        caption = caption.format(**values)
        self.page.evaluate("""([chapter,text])=>{
          document.querySelector('#chapter').textContent=chapter;
          document.querySelector('#caption').textContent=text;
        }""", [chapter, caption])
        self.cues.append(dict(id=key, at=self.now(), caption=caption))
        print(f"{self.now():7.1f}s  {key}  {caption}", flush=True)
        self.save()

    def hold(self, seconds=None):
        if seconds is None:
            seconds = STORY[self.cues[-1]["id"]][1]
        self.page.wait_for_timeout(seconds * 1000)
        check(not self.page.evaluate("window.privateContent"), "页面检测到可能的敏感内容，停止输出")

    @contextmanager
    def shorten(self, name, head=2.5, tail=1):
        start = self.now()
        yield
        end = self.now()
        if end - start > head + tail + 1:
            self.cuts.append(dict(reason=name, start=start + head, end=end - tail))

    def start(self):
        p = self.page
        # The reserved path is only for the two local HTML cards and their rendered images.
        # All application traffic goes to the real server.
        def serve(route):
            name = route.request.url.split("/")[-1]
            if not re.fullmatch(r"metrics\.html|book\.html|page-\d+\.jpg|stage\.html", name):
                return route.abort()
            route.fulfill(path=self.folder / name)
        p.route(BASE + "/__recording__/**", serve)
        (self.folder / "stage.html").write_text(STAGE, encoding="utf-8")
        (self.folder / "metrics.html").write_text(metrics_html(), encoding="utf-8")
        p.goto(BASE + "/__recording__/stage.html")
        p.evaluate("""() => {
          const app=document.querySelector('#app');
          app.addEventListener('load',()=>{
            const doc=app.contentDocument;
            const guard=()=>{
              const text=doc.body?.innerText||'';
              if(/(?:[a-z]:[\\\\/]users|file:\\/|\\/Users\\/|\\/home\\/|(?:key|token|secret)\\s*[=:]\\s*\\S+|\\b[a-z0-9_-]{30,}\\b|[\\w.+-]+@[\\w.-]+\\.\\w+|\\b1[3-9]\\d{9}\\b)/i.test(text)) {
                app.style.visibility='hidden';window.privateContent=true;
              }
            };
            guard();new MutationObserver(guard).observe(doc,{subtree:true,characterData:true,childList:true});
          });
          app.src='/';
        }""")
        self.app = p.frame(name="app")
        self.app.locator("#need").wait_for(timeout=45_000)
        self.app.evaluate("document.fonts.ready")
        self.hold(1)
        self.cue("home")
        self.hold()

    def generate(self):
        a, p = self.app, self.page
        self.cue("type")
        field = a.locator("#need")
        field.fill("")
        for i in range(0, len(REQUEST), 2):
            p.keyboard.insert_text(REQUEST[i:i+2])
            p.wait_for_timeout(95)
        check(field.input_value() == REQUEST, "输入框内容不一致")
        self.hold(1)
        self.cue("budget")
        self.hold()
        self.cue("generate")
        t = self.now()
        a.locator("form:visible button[type=submit]").click()
        a.locator(".progress, .workbench, .message").first.wait_for(timeout=30_000)
        result = a.locator(".workbench, .message, .progress h1:text('这次没有排成')").first
        try:
            result.wait_for(timeout=11_000)
        except PlaywrightTimeout:
            # The estimate is a reference. The actual duration is logged and used for the cut.
            self.cue("waiting")
            result.wait_for(timeout=300_000)
        end = self.now()
        check(a.locator(".workbench").count(), "生成未成功，无法录制后续流程")
        self.info.update(generation_seconds=round(end-t, 2), trip=a.url.split("/trip/")[-1])
        if end-t > 18:
            self.cuts.append(dict(reason="generation", start=t+14, end=end-3))
        if self.cues[-1]["id"] == "waiting" and not 44.5 <= end-t <= 55.5:
            # Render a correction with the same real DOM bar when cache/network latency
            # differs materially from the storyboard estimate. Never relabel a short run as cut.
            label = f"真实生成中（约 {round(end-t)} 秒" + ("，已剪辑）" if end-t > 18 else "）")
            self.cues[-1]["caption"] = label
            self.info["correct_bar"] = [self.cues[-1]["at"], end]
            p.locator("#caption").evaluate("(el,s)=>el.textContent=s", label)
            p.locator("header").screenshot(path=self.folder / "generation.png")
        self.cue("route")
        a.locator(".map .pin.is-active").first.wait_for(timeout=35_000)
        self.hold()
        number, name = choose_visit(a)
        verify_pin(a, number, name)
        self.cue("select", place=name)
        self.hold()
        self.cue("detail")
        a.locator(".detail").evaluate("el=>el.scrollTo({top:el.scrollHeight,behavior:'smooth'})")
        self.hold()
        a.locator(".detail").evaluate("el=>el.scrollTo({top:0,behavior:'smooth'})")
        self.hold(1)
        self.cue("guide")
        button(a, "去看拍照姿势").click()
        with self.shorten("等待拍照建议"):
            a.locator(".guide .poses li").first.wait_for(timeout=160_000)
        self.hold()
        self.cue("pose")
        a.locator(".guide .poses").evaluate("el=>el.scrollIntoView({block:'center',behavior:'smooth'})")
        self.hold()
        a.locator(".guide").get_by_text("关闭", exact=True).click()

    def show_card(self, name):
        p = self.page
        frame = p.frame(name="card")
        frame.goto(BASE + "/__recording__/" + name + ".html")
        p.evaluate("""()=>{document.getElementById('app').hidden=true;
          document.getElementById('card').hidden=false}""")
        return frame

    def return_to_app(self):
        self.page.evaluate("""()=>{document.getElementById('app').hidden=false;
          document.getElementById('card').hidden=true}""")

    def inspect(self):
        a = self.app
        a.locator(".metrics button.status").click()
        a.locator(".drawer[open] .checks li").first.wait_for()
        self.cue("check")
        self.hold()
        proof = a.locator(".drawer .proof summary")
        if proof.count():
            proof.click()
            a.locator(".drawer .proof").evaluate("el=>el.scrollIntoView({block:'start',behavior:'smooth'})")
            self.cue("proof")
            self.hold()
        button(a, "关闭").click()
        with self.shorten("等待两套方案"):
            link(a, "对比").click()
            a.locator(".compare-col .facts").nth(1).wait_for(timeout=180_000)
        self.cue("compare")
        self.hold()
        self.cue("sequence")
        a.evaluate("scrollTo({top:document.body.scrollHeight,behavior:'smooth'})")
        self.hold()
        self.show_card("metrics")
        self.cue("experiment")
        self.hold()
        self.return_to_app()
        link(a, "返回工作台").click()
        a.locator(".timeline .node").first.wait_for()
        self.cue("before")
        self.hold()
        before = timeline(a)
        self.cue("delay")
        with self.shorten("等待重规划", 3):
            replan(a, LATE)
        after = timeline(a)
        check(after and before != after, "晚出发未改变时间轴，停止录制")
        self.info["timeline"] = {"before": before, "after": after}
        self.cue("after")
        self.hold()

    def book(self):
        a = self.app
        self.cue("export")
        self.hold(1)
        with self.shorten("下载与本地 PDF 转换", 3, .4):
            path = self.folder / "manual.docx"
            self.info["download"] = download_word(a, path)
            pages = make_book(path, self.trial_office)
            self.info["pages"] = len(pages)
        view = self.show_card("book")
        for index, key in enumerate(["cover", "overview", "bookday", "bookmore"]):
            if index:
                if view.locator("#next").is_disabled():
                    break
                view.locator("#next").click()
            view.wait_for_function("Array.from(document.images).every(i=>i.hidden||(i.complete&&i.naturalWidth))")
            self.cue(key)
            self.hold()
        self.return_to_app()

    def mobile(self):
        a = self.app
        link(a, "进入出行模式").click()
        a.locator(".go-card").wait_for()
        self.page.locator("main").evaluate("e=>e.classList.add('phone')")
        check(a.evaluate("[innerWidth,innerHeight]") == [430, 932], "手机视口不符")
        self.cue("mobile")
        self.hold()
        self.info["mobile"] = []
        def act(key, label):
            if not button(a, label).is_enabled():
                return
            def show():
                self.cue("card")
                self.hold()
                self.cue("done")
            if key != "done":
                self.cue(key)
            start = self.now()
            data, event = replan(a, label, show)
            end = self.now()
            if key == "done":
                start = max(start, self.cues[-1]["at"])
            if end - start > 5:
                self.cuts.append(dict(reason=label, start=start+2.5, end=end-1))
            self.info["mobile"].append({"event": event["type"], "feasible": data.get("feasible"),
                                        "visible": a.locator(".go-card h1").inner_text()})
            self.hold(STORY[key][1])
        if button(a, "出发").count():
            act("start", "出发")
        # Operate on a visit when possible. Meals may have fixed time windows.
        if "游览" in a.locator(".go-card .eyebrow").inner_text():
            act("extra", "多玩 15 分钟")
        act("done", "完成打卡")
        if "用餐" in a.locator(".go-card .eyebrow").inner_text():
            act("done", "完成打卡")
        act("skip", "跳过")
        self.cue("end")
        self.hold()
        self.info["end"] = self.now()
        self.save()


def metadata(path):
    reader = media.read_frames(str(path))
    try:
        return next(reader)
    finally:
        reader.close()


def encode(folder, target):
    info = json.loads((folder / "timeline.json").read_text(encoding="utf-8"))
    source = folder / "recording.webm"
    raw = metadata(source)
    check(raw["size"] == (1920, 1080), "原始录制分辨率不符")
    # WebM starts before the first cue. The last held frame is flushed on context close.
    offset = raw["duration"] - info["end"]
    first = info["scenes"][0]["at"] + .25
    cuts = sorted(info["removed"], key=lambda cut: cut["start"])
    spans = []
    cursor = first
    for cut in cuts:
        check(cut["start"] >= cursor, "剪辑区间重叠")
        spans.append((cursor, cut["start"]))
        cursor = cut["end"]
    spans.append((cursor, info["end"] - .25))
    length = sum(b-a for a, b in spans)
    # Preserve natural speed, only normalizing exceptionally fast/slow runs.
    rate = length / max(214, min(264, length))
    argv = [media.get_ffmpeg_exe(), "-loglevel", "error", "-y", "-i", str(source)]
    filters = []
    if "correct_bar" in info:
        argv += ["-i", str(folder / "generation.png")]
        a, b = info["correct_bar"]
        filters.append(f"[0:v][1:v]overlay=0:0:enable='between(t,{offset+a-.08:.3f},{offset+b+.12:.3f})'[edited]")
    stream = "[edited]" if filters else "[0:v]"
    # Decode the source once and drop only explicitly logged intervals.
    keep = "+".join(f"between(t,{max(0,a+offset):.3f},{b+offset:.3f})" for a, b in spans)
    filters.append(f"{stream}fps=25,select='{keep}',setpts=N/({25*rate:.6f}*TB),fps=25,format=yuv420p[out]")
    temp = folder / "encoded.mp4"
    subprocess.run(argv + ["-filter_complex", ";".join(filters), "-map", "[out]", "-an",
                           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "23",
                           "-preset", "veryfast", "-movflags", "+faststart", str(temp)], check=True)
    result = metadata(temp)
    check(210 <= result["duration"] <= 270 and result["size"] == (1920, 1080)
          and result["codec"].startswith("h264") and result["pix_fmt"].startswith("yuv420p"),
          f"成片检查失败 {result}")
    frames = OUT / ("frames" if target.stem == "demo_trial" else "frames_formal")
    frames.mkdir(exist_ok=True)
    samples = []
    for i, key in enumerate(("budget", "select", "pose", "experiment", "overview", "mobile"), 1):
        cue = next(scene for scene in info["scenes"] if scene["id"] == key)
        at = cue["at"] + 3
        when = sum(max(0, min(at, b)-a) for a, b in spans) / rate
        samples.append(round(when, 2))
        subprocess.run([media.get_ffmpeg_exe(), "-loglevel", "error", "-y", "-ss", str(when),
                        "-i", str(temp), "-frames:v", "1", str(frames / f"{i:02}.png")], check=True)
    info.update(raw_duration=raw["duration"], offset=offset, speed=rate, output=result, frame_times=samples)
    (folder / "timeline.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(target)
    print(target.name, result["duration"], result["size"], result["codec"], result["pix_fmt"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--formal", action="store_true", help="只在收到正式录制通知后使用")
    parser.add_argument("--trial-office", type=Path, help="仅试录可显式指定本地 LibreOffice，默认使用 Word COM")
    parser.add_argument("--finish", type=Path, help="从已有试录目录重新编码，不再操作应用")
    args = parser.parse_args()
    if args.formal and (args.trial_office or args.finish):
        parser.error("正式录制必须新建真实行程并使用 Word COM")
    target = OUT / ("demo_final.mp4" if args.formal else "demo_trial.mp4")
    if args.finish:
        encode(args.finish.resolve(), target)
        return
    folder = OUT / datetime.now().strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True)
    for key in ("TEMP", "TMP", "TMPDIR"):
        os.environ[key] = str(folder)
    with session(folder, SIZE, video=True) as page:
        rec = Recorder(page, folder, args.trial_office)
        rec.start()
        rec.generate()
        rec.inspect()
        rec.book()
        rec.mobile()
    # This isolated context has exactly one page. The encoder has flushed by now,
    # and no Playwright object can be called after its event loop is closed.
    raw, = folder.glob("*.webm")
    raw.replace(folder / "recording.webm")
    encode(folder, target)


if __name__ == "__main__":
    main()
