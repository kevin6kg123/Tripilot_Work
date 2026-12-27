"""Record a V3 walkthrough on the existing server. Run with Python 3.11 and Playwright.

Examples: py -3.11 tests/record_demo_v3.py capture <folder> trip
          py -3.11 tests/record_demo_v3.py capture <folder> cases
          py -3.11 tests/record_demo_v3.py capture <folder> book
          py -3.11 tests/record_demo_v3.py capture <folder> phone
          py -3.11 tests/record_demo_v3.py render <folder>
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import bisect
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
from contextlib import contextmanager
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, Error
from websockets import connect
from record_demo import (
    OUT, ROOT, BASE, SIZE, REQUEST, PRIVATE, Recorder, check, button, link, timeline,
    verify_pin, download_word, make_book, metrics_html, metadata, media,
)

os.environ["PLAYWRIGHT_BROWSERS_PATH"] = r"D:\ms-playwright"
FPS = 25
HEIGHT = 80
CHAPTERS = ["一天的运行图", "生成行程", "行程工作台", "拖动试算", "一日走车", "拍照指南",
            "行程体检", "两线同跑", "攻略体检", "跨城列车", "旅行手册", "手机出行", "回到琶洲"]
OFFICE = Path(os.getenv("TRIPILOT_OFFICE", r"D:\Tripilot_Work\tmp\tripilot-v-office\lo\LibreOffice\program\soffice.com"))
STAGE = r"""<!doctype html><html lang=zh-CN><meta charset=utf-8>
<style>
*{box-sizing:border-box}body{margin:0;background:#edf5ee;overflow:hidden}
main{position:absolute;inset:80px 0 0;display:grid;place-items:center}
iframe{width:100%;height:100%;border:0;background:#edf5ee;display:block}
main.phone{background-color:#deeee4;background-image:linear-gradient(#9ccbae47 1px,transparent 1px),
linear-gradient(90deg,#9ccbae47 1px,transparent 1px);background-size:40px 40px}
.phone #app{width:430px;height:932px;box-shadow:0 0 0 6px #13211b,0 18px 50px #13211b24;border-radius:19px}
[hidden]{display:none!important}
#cursor{position:absolute;z-index:8;top:0;left:0;pointer-events:none;opacity:0;transition:opacity .14s}
#cursor i{position:absolute;width:46px;height:46px;left:-23px;top:-23px;border-radius:50%;background:#ffd21f77;border:2px solid #1f3fa8;opacity:0}
#cursor.down i{opacity:1}
</style><main><iframe name=app id=app></iframe><iframe hidden name=card id=card></iframe></main>
<div id=cursor><i></i><svg width="24" height="32" viewBox="0 0 24 32">
<path d="M2 2L2 26L8 20L13 30L18 28L13 18L22 18Z" fill="#13211b" stroke="white" stroke-width="2" stroke-linejoin="round"/>
</svg></div><script>
const cursor=document.getElementById('cursor');
let timer=0;
for(const fr of document.querySelectorAll('iframe')){
  fr.addEventListener('load',()=>{
    const doc=fr.contentDocument;
    const guard=()=>{
      const s=doc.body?.innerText||'';
      if(/(?:[a-z]:[\\/]users|file:\/|\/Users\/|\/home\/|(?:key|token|secret|securityJsCode)\s*[=:]\s*\S+|\b[a-z0-9_-]{30,}\b|[\w.+-]+@[\w.-]+\.\w+|\b1[3-9]\d{9}\b)/i.test(s))window.privateContent=true;
    };
    guard();new MutationObserver(guard).observe(doc,{subtree:true,characterData:true,childList:true});
    for(const k of ['pointerdown','pointermove','pointerup'])doc.addEventListener(k,e=>{
      const b=fr.getBoundingClientRect();
      cursor.style.transform='translate('+(b.left+e.clientX-2)+'px,'+(b.top+e.clientY-2)+'px)';
      cursor.style.opacity=1;clearTimeout(timer);
      if(k==='pointerdown')cursor.classList.add('down');
      if(k==='pointerup')setTimeout(()=>cursor.classList.remove('down'),220);
      if(!e.buttons)timer=setTimeout(()=>cursor.style.opacity=0,1100);
    },true);
  });
}
</script></html>"""


def get_json(path):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=20).read())


def write_json(file, data):
    file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


@contextmanager
def browser(folder):
    with sync_playwright() as pw, tempfile.TemporaryDirectory(dir=folder, ignore_cleanup_errors=True) as directory:
        opts = dict(viewport=SIZE, locale="zh-CN", timezone_id="Asia/Shanghai",
                    accept_downloads=True, downloads_path=folder / "downloads",
                    args=["--remote-debugging-port=0"], headless=True)
        if exe := os.getenv("TRIPILOT_TEST_CHROME"):
            opts["executable_path"] = exe
            opts["args"] = ["--single-process", "--in-process-gpu", "--use-angle=swiftshader", "--disable-features=MojoIpcz"]
        try:
            ctx = pw.chromium.launch_persistent_context(directory, **opts)
        except Error:
            opts.pop("executable_path", None)
            ctx = pw.chromium.launch_persistent_context(directory, channel="msedge", **opts)
        try:
            page = ctx.pages[0]
            page.set_default_timeout(20_000)
            yield page, Path(directory)
        finally:
            ctx.close()


class Capture:
    """High-quality live CDP frames. Timestamps come from the compositor, including idle periods."""
    def __init__(self, profile, folder):
        self.folder = folder / "raw"
        self.folder.mkdir()
        self.frames, self.errors = [], []
        self.stop = threading.Event()
        port = (profile / "DevToolsActivePort").read_text().splitlines()[0]
        targets = json.load(urllib.request.urlopen("http://127.0.0.1:" + port + "/json/list"))
        self.url = next(t["webSocketDebuggerUrl"] for t in targets if t["type"] == "page")
        self.thread = threading.Thread(target=self.worker, daemon=True)

    def worker(self):
        try:
            asyncio.run(self.run())
        except Exception as e:
            self.errors.append(str(e))

    async def run(self):
        async with connect(self.url, max_size=None, compression=None) as ws:
            await ws.send(json.dumps(dict(id=1, method="Page.startScreencast",
                params=dict(format="jpeg", quality=94, maxWidth=1920, maxHeight=1080, everyNthFrame=1))))
            while not self.stop.is_set():
                try:
                    msg = json.loads(await asyncio.wait_for(ws.recv(), .35))
                except asyncio.TimeoutError:
                    continue
                if msg.get("method") != "Page.screencastFrame":
                    continue
                e, i = msg["params"], len(self.frames)
                await ws.send(json.dumps(dict(id=i+2, method="Page.screencastFrameAck", params=dict(sessionId=e["sessionId"]))))
                (self.folder / f"{i:06}.jpg").write_bytes(base64.b64decode(e["data"]))
                self.frames.append((e["metadata"]["timestamp"], i))
            await ws.send(json.dumps(dict(id=len(self.frames)+3, method="Page.stopScreencast")))


class V3(Recorder):
    def __init__(self, page, profile, folder):
        super().__init__(page, folder, OFFICE)
        self.info = dict(shots=[], browser=page.context.browser.version)
        self.pending = None
        self.errors = []
        page.on("pageerror", lambda e: self.errors.append(str(e).splitlines()[0][:100]))
        def serve(route):
            name = route.request.url.split("/")[-1]
            if not re.fullmatch(r"stage\.html|metrics\.html|book\.html|page-\d+\.jpg", name):
                return route.abort()
            route.fulfill(path=folder/name)
        (folder/"stage.html").write_text(STAGE, encoding="utf-8")
        (folder/"metrics.html").write_text(metrics_html().replace("experiments/metrics.csv", "广州实验统计表"), encoding="utf-8")
        page.route(BASE + "/__recording__/**", serve)
        page.goto(BASE + "/__recording__/stage.html")
        page.evaluate("document.getElementById('app').src='/'")
        self.app = page.frame(name="app")
        self.app.locator("#need").wait_for()
        self.app.locator(".home-diagram svg").wait_for()
        self.app.evaluate("document.fonts.ready")
        self.cap = Capture(profile, folder)
        self.cap.thread.start()
        self.pause(.9)
        for _ in range(60):
            if self.cap.frames:
                break
            self.pause(.2)
        check(self.cap.frames, f"未收到录屏帧 {self.cap.errors}")

    def pause(self, t):
        self.page.wait_for_timeout(t*1000)
        check(not self.page.evaluate("!!window.privateContent"), "录屏发现可能的私人信息")
        check(not self.cap.errors, str(self.cap.errors))

    def mark(self, key, ch, text, seconds=0, start=None):
        self.cut(start)
        self.pending = dict(id=key, chapter=ch, caption=text, start=start or time.time(), hold=seconds)
        print(key, text, flush=True)

    def cut(self, end=None):
        if self.pending:
            self.pending["end"] = end or time.time()
            self.info["shots"].append(self.pending)
            self.pending = None
            self.save()

    def close_capture(self):
        self.cut()
        self.cap.stop.set()
        self.cap.thread.join(10)
        self.info["errors"] = self.errors
        write_json(self.folder/"frames.json", sorted(self.cap.frames))
        self.save()
        check(not self.cap.errors and not self.errors, str(self.cap.errors + self.errors))
        print(len(self.cap.frames), "frames", flush=True)

    def move(self, loc, steps=14):
        loc.scroll_into_view_if_needed()
        b = loc.bounding_box()
        x, y = b["x"]+b["width"]/2, b["y"]+b["height"]/2
        self.page.mouse.move(x,y,steps=steps)
        self.pause(.25)
        return x,y

    def click(self, loc):
        self.move(loc)
        loc.click()

    def goto(self, route, selector):
        self.app.evaluate("s=>location.hash=s", "#/" + route)
        self.app.locator(selector).first.wait_for(timeout=180_000)

    def ready_map(self):
        a = self.app
        a.locator(".map .pin, .map-error").first.wait_for(timeout=40_000)
        check(not a.locator(".map-error").count(), "地图加载失败")
        self.pause(1.85)

    def ticket(self):
        txt = self.app.locator(".return-ticket span").inner_text()
        m = re.search(r"预计 (\d\d:\d\d) · 余 (-?\d+) 分",txt)
        check(m, "票根格式变化")
        return m[1],int(m[2])

    def drag(self, item, minutes):
        loc = self.app.locator(f'.diagram-handle[data-item="{item}"]')
        dx = loc.evaluate("""(el,n)=>{
          const svg=el.ownerSVGElement,d=svg.dataset;
          return n*(d.x1-d.x0)*svg.getScreenCTM().a/((Date.parse(d.t1)-Date.parse(d.t0))/60000)
        }""", minutes)
        x,y = self.move(loc,22)
        self.page.mouse.down()
        self.pause(.32)
        for i in range(1,23):
            self.page.mouse.move(x+dx*i/22,y)
            self.page.wait_for_timeout(42)
        self.page.mouse.up()
        self.pause(.5)
        check(self.app.locator(".return-ticket small").inner_text()=="试算，未核验", "缺少试算提示")
        check(self.app.locator(".diagram-route.is-preview").count()>0, "后续线段没有虚线")

    def trip(self):
        a,p = self.app,self.page
        self.mark("home",1,"左边写旅行需求，右边是一份广州一日游样例",7)
        self.pause(2)
        self.mark("deadline",1,"蓝线要在红线前回到琶洲。样例预计 20:00 到家，余 60 分钟",8)
        check("20:00" in a.locator(".showcase").inner_text() and "60 分钟" in a.locator(".showcase").inner_text(),"样例变化")
        self.move(a.locator(".home-diagram .diagram-point").last,18)
        self.pause(1.8)
        self.mark("type",2,"两人从琶洲出发，必去沙面，预算 600 元，晚上九点前回来",8.5)
        field = a.locator("#need")
        self.click(field)
        field.fill("")
        for i in range(0,len(REQUEST),2):
            p.keyboard.insert_text(REQUEST[i:i+2])
            p.wait_for_timeout(105)
        check(field.input_value()==REQUEST,"输入不一致")
        self.pause(1.6)
        submit = a.locator("form:visible button[type=submit]")
        self.move(submit)
        self.cut()
        t = time.time()
        submit.click()
        a.locator(".step").first.wait_for(timeout=45_000)
        a.evaluate("""()=>{window.changes=[];let last='';
          function record(){const txt=[...document.querySelectorAll('.step')].map(el=>el.className).join(',');
            if(txt && txt!==last){window.changes.push([Date.now()/1000,txt]);last=txt}}
          record();new MutationObserver(record).observe(document.body,{subtree:true,childList:true})}""")
        a.locator(".workbench,.message,.progress h1:text('这次没有排成')").first.wait_for(timeout=360_000)
        end = time.time()
        check(a.locator(".workbench").count(), "真实生成没有成功")
        trip_id=a.url.split("/trip/")[-1]
        self.info.update(request=REQUEST,trip=trip_id,generation_seconds=round(end-t,3),changes=a.evaluate("window.changes"))
        print(trip_id,"generation",end-t,flush=True)
        self.mark("generation",2,"提交需求，查看行程生成的每一步",start=t)
        self.cut(end-.18)
        self.ready_map()
        self.pause(.8)
        self.info["before"]=timeline(a)
        orig,slack = self.ticket()
        self.mark("route",3,f"横线表示停留，斜线表示赶路。票根上预计 {orig} 到家",7.5)
        self.pause(2)
        choices=a.locator(".node:not(.is-active)").filter(has_text="游览")
        preferred=choices.filter(has_text="沙面")
        node=(preferred if preferred.count() else choices).first
        name=node.locator("strong").inner_text()
        number=node.locator(".dot").inner_text()
        item=node.get_attribute("data-id")
        self.mark("select",3,f"点第 {number} 站「{name}」，地图和右侧详情一起切换",7.5)
        self.click(node)
        verify_pin(a,number,name)
        self.pause(2.3)
        self.mark("details",3,"向下翻看这一站的介绍和下一站的交通信息",5.5)
        detail=a.locator(".detail")
        detail.evaluate("e=>e.scrollTo({top:e.scrollHeight,behavior:'smooth'})")
        self.pause(2.6)
        detail.evaluate("e=>e.scrollTo({top:0,behavior:'smooth'})")
        self.pause(1.15)
        first=45 if slack>=45 else 30 if slack>=30 else 15
        self.mark("drag",4,f"向右拖动「{name}」的黄色端点，把停留时间延长 {first} 分钟",4)
        self.drag(item,first)
        _,new=self.ticket()
        check(new==slack-first,"试算余量不符")
        self.mark("preview",4,f"试算，未核验。后续行程变为虚线，余量从 {slack} 分钟变成 {new} 分钟",6)
        self.pause(2.3)
        self.mark("undo",4,f"点「撤回」，票根恢复到预计 {orig} 到家",4.5)
        self.click(button(a,"撤回"))
        self.pause(1.4)
        check(self.ticket()==(orig,slack) and not a.locator(".diagram-stop.is-preview").count(),"撤回失败")
        self.mark("again",4,"这次只多留 15 分钟，再点「确认重排」",5)
        self.drag(item,15)
        check(self.ticket()[1]==slack-15,"第二次试算不符")
        self.pause(.7)
        self.move(button(a,"确认重排"))
        t=time.time()
        with p.expect_response(lambda r:urlsplit(r.url).path=="/api/replan", timeout=180_000) as req:
            button(a,"确认重排").click()
        response=req.value
        check(response.ok,"未能重排")
        data=response.json()
        event=response.request.post_data_json["event"]
        check(event["item_id"]==item and event["minutes"]==15 and event["type"]=="extend","重排请求不符")
        a.locator(".return-ticket small").wait_for(state="hidden")
        self.cut(min(time.time(), t+.65))
        self.ready_map()
        now,remain=self.ticket()
        after=timeline(a)
        self.info.update(after=after,trip=data["trip_id"],replan=dict(event=event,feasible=data.get("feasible"),
                         log=data["replan_log"][-1],before=slack,preview=new,after=remain,elapsed=round(time.time()-t,2)))
        print("replan",self.info["replan"],flush=True)
        label = "重排后" if after!=self.info["before"] else "这次未能重排，保留原行程"
        self.mark("replanned",4,f"{label}，预计 {now} 到家，余 {remain} 分钟",7)
        self.pause(2.2)
        self.mark("play",5,"点「一日走车」，黄色时刻线和地图圆点按计划一起前进")
        self.click(button(a,"▶ 一日走车"))
        started=time.time()
        a.locator(".playback-dot").first.wait_for()
        positions=[]
        for sec in (1,2,4,6,9,11,13):
            self.pause(max(.01,started+sec-time.time()))
            positions.append([a.locator(".playback span").inner_text(),a.locator(".playback-dot").first.bounding_box()])
        check(len({round(x["x"]) for _,x in positions})>1,"走车圆点没有移动")
        self.info["playback"]=positions
        self.cut()
        button(a,"收起").click()
        self.guide()

    def guide(self):
        a=self.app
        name=a.locator(".detail h2").inner_text()
        self.pause(.6)
        self.mark("guide",6,f"打开「{name}」的拍照指南",2.5)
        self.move(button(a,"去看拍照姿势"))
        t=time.time()
        button(a,"去看拍照姿势").click()
        a.locator(".guide .poses li").first.wait_for(timeout=180_000)
        self.cut(min(time.time(),t+.36))
        self.pause(1.9)
        if not a.locator(".guide .img-fail").count() and a.locator(".guide .slide img").count():
            self.mark("photos",6,"先看地点实景图，图片下方标出了来源",5.5)
            self.pause(1.6)
        a.locator(".guide .poses").evaluate("el=>el.scrollIntoView({block:'center',behavior:'smooth'})")
        self.pause(1.1)
        self.mark("poses",6,"示意图标出动作和视线，拍摄建议注明了「AI 推测，未经实地核验」",8)
        self.pause(2)
        self.click(button(a,"关闭"))
        self.pause(.6)
        self.mark("check",7,"打开行程体检，逐项查看路线、营业时间和按时返程的核验结果",7.5)
        self.click(a.locator(".metrics button.status"))
        a.locator(".drawer[open] .checks li").first.wait_for()
        self.pause(2.1)
        if a.locator(".drawer .proof summary").count():
            self.mark("proof",7,"展开首次生成的运行记录，查看各步骤的实际用时",6.5)
            self.click(a.locator(".drawer .proof summary"))
            a.locator(".drawer").evaluate("e=>e.scrollTo({top:e.scrollHeight,behavior:'smooth'})")
            self.pause(2)
        self.cut()
        self.show_card("metrics")
        self.pause(.6)
        self.mark("experiment",7,"广州离线实验中，10 份初检未通过的攻略有 8 份修复后没有 FAIL",11)
        self.pause(2)
        self.cut()


    def cases(self):
        a,p = self.app,self.page
        self.goto("compare/demo-audit",".duel-chart svg")
        self.pause(4.5)
        board=a.locator(".duel-board").inner_text()
        self.info["comparison"]=board
        check(all(s in board for s in ("21:57","晚到 57 分钟","20:29","余 31 分钟")),board)
        self.mark("duel",8,"广州攻略案例中，灰线是普通排法，蓝线是 Tripilot")
        self.click(button(a,"再跑一次"))
        self.pause(4.7)
        self.mark("deadline_duel",8,"普通排法越过 21:00 红线，21:57 到家，晚了 57 分钟",6.5)
        self.move(a.locator(".duel-board strong").first,19)
        self.pause(1.65)
        self.mark("winning",8,"Tripilot 在 20:29 回到琶洲，离最晚到家时间还有 31 分钟",6.5)
        self.move(a.locator(".duel-board strong").last,13)
        self.pause(1.9)
        self.cut()
        self.goto("","#need")
        self.pause(.7)
        self.mark("paste",9,"切到「我已经有攻略」，粘贴一份写好时间的广州一日游攻略",7)
        self.click(button(a,"我已经有攻略"))
        field=a.locator("#guide-text")
        self.click(field)
        field.fill((ROOT/"examples/audit_sample.txt").read_text(encoding="utf-8-sig"))
        field.evaluate("el=>el.scrollTop=0")
        self.pause(1.95)
        field.evaluate("el=>el.scrollTo({top:el.scrollHeight,behavior:'smooth'})")
        self.pause(1.5)
        self.mark("audit_submit",9,"点「体检并修复」，核对这份攻略的时间安排",2.6)
        self.move(button(a,"体检并修复"))
        t=time.time()
        with p.expect_response(lambda r:urlsplit(r.url).path=="/api/audit",timeout=240_000) as resp:
            button(a,"体检并修复").click()
        check(resp.value.ok,"攻略体检未完成")
        data=resp.value.json()
        elapsed=time.time()-t
        self.cut(min(time.time(),t+1.3))
        a.locator(".workbench").wait_for(timeout=180_000)
        self.ready_map()
        if "harness" not in data:
            data=get_json("/api/trips/"+a.url.split("/trip/")[-1])
        counts=[sum(c["status"]=="FAIL" for c in r["checks"]) for r in data["harness"]["rounds"]]
        self.info["audit"]=dict(trip=data["trip_id"],elapsed=elapsed,failures=counts,status=data["harness"]["final_status"])
        print("Audit",self.info["audit"],flush=True)
        if (counts[0],counts[-1])!=(9,0):
            self.goto("trip/demo-audit",".workbench")
            a.wait_for_function("!!document.querySelector('.topbar .demo')")
            self.ready_map()
            self.info["audit"]["example"]="demo-audit"
        self.mark("fail",9,"打开自动修复过程，初检有 9 条不通过，复检降到 0 条",8.5)
        self.click(a.locator(".metrics button.status"))
        summary=a.locator(".repair .hint").first.inner_text()
        check("最初 9 条不通过" in summary and "还有 0 条" in summary,summary)
        self.pause(2.3)
        self.mark("repairs",9,"展开修复动作和复检结果，核对仍需留意的项目",6.5)
        a.locator(".drawer").evaluate("e=>e.scrollTo({top:Math.min(540,e.scrollHeight-e.clientHeight),behavior:'smooth'})")
        self.pause(2.3)
        self.cut()

    def rail(self):
        a,p=self.app,self.page
        self.goto("trip/demo-gz-sz-2day",".train")
        self.ready_map()
        train=a.locator(".train").first
        train.evaluate("el=>el.scrollIntoView({block:'center'})")
        self.pause(.9)
        before=train.locator(":scope > .train-time i").inner_text()
        self.mark("train",10,f"打开广州到深圳的两日行程，去程车次是 {before}",6.5)
        self.move(train.locator(".train-foot button"))
        self.pause(1.7)
        self.cut()
        # The current ticket endpoint saves to the supplied ID. Fork the saved example
        # before clicking so neither the server cache nor the demo file is overwritten.
        original=get_json("/api/trips/demo-gz-sz-2day")
        copy_id="rail-"+uuid.uuid4().hex[:8]
        write_json(ROOT/"runs/trips"/(copy_id+".json"),dict(original,trip_id=copy_id))
        self.goto("trip/"+copy_id,".train")
        a.wait_for_function("s=>document.querySelector('.actions a')?.href.includes(s)",arg=copy_id)
        self.ready_map()
        train.evaluate("el=>el.scrollIntoView({block:'center'})")
        self.pause(.75)
        self.mark("options",10,"点「换一班」查看其他车次，余票以 12306 官方为准",6.3)
        self.click(button(a,"换一班"))
        train.evaluate("el=>el.scrollIntoView({block:'center',behavior:'smooth'})")
        self.pause(1.4)
        option=a.locator(".train-options button:enabled").filter(has_text="G6361").first
        if not option.count():
            option=a.locator(".train-options button:enabled").first
        choice=option.locator("i").inner_text()
        self.move(option)
        self.pause(.7)
        t=time.time()
        with p.expect_response(lambda r:urlsplit(r.url).path=="/api/trips/"+copy_id+"/ticket",timeout=150_000) as resp:
            option.click()
        check(resp.value.ok,"换车接口失败")
        data=resp.value.json()
        self.cut(min(time.time(),t+.9))
        a.locator(".train-options").wait_for(state="hidden")
        self.pause(1.8)
        train.evaluate("el=>el.scrollIntoView({block:'center'})")
        self.pause(.7)
        after=train.locator(":scope > .train-time i").inner_text()
        check(before!=after==choice and get_json("/api/trips/demo-gz-sz-2day")==original,"车次切换或原案例校验失败")
        self.info["rail"]=dict(before=before,after=after,trip=data["trip_id"],http=resp.value.status)
        self.mark("switched",10,f"去程已从 {before} 换成 {after}，时间轴显示换车后的安排",7.5)
        self.pause(2)
        self.cut()

    def load_generated(self):
        data=json.loads((self.folder.parent/"trip/timeline.json").read_text(encoding="utf-8"))
        self.info["trip"]=data["trip"]
        self.goto("trip/"+data["trip"],".workbench")
        self.ready_map()

    def book(self):
        self.load_generated()
        a=self.app
        self.mark("export",11,"回到刚才重排的广州一日游，点「导出 Word」",4.5)
        self.move(link(a,"导出 Word"))
        t=time.time()
        docx=self.folder/"manual.docx"
        self.info["download"]=download_word(a,docx)
        self.cut(min(time.time(),t+1.5))
        pages=make_book(docx,OFFICE)
        self.info.update(converter="LibreOffice",pages=len(pages))
        print("PDF",len(pages),[s[:24] for s in pages],flush=True)
        view=self.show_card("book")
        def wait_page():
            view.wait_for_function("Array.from(document.images).every(i=>i.hidden||(i.complete&&i.naturalWidth))")
            self.pause(.5)
        wait_page()
        self.mark("cover",11,"将下载的 Word 手册转成 PDF，从封面开始翻阅",6)
        self.pause(1.6)
        self.cut()
        for i in range(1,min(8,len(pages)),2):
            self.click(view.locator("#next"))
            wait_page()
            self.mark(f"page{i+1}",11,f"翻到手册第 {i+1} 至 {min(i+2,len(pages))} 页",6.7)
            self.pause(2)
            self.cut()

    def phone(self):
        a,p=self.app,self.page
        p.locator("main").evaluate("e=>e.classList.add('phone')")
        self.load_generated()
        check(a.evaluate("[innerWidth,innerHeight]")==[430,932],"手机尺寸不正确")
        orig,slack=self.ticket()
        self.mark("phone",12,"在手机上打开同一份行程，点「进入出行模式」",5)
        self.pause(1.6)
        self.click(link(a,"进入出行模式"))
        a.locator(".go-card").wait_for()
        self.cut(time.time()-.12)
        self.pause(1)
        self.mark("mobile",12,"上方显示距最晚到家还有多久，底边的票根显示预计到家时间",6.5)
        self.pause(1.8)
        def verify_ticket():
            rect=a.locator(".go-actions .return-ticket").bounding_box()
            check(rect and 0<=rect["x"]<1920 and 980<rect["y"]+rect["height"]<=1080,"票根不在底边")
            check(a.evaluate("document.documentElement.scrollWidth<=innerWidth"),"手机页面横向溢出")
            return self.ticket()
        check(verify_ticket()==(orig,slack),"手机和工作台票根不同")
        if button(a,"出发").count():
            self.mark("depart",12,"点「出发」，切换到下一站",3)
            self.move(button(a,"出发"))
            t=time.time()
            with p.expect_response(lambda r:urlsplit(r.url).path=="/api/replan", timeout=150_000) as resp:
                button(a,"出发").click()
            check(resp.value.ok,"出发未完成")
            self.cut(min(time.time(),t+.7))
            a.locator(".go-head [role=status]").wait_for(state="hidden")
            self.pause(1.6)
        name=a.locator(".go-card h1").inner_text()
        self.mark("current",12,f"当前站是「{name}」，下方可以导航、打卡或调整停留时间",6)
        self.pause(2)
        self.mark("bottom",12,"向下翻看下一站，回家票根仍留在屏幕底边",5)
        a.evaluate("scrollTo({top:document.body.scrollHeight,behavior:'smooth'})")
        self.pause(1.7)
        now,slack=verify_ticket()
        self.info.update(current=name,arrival=now,slack=slack)
        self.cut()
        a.evaluate("scrollTo(0,0)")
        self.pause(.6)
        self.mark("end",13,f"最晚 21:00 回到琶洲。当前预计 {now} 到家，还余 {slack} 分钟",7)
        self.pause(2)
        self.cut()

