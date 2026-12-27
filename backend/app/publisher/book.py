"""Tripilot Travel Book Engine — renders a TripPlan JSON into a magazine-style DOCX travel book.

Single source of truth is the TripPlan (see docs/CONTRACT.md). Layout is template-driven and
deterministic: no free-form model output touches the document structure.
"""
from __future__ import annotations

import hashlib
import io
import os
import tempfile
from datetime import datetime
from pathlib import Path

import httpx
from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor, Emu

try:
    import qrcode
except Exception:  # pragma: no cover
    qrcode = None
try:
    from PIL import Image, ImageOps
except Exception:  # pragma: no cover
    Image = None

# ---------------------------------------------------------------- theme
THEMES = {
    "city": dict(ink="1F2328", muted="6B7075", accent="C8442F", accent2="0F5257", paper="FAF8F4",
                 rule="D9D4CB", band="F1ECE3", head_font="华文中宋", body_font="微软雅黑", latin="Georgia"),
}
T = THEMES["city"]
MODE_CN = {"walking": "步行", "transit": "公交/地铁", "driving": "打车", "railway": "高铁", "ferry": "轮渡"}
KIND_CN = {"visit": "游览", "meal": "用餐", "hotel": "住宿", "transit": "交通", "ticket": "车次",
           "buffer": "缓冲", "home": "家"}
STATUS_CN = {"PASS": "通过", "FAIL": "未通过", "WARNING": "注意", "UNKNOWN": "待确认"}
STATUS_COLOR = {"PASS": "2E7D4F", "FAIL": "B3261E", "WARNING": "B26A00", "UNKNOWN": "6B7075"}
CHECKER_CN = {"poi": "地点真实性", "timeline": "时间连续性", "route": "路线可达性", "transfer": "换乘缓冲",
              "return": "返程时间", "must": "必去覆盖", "budget": "预算", "hours": "营业时间", "data": "数据完整性"}
WEEK = "一二三四五六日"


def rgb(h):
    return RGBColor.from_string(h)


# ---------------------------------------------------------------- low-level helpers
def _set_cell_bg(cell, hex_color):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear"); shd.set(qn("w:color"), "auto"); shd.set(qn("w:fill"), hex_color)
    tcPr.append(shd)


def _cell_margins(cell, top=80, bottom=80, left=120, right=120):
    tcPr = cell._tc.get_or_add_tcPr()
    mar = OxmlElement("w:tcMar")
    for k, v in (("top", top), ("bottom", bottom), ("start", left), ("end", right)):
        e = OxmlElement(f"w:{k}"); e.set(qn("w:w"), str(v)); e.set(qn("w:type"), "dxa"); mar.append(e)
    tcPr.append(mar)


def _table_borders(table, color=None, size=4, inside_h=True, outer=False):
    tbl = table._tbl
    tblPr = tbl.tblPr
    b = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{edge}")
        on = (edge == "insideH" and inside_h) or (outer and edge in ("top", "bottom"))
        if on and color:
            e.set(qn("w:val"), "single"); e.set(qn("w:sz"), str(size)); e.set(qn("w:color"), color)
        else:
            e.set(qn("w:val"), "nil")
        b.append(e)
    tblPr.append(b)


def _no_split(table):
    for row in table.rows:
        trPr = row._tr.get_or_add_trPr()
        e = OxmlElement("w:cantSplit"); e.set(qn("w:val"), "true"); trPr.append(e)


def _repeat_header(row):
    trPr = row._tr.get_or_add_trPr()
    e = OxmlElement("w:tblHeader"); e.set(qn("w:val"), "true"); trPr.append(e)


def _col_widths(table, widths_cm):
    table.autofit = False
    tbl = table._tbl
    grid = tbl.tblGrid
    for i, gc in enumerate(grid.findall(qn("w:gridCol"))):
        if i < len(widths_cm):
            gc.set(qn("w:w"), str(int(widths_cm[i] * 567)))
    for row in table.rows:
        for i, c in enumerate(row.cells):
            if i < len(widths_cm):
                c.width = Cm(widths_cm[i])
    tblW = tbl.tblPr.find(qn("w:tblW"))
    if tblW is None:
        tblW = OxmlElement("w:tblW"); tbl.tblPr.append(tblW)
    tblW.set(qn("w:w"), str(int(sum(widths_cm) * 567))); tblW.set(qn("w:type"), "dxa")
    lay = OxmlElement("w:tblLayout"); lay.set(qn("w:type"), "fixed"); tbl.tblPr.append(lay)


def _font(run, size=None, bold=None, color=None, head=False, latin=None, italic=None, spacing=None):
    f = run.font
    east = T["head_font"] if head else T["body_font"]
    f.name = latin or (T["latin"] if head else T["body_font"])
    rPr = run._element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts"); rPr.insert(0, rFonts)
    rFonts.set(qn("w:eastAsia"), east)
    if size: f.size = Pt(size)
    if bold is not None: f.bold = bold
    if italic is not None: f.italic = italic
    if color: f.color.rgb = rgb(color)
    if spacing is not None:
        sp = OxmlElement("w:spacing"); sp.set(qn("w:val"), str(spacing)); rPr.append(sp)
    return run


def _para(container, text="", size=10.5, bold=False, color=None, head=False, align=None, before=0, after=4,
          line=1.35, keep_next=False, italic=False, latin=None, spacing=None):
    p = container.add_paragraph()
    pf = p.paragraph_format
    pf.space_before = Pt(before); pf.space_after = Pt(after); pf.line_spacing = line
    pf.keep_with_next = keep_next
    if align: p.alignment = align
    if text:
        _font(p.add_run(text), size, bold, color or T["ink"], head, latin, italic, spacing)
    return p


def _run(p, text, **kw):
    kw.setdefault("color", T["ink"])
    return _font(p.add_run(text), **kw)


def _hm(s):
    return (s or "")[-5:]


def _date_cn(d):
    try:
        dt = datetime.strptime(d[:10], "%Y-%m-%d")
        return f"{dt.month}月{dt.day}日 · 周{WEEK[dt.weekday()]}"
    except Exception:
        return d or ""


def _left_rule(paragraph, color, size=18):
    pPr = paragraph._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    e = OxmlElement("w:left"); e.set(qn("w:val"), "single"); e.set(qn("w:sz"), str(size))
    e.set(qn("w:space"), "8"); e.set(qn("w:color"), color); bdr.append(e)
    pPr.append(bdr)


def _bottom_rule(paragraph, color, size=6):
    pPr = paragraph._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    e = OxmlElement("w:bottom"); e.set(qn("w:val"), "single"); e.set(qn("w:sz"), str(size))
    e.set(qn("w:space"), "4"); e.set(qn("w:color"), color); bdr.append(e)
    pPr.append(bdr)


def _field(paragraph, instr, **fontkw):
    r = paragraph.add_run(); _font(r, **fontkw)
    a = OxmlElement("w:fldChar"); a.set(qn("w:fldCharType"), "begin")
    b = OxmlElement("w:instrText"); b.set(qn("xml:space"), "preserve"); b.text = instr
    c = OxmlElement("w:fldChar"); c.set(qn("w:fldCharType"), "separate")
    t = OxmlElement("w:t"); t.text = "1"
    d = OxmlElement("w:fldChar"); d.set(qn("w:fldCharType"), "end")
    for el in (a, b, c, t, d):
        r._r.append(el)


def _hyperlink(paragraph, url, text, color=None, size=9):
    part = paragraph.part
    r_id = part.relate_to(url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
                          is_external=True)
    h = OxmlElement("w:hyperlink"); h.set(qn("r:id"), r_id)
    r = OxmlElement("w:r"); rPr = OxmlElement("w:rPr")
    fonts = OxmlElement("w:rFonts"); fonts.set(qn("w:eastAsia"), T["body_font"]); fonts.set(qn("w:ascii"), T["body_font"])
    rPr.append(fonts)
    c = OxmlElement("w:color"); c.set(qn("w:val"), color or T["accent2"]); rPr.append(c)
    sz = OxmlElement("w:sz"); sz.set(qn("w:val"), str(int(size * 2))); rPr.append(sz)
    u = OxmlElement("w:u"); u.set(qn("w:val"), "single"); rPr.append(u)
    r.append(rPr)
    t = OxmlElement("w:t"); t.text = text; t.set(qn("xml:space"), "preserve"); r.append(t)
    h.append(r); paragraph._p.append(h)


# ---------------------------------------------------------------- assets
class Assets:
    def __init__(self, cache_dir=None):
        self.dir = Path(cache_dir or Path(tempfile.gettempdir()) / "tripilot_book_cache")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.credits: list[str] = []

    def _get(self, url, suffix=".jpg"):
        if not url:
            return None
        f = self.dir / (hashlib.md5(url.encode()).hexdigest() + suffix)
        if not f.exists():
            try:
                r = httpx.get(url, timeout=12, follow_redirects=True)
                if r.status_code != 200 or len(r.content) < 800:
                    return None
                f.write_bytes(r.content)
            except Exception:
                return None
        return f

    def photo(self, url, ratio=(4, 3), width_px=900):
        """Download and center-crop to a fixed ratio so images never distort or overflow."""
        f = self._get(url)
        if not f or Image is None:
            return None
        out = f.with_name(f.stem + f"_{ratio[0]}x{ratio[1]}.jpg")
        if not out.exists():
            try:
                im = Image.open(f).convert("RGB")
                im = ImageOps.fit(im, (width_px, int(width_px * ratio[1] / ratio[0])), Image.LANCZOS)
                im.save(out, quality=78, optimize=True)
            except Exception:
                return None
        return out

    def static_map(self, plan, size=(1000, 560)):
        """Route overview map from the AMap static map service (real map tiles, numbered stops)."""
        key = os.environ.get("AMAP_WEB_KEY", "")
        if not key:
            return None
        places = plan.get("places", {})
        pts, markers, labels = [], [], []
        n = 0
        for day in plan.get("days", []):
            for it in day.get("items", []):
                p = places.get(it.get("place_id") or "")
                if not p or it.get("status") == "skipped":
                    continue
                pts.append(f"{p['lng']:.6f},{p['lat']:.6f}")
                if it.get("kind") in ("visit", "meal", "hotel"):
                    n += 1
                    lab = str(n) if n < 10 else chr(ord("A") + n - 10)
                    col = "0x" + (T["accent"] if it.get("kind") != "meal" else T["accent2"])
                    markers.append(f"mid,{col},{lab}:{p['lng']:.6f},{p['lat']:.6f}")
        if not pts:
            return None
        # prefer real route geometry from AMap legs; fall back to straight segments
        poly = []
        for day in plan.get("days", []):
            for it in day.get("items", []):
                pl = (it.get("leg") or {}).get("polyline") or []
                if pl:
                    poly.extend(pl)
        if len(poly) > 2:
            step = max(1, len(poly) // 90)
            seq = [f"{x:.5f},{y:.5f}" for x, y in poly[::step]] + [f"{poly[-1][0]:.5f},{poly[-1][1]:.5f}"]
        else:
            seq = pts[:60]
        params = {"size": f"{size[0] // 2}*{size[1] // 2}", "scale": 2, "key": key,
                  "markers": "|".join(markers)[:1800],
                  "paths": f"4,0x{T['accent2']},0.85,,:" + ";".join(seq)}
        cache = self.dir / ("map_" + hashlib.md5(repr(sorted((k, v) for k, v in params.items() if k != "key")).encode()).hexdigest() + ".png")
        if not cache.exists():
            try:
                r = httpx.get("https://restapi.amap.com/v3/staticmap", params=params, timeout=15)
                if r.headers.get("content-type", "").startswith("image"):
                    cache.write_bytes(r.content)
                else:
                    return None
            except Exception:
                return None
        self.credits.append("路线总览图：高德地图静态地图服务")
        return cache

    def qr(self, text):
        if qrcode is None:
            return None
        f = self.dir / ("qr_" + hashlib.md5(text.encode()).hexdigest() + ".png")
        if not f.exists():
            q = qrcode.QRCode(border=1, box_size=8, error_correction=qrcode.constants.ERROR_CORRECT_M)
            q.add_data(text); q.make(fit=True)
            q.make_image(fill_color="#" + T["ink"], back_color="white").save(f)
        return f


def nav_url(p):
    return (f"https://uri.amap.com/marker?position={p['lng']},{p['lat']}&name={p['name']}"
            f"&src=tripilot&coordinate=gaode&callnative=1")


# ---------------------------------------------------------------- document skeleton
def _setup(doc, plan):
    st = doc.styles["Normal"]
    st.font.name = T["body_font"]; st.font.size = Pt(10.5)
    st.element.rPr.rFonts.set(qn("w:eastAsia"), T["body_font"])
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.top_margin = sec.bottom_margin = Cm(1.6)
    sec.left_margin = sec.right_margin = Cm(1.8)
    sec.header_distance = sec.footer_distance = Cm(0.8)
    sec.different_first_page_header_footer = True
    # header / footer for body pages
    hp = sec.header.paragraphs[0]
    hp.paragraph_format.space_after = Pt(0)
    _run(hp, "TRIPILOT", size=8, bold=True, color=T["accent"], latin="Arial", spacing=30)
    _run(hp, "   旅行手册  ·  " + plan.get("title", ""), size=8, color=T["muted"])
    _bottom_rule(hp, T["rule"], 4)
    fp = sec.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _run(fp, "从家门到家门  ", size=8, color=T["muted"])
    _field(fp, "PAGE", size=8, bold=True, color=T["ink"], latin="Arial")
    return sec


def _usable_width_cm():
    return 21 - 1.8 * 2


def _section_title(doc, kicker, title, page_break=True):
    k = _para(doc, kicker.upper(), size=8.5, bold=True, color=T["accent"], latin="Arial", spacing=40, after=2, keep_next=True)
    k.paragraph_format.page_break_before = page_break
    p = _para(doc, title, size=22, bold=True, head=True, after=10, keep_next=True, line=1.15)
    _bottom_rule(p, T["ink"], 8)
    return p


# ---------------------------------------------------------------- pages
def _iter_items(plan):
    for di, day in enumerate(plan.get("days", [])):
        for it in day.get("items", []):
            yield di, day, it


def _stops(plan):
    places = plan.get("places", {})
    n = 0
    out = []
    for di, day, it in _iter_items(plan):
        if it.get("kind") in ("visit", "meal", "hotel") and it.get("status") != "skipped":
            n += 1
            out.append((n, di, it, places.get(it.get("place_id") or "", {})))
    return out


def _cover(doc, plan, assets):
    req = plan.get("request", {})
    stops = _stops(plan)
    hero = None
    for _, _, it, p in stops:
        if it.get("kind") == "visit" and (p.get("image") or {}).get("url"):
            hero = assets.photo(p["image"]["url"], ratio=(17.4, 13.2), width_px=1600)
            if hero:
                hero_src = p
                break
    _para(doc, "TRIPILOT  ·  TRAVEL BOOK", size=8.5, bold=True, color=T["accent"], latin="Arial", spacing=60, after=10)
    if hero:
        doc.add_picture(str(hero), width=Cm(_usable_width_cm()))
        doc.paragraphs[-1].paragraph_format.space_after = Pt(2)
        _para(doc, f"封面：{hero_src.get('name')}（{(hero_src.get('image') or {}).get('source', '')}）", size=7,
              color=T["muted"], after=14)
    else:
        t = doc.add_table(rows=1, cols=1); _col_widths(t, [_usable_width_cm()])
        c = t.cell(0, 0); _set_cell_bg(c, T["band"]); c.height = Cm(9)
        _para(c, (plan.get("city") or "").upper(), size=40, bold=True, head=True, color=T["muted"],
              align=WD_ALIGN_PARAGRAPH.CENTER, before=90)
    city = plan.get("city", "")
    _para(doc, plan.get("title", ""), size=30, bold=True, head=True, after=4, line=1.1)
    _para(doc, plan.get("subtitle", ""), size=13, color=T["muted"], after=16)
    # facts strip
    days = plan.get("days", [])
    d0 = _date_cn(req.get("date_start") or (days[0]["date"] if days else ""))
    facts = [("出发", f"{req.get('origin', {}).get('name', '')}  {_hm(req.get('earliest_depart'))}"),
             ("日期", d0 + (f"  起 {len(days)} 天" if len(days) > 1 else "")),
             ("同行", f"{req.get('travelers', 1)} 人"),
             ("最晚到家", f"{req.get('home', {}).get('name', '')}  {_hm(req.get('latest_home'))}")]
    t = doc.add_table(rows=2, cols=4)
    _col_widths(t, [_usable_width_cm() / 4] * 4)
    _table_borders(t, T["ink"], 8, inside_h=False, outer=True)
    for i, (k, v) in enumerate(facts):
        _cell_margins(t.cell(0, i), 120, 0, 0, 80); _cell_margins(t.cell(1, i), 20, 120, 0, 80)
        _para(t.cell(0, i), k, size=8, color=T["muted"], after=0)
        _para(t.cell(1, i), v, size=10.5, bold=True, after=0)
        t.cell(0, i).paragraphs[0]._p.getparent().remove(t.cell(0, i).paragraphs[0]._p)
        t.cell(1, i).paragraphs[0]._p.getparent().remove(t.cell(1, i).paragraphs[0]._p)
    _para(doc, "", after=6)
    if req.get("raw_text"):
        p = _para(doc, "", after=0, line=1.5)
        _left_rule(p, T["accent"], 18)
        _run(p, "“" + req["raw_text"] + "”", size=10, color=T["muted"], italic=False)
    _para(doc, f"由 Tripilot 基于高德地图真实数据规划、核验 · 生成于 {plan.get('created_at', '')[:10]}"
               + ("（历史演示案例）" if plan.get("mode") == "demo" else ""), size=7.5, color=T["muted"], before=10)


def _overview(doc, plan, assets):
    _section_title(doc, "Overview", "行程总览")
    m = plan.get("metrics", {})
    req = plan.get("request", {})
    stats = [(f"{m.get('n_visits', len(_stops(plan)))}", "个地点"),
             (f"{round((m.get('walk_m') or 0) / 1000, 1)}", "公里步行"),
             (f"{m.get('total_travel_min', 0)}", "分钟在路上"),
             (f"¥{int(m.get('cost_cny') or 0)}", f"预计花费 / 预算 ¥{int(req.get('budget_cny') or 0)}"),
             (f"{m.get('return_slack_min', 0)}", "分钟返程余量")]
    t = doc.add_table(rows=2, cols=len(stats))
    w = _usable_width_cm() / len(stats)
    _col_widths(t, [w] * len(stats))
    _table_borders(t, None, inside_h=False)
    for i, (v, k) in enumerate(stats):
        for r in (0, 1):
            _cell_margins(t.cell(r, i), 0, 0, 0, 60)
        c = t.cell(0, i); c.paragraphs[0].paragraph_format.space_after = Pt(0)
        _run(c.paragraphs[0], v, size=20, bold=True, color=T["accent"] if i == 0 else T["ink"], latin="Georgia")
        c2 = t.cell(1, i); c2.paragraphs[0].paragraph_format.space_after = Pt(0)
        _run(c2.paragraphs[0], k, size=8, color=T["muted"])
    _para(doc, "", after=4)
    mp = assets.static_map(plan)
    if mp:
        doc.add_picture(str(mp), width=Cm(_usable_width_cm()))
        _para(doc, "路线总览 · 红色编号为游览点，青色为用餐点；底图与路线坐标来自高德地图", size=7.5, color=T["muted"], after=10)
    # timetable per day
    places = plan.get("places", {})
    for di, day in enumerate(plan.get("days", [])):
        _para(doc, f"DAY {di + 1}  ·  {_date_cn(day.get('date'))}", size=11, bold=True, head=True, before=6, after=4,
              keep_next=True)
        rows = [it for it in day.get("items", []) if it.get("status") != "skipped"]
        t = doc.add_table(rows=len(rows) + 1, cols=4)
        _col_widths(t, [2.6, 6.4, 5.8, 2.6])
        _table_borders(t, T["rule"], 4)
        hdr = ["时间", "地点", "怎么去", "停留"]
        for i, h in enumerate(hdr):
            c = t.cell(0, i); _set_cell_bg(c, T["ink"]); _cell_margins(c, 60, 60, 100, 100)
            c.paragraphs[0].paragraph_format.space_after = Pt(0)
            _run(c.paragraphs[0], h, size=8.5, bold=True, color="FFFFFF")
        _repeat_header(t.rows[0])
        for r, it in enumerate(rows, start=1):
            p = places.get(it.get("place_id") or "", {})
            leg = it.get("leg") or {}
            stay = ""
            try:
                a = datetime.strptime(it["start"], "%Y-%m-%dT%H:%M"); b = datetime.strptime(it["end"], "%Y-%m-%dT%H:%M")
                mins = int((b - a).total_seconds() // 60)
                stay = f"{mins} 分钟" if mins > 0 else ""
            except Exception:
                pass
            name = p.get("name") or KIND_CN.get(it.get("kind"), "")
            if it.get("kind") == "home":
                name = ("出发 · " if r == 1 else "到家 · ") + (p.get("name") or req.get("home", {}).get("name", ""))
            vals = [f"{_hm(it.get('start'))}", name,
                    (f"{MODE_CN.get(leg.get('mode'), leg.get('mode', ''))} {leg.get('minutes', '')} 分钟" if leg else "—"),
                    stay]
            for i, v in enumerate(vals):
                c = t.cell(r, i); _cell_margins(c, 50, 50, 100, 100)
                c.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                if r % 2 == 0:
                    _set_cell_bg(c, T["paper"])
                pp = c.paragraphs[0]; pp.paragraph_format.space_after = Pt(0)
                _run(pp, v, size=9 if i != 1 else 9.5, bold=(i in (0, 1)),
                     color=T["accent"] if (i == 0 and it.get("locked")) else T["ink"],
                     latin="Consolas" if i == 0 else None)
                if i == 2 and leg.get("source") == "estimate":
                    _run(pp, "  估算", size=7, color=STATUS_COLOR["WARNING"])
                if i == 1 and it.get("kind") == "ticket":
                    _run(pp, "  待核实", size=7, color=STATUS_COLOR["WARNING"])
        _no_split(t)


def _stop_block(doc, n, it, p, plan, assets, next_leg, next_name):
    W = _usable_width_cm()
    # heading line: number + name + time
    t = doc.add_table(rows=1, cols=2)
    _col_widths(t, [1.6, W - 1.6]); _table_borders(t, None, inside_h=False)
    c0, c1 = t.cell(0, 0), t.cell(0, 1)
    _cell_margins(c0, 0, 0, 0, 0); _cell_margins(c1, 0, 0, 80, 0)
    c0.paragraphs[0].paragraph_format.space_after = Pt(0)
    _run(c0.paragraphs[0], f"{n:02d}", size=26, bold=True, color=T["accent"], latin="Georgia")
    pp = c1.paragraphs[0]; pp.paragraph_format.space_after = Pt(0); pp.paragraph_format.keep_with_next = True
    _run(pp, p.get("name", ""), size=15, bold=True, head=True)
    p2 = c1.add_paragraph(); p2.paragraph_format.space_after = Pt(0)
    kind = KIND_CN.get(it.get("kind"), "")
    _run(p2, f"{_hm(it.get('start'))}–{_hm(it.get('end'))}  ·  {kind}", size=9, color=T["muted"], latin="Consolas")
    if p.get("rating"):
        _run(p2, f"  ·  高德评分 {p['rating']}", size=9, color=T["muted"])
    if p.get("cost_cny"):
        _run(p2, f"  ·  人均约 ¥{int(p['cost_cny'])}", size=9, color=T["muted"])
    _no_split(t)
    for cell in (c0, c1):
        for q in cell.paragraphs:
            q.paragraph_format.keep_with_next = True
    sep = _para(doc, "", after=4, keep_next=True); _bottom_rule(sep, T["rule"], 4)
    # body: photo left, text right
    body = doc.add_table(rows=1, cols=2)
    left_w = 7.2
    _col_widths(body, [left_w, W - left_w]); _table_borders(body, None, inside_h=False)
    L, R = body.cell(0, 0), body.cell(0, 1)
    _cell_margins(L, 0, 0, 0, 160); _cell_margins(R, 0, 0, 120, 0)
    L.vertical_alignment = R.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
    img = (p.get("image") or {})
    ph = assets.photo(img.get("url"), ratio=(4, 3)) if img.get("url") else None
    lp = L.paragraphs[0]; lp.paragraph_format.space_after = Pt(1)
    if ph:
        lp.add_run().add_picture(str(ph), width=Cm(left_w - 0.3))
        _para(L, f"图片来源：{img.get('source', '')}", size=6.5, color=T["muted"], after=2)
        if img.get("source"):
            assets.credits.append(f"{p.get('name')}：{img.get('source')}")
    else:
        _set_cell_bg(L, T["band"])
        _run(lp, "\n暂无授权图片\n", size=8, color=T["muted"])
        lp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    # QR + nav
    q = assets.qr(nav_url(p))
    if q:
        qt = L.add_table(rows=1, cols=2)
        _col_widths(qt, [1.9, left_w - 2.2]); _table_borders(qt, None, inside_h=False)
        qp = qt.cell(0, 0).paragraphs[0]; qp.paragraph_format.space_after = Pt(0)
        qp.add_run().add_picture(str(q), width=Cm(1.7))
        _cell_margins(qt.cell(0, 0), 40, 0, 0, 0); _cell_margins(qt.cell(0, 1), 80, 0, 60, 0)
        tp = qt.cell(0, 1).paragraphs[0]; tp.paragraph_format.space_after = Pt(1)
        _run(tp, "扫码打开高德地图", size=8, bold=True)
        ap = qt.cell(0, 1).add_paragraph(); ap.paragraph_format.space_after = Pt(0)
        _run(ap, (p.get("address") or "")[:40], size=7.5, color=T["muted"])
    # gallery thumbnails live in the left column so the whole stop stays on one page
    gal = [g for g in (p.get("gallery") or []) if g.get("url") and g.get("url") != img.get("url")][:3]
    pics = [(g, assets.photo(g.get("thumb") or g["url"], ratio=(1, 1), width_px=360)) for g in gal]
    pics = [(g, f) for g, f in pics if f]
    if len(pics) >= 2:
        gt = L.add_table(rows=1, cols=len(pics))
        tw = (left_w - 0.3) / len(pics)
        _col_widths(gt, [tw] * len(pics)); _table_borders(gt, None, inside_h=False)
        for k, (g, f) in enumerate(pics):
            c = gt.cell(0, k); _cell_margins(c, 60, 0, 0 if k == 0 else 40, 0)
            c.paragraphs[0].paragraph_format.space_after = Pt(0)
            c.paragraphs[0].add_run().add_picture(str(f), width=Cm(tw - 0.12))
        srcs = sorted({(g.get("source", "") + (" · " + g["license"] if g.get("license") else "")) for g, _ in pics})
        _para(L, "实景图廊：" + "；".join(srcs)[:60], size=6.5, color=T["muted"], after=0)
        for g, _ in pics:
            assets.credits.append(f"{p.get('name')}：{g.get('source', '')} {g.get('license', '')}".strip())
    # right column text
    def label(cell, text, first=False):
        x = cell.paragraphs[0] if first else cell.add_paragraph()
        x.paragraph_format.space_before = Pt(0 if first else 6); x.paragraph_format.space_after = Pt(1)
        x.paragraph_format.keep_with_next = True
        _run(x, text, size=8, bold=True, color=T["accent"], spacing=20)
        return x

    def text(cell, s, color=None, size=9.5):
        x = cell.add_paragraph(); x.paragraph_format.space_after = Pt(0); x.paragraph_format.line_spacing = 1.4
        _run(x, s, size=size, color=color or T["ink"])
        return x

    first = True
    if p.get("intro"):
        label(R, "是什么", first); first = False; text(R, p["intro"])
    if p.get("why"):
        label(R, "为什么去", first); first = False; text(R, p["why"])
    ph_ = p.get("photo") or {}
    if ph_.get("tips"):
        lab = label(R, "怎么拍", first); first = False
        if ph_.get("evidence") != "sourced":
            _run(lab, "   AI 推测 · 未经实地核验", size=7, color=STATUS_COLOR["WARNING"])
        meta = "  ·  ".join(x for x in [f"焦段 {ph_['focal']}" if ph_.get("focal") else "",
                                         f"最佳时段 {ph_['best_time']}" if ph_.get("best_time") else ""] if x)
        if meta:
            text(R, meta, color=T["accent2"], size=9)
        text(R, ph_["tips"])
        for sp in (ph_.get("spots") or [])[:2]:
            text(R, f"机位 · {sp.get('name', '')}：{sp.get('desc', '')}", size=9)
    poses = (ph_.get("poses") or [])[:3]
    if poses:
        label(R, "拍照姿势", first); first = False
        for k, ps in enumerate(poses, 1):
            x = R.add_paragraph(); x.paragraph_format.space_after = Pt(1); x.paragraph_format.line_spacing = 1.35
            _run(x, f"{k}. {ps.get('title', '')}  ", size=9, bold=True)
            _run(x, ps.get("how", ""), size=9)
    refs = (ph_.get("refs") or [])[:3]
    if refs:
        x = R.add_paragraph(); x.paragraph_format.space_before = Pt(3); x.paragraph_format.space_after = Pt(0)
        _run(x, "看同款  ", size=8, color=T["muted"])
        for r_ in refs:
            _hyperlink(x, r_["url"], r_.get("platform", "参考"), size=8)
            _run(x, "   ", size=8)
    oh = p.get("open_hours") or {}
    if oh:
        lab = label(R, "营业时间", first); first = False
        st = "高德数据" if oh.get("status") == "verified" else "待确认"
        _run(lab, f"   {st}", size=7, color=STATUS_COLOR["PASS" if oh.get("status") == "verified" else "UNKNOWN"])
        text(R, (oh.get("text") or "以现场为准")[:80], size=9)
    if next_leg and next_name:
        label(R, "下一站", first); first = False
        src = "" if next_leg.get("source") == "amap" else "（估算）"
        text(R, f"{next_name} · {MODE_CN.get(next_leg.get('mode'), '')} {next_leg.get('minutes', '')} 分钟"
                f"{(' · ' + next_leg['summary']) if next_leg.get('summary') else ''}{src}", size=9)
    _no_split(body)
    _para(doc, "", after=10)


def _days(doc, plan, assets):
    places = plan.get("places", {})
    n = 0
    shown_hotels = set()
    for di, day in enumerate(plan.get("days", [])):
        if di > 0:
            _para(doc, "", after=18, keep_next=True)
        _section_title(doc, f"Day {di + 1}", f"第 {di + 1} 天  ·  {_date_cn(day.get('date'))}", page_break=(di == 0))
        items = [it for it in day.get("items", []) if it.get("status") != "skipped"]
        for idx, it in enumerate(items):
            if it.get("kind") not in ("visit", "meal", "hotel"):
                if it.get("kind") == "ticket":
                    p = places.get(it.get("place_id") or "", {})
                    tp = _para(doc, "", after=8); _left_rule(tp, T["accent2"], 24)
                    _run(tp, f"{_hm(it.get('start'))}  车次 ", size=10, bold=True)
                    _run(tp, it.get("note") or p.get("name", ""), size=10)
                    _run(tp, "   请在 12306 核实班次与余票", size=8, color=STATUS_COLOR["WARNING"])
                continue
            n += 1
            if it.get("kind") == "hotel" and it.get("place_id") in shown_hotels:
                hp = places.get(it.get("place_id") or "", {})
                tp = _para(doc, "", after=10, keep_next=True); _left_rule(tp, T["accent2"], 24)
                _run(tp, f"{_hm(it.get('start'))}  退房出发  ", size=10, bold=True)
                _run(tp, hp.get("name", ""), size=10)
                _run(tp, "   行李可寄存前台，返程前记得取回", size=8.5, color=T["muted"])
                continue
            if it.get("kind") == "hotel":
                shown_hotels.add(it.get("place_id"))
            nxt = items[idx + 1] if idx + 1 < len(items) else None
            nname = None
            if nxt:
                np_ = places.get(nxt.get("place_id") or "", {})
                nname = np_.get("name") or KIND_CN.get(nxt.get("kind"), "")
                if nxt.get("kind") == "home":
                    nname = "回家 · " + (np_.get("name") or "")
            _stop_block(doc, n, it, places.get(it.get("place_id") or "", {}), plan, assets,
                        (nxt or {}).get("leg"), nname)


def _checklist(doc, plan):
    stops = _stops(plan)
    if not stops:
        return
    _section_title(doc, "Check-in", "打卡清单")
    _para(doc, "出发前打印或截图，每到一站打个勾。最佳拍摄时段为建议值，到现场以光线为准。", size=9, color=T["muted"], after=6)
    t = doc.add_table(rows=len(stops) + 1, cols=5)
    _col_widths(t, [1.0, 1.0, 6.0, 3.4, 6.0]); _table_borders(t, T["rule"], 4)
    for i, h in enumerate(["", "#", "站点", "计划时间", "必拍"]):
        c = t.cell(0, i); _set_cell_bg(c, T["ink"]); _cell_margins(c, 60, 60, 80, 80)
        c.paragraphs[0].paragraph_format.space_after = Pt(0)
        _run(c.paragraphs[0], h, size=8.5, bold=True, color="FFFFFF")
    _repeat_header(t.rows[0])
    for r, (n, di, it, p) in enumerate(stops, 1):
        ph_ = p.get("photo") or {}
        must = (ph_.get("poses") or [{}])[0].get("title") or (ph_.get("spots") or [{}])[0].get("name") or ("美食" if p.get("category") == "food" else "")
        if ph_.get("best_time"):
            must = (must + " · " if must else "") + ph_["best_time"]
        vals = ["□", f"{n:02d}", p.get("name", ""), f"D{di + 1} {_hm(it.get('start'))}–{_hm(it.get('end'))}", must]
        for i, v in enumerate(vals):
            c = t.cell(r, i); _cell_margins(c, 70, 70, 80, 80)
            c.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            c.paragraphs[0].paragraph_format.space_after = Pt(0)
            _run(c.paragraphs[0], v, size=12 if i == 0 else 9, bold=(i in (1, 2)),
                 color=T["accent"] if i in (0, 1) else T["ink"], latin="Consolas" if i in (1, 3) else None)
    _no_split(t)


def _food(doc, plan, assets):
    places = plan.get("places", {})
    foods = [p for p in places.values() if p.get("category") == "food"]
    if not foods:
        return
    _para(doc, "", after=12)
    _section_title(doc, "Eat", "吃什么", page_break=len(_stops(plan)) > 10)
    used = {it.get("place_id") for _, _, it in _iter_items(plan) if it.get("status") != "skipped"}
    t = doc.add_table(rows=len(foods) + 1, cols=4)
    _col_widths(t, [5.0, 2.2, 6.0, 4.2]); _table_borders(t, T["rule"], 4)
    for i, h in enumerate(["餐厅", "人均", "营业时间", "安排"]):
        c = t.cell(0, i); _set_cell_bg(c, T["ink"]); _cell_margins(c, 60, 60, 100, 100)
        c.paragraphs[0].paragraph_format.space_after = Pt(0)
        _run(c.paragraphs[0], h, size=8.5, bold=True, color="FFFFFF")
    _repeat_header(t.rows[0])
    for r, p in enumerate(sorted(foods, key=lambda x: x.get("id") not in used), start=1):
        vals = [p.get("name", ""), f"¥{int(p['cost_cny'])}" if p.get("cost_cny") else "—",
                ((p.get("open_hours") or {}).get("text") or "以现场为准")[:40],
                "已排入行程" if p.get("id") in used else "备选"]
        for i, v in enumerate(vals):
            c = t.cell(r, i); _cell_margins(c, 50, 50, 100, 100)
            c.paragraphs[0].paragraph_format.space_after = Pt(0)
            _run(c.paragraphs[0], v, size=9, bold=(i == 0),
                 color=(T["accent2"] if v == "已排入行程" else T["ink"]))
    _no_split(t)
    _para(doc, "人均与营业时间来自高德地图 POI，仅供参考，以门店当天公告为准。", size=7.5, color=T["muted"], before=4)


def _checks(doc, plan):
    h = plan.get("harness") or {}
    rounds = h.get("rounds") or []
    _section_title(doc, "Checked", "这份行程是怎么核验的")
    final = h.get("final_status", "UNKNOWN")
    p = _para(doc, "", after=6)
    _run(p, "最终结论  ", size=10, color=T["muted"])
    _run(p, STATUS_CN.get(final, final), size=14, bold=True, color=STATUS_COLOR.get(final, T["ink"]))
    _run(p, f"   共 {len(rounds)} 轮核验", size=9, color=T["muted"])
    bm, am = h.get("before_metrics") or {}, h.get("after_metrics") or {}
    keys = [k for k in ("total_travel_min", "walk_m", "return_slack_min", "cost_cny") if k in bm or k in am]
    if keys and all(bm.get(k) == am.get(k) for k in keys):
        _para(doc, "首轮核验没有发现必须修复的问题，下表列出每一项检查的结论。“注意”和“待确认”表示数据无法完全核实，出发前请留意。",
              size=9.5, color=T["muted"], after=6)
        keys = []
    if keys:
        names = {"total_travel_min": "在路上（分钟）", "walk_m": "步行（米）", "return_slack_min": "返程余量（分钟）",
                 "cost_cny": "花费（元）"}
        t = doc.add_table(rows=len(keys) + 1, cols=3)
        _col_widths(t, [6, 5.7, 5.7]); _table_borders(t, T["rule"], 4)
        for i, x in enumerate(["指标", "修复前", "修复后"]):
            c = t.cell(0, i); _set_cell_bg(c, T["band"]); c.paragraphs[0].paragraph_format.space_after = Pt(0)
            _run(c.paragraphs[0], x, size=8.5, bold=True)
        for r, k in enumerate(keys, 1):
            for i, v in enumerate([names[k], bm.get(k, "—"), am.get(k, "—")]):
                c = t.cell(r, i); c.paragraphs[0].paragraph_format.space_after = Pt(0)
                _run(c.paragraphs[0], str(v), size=9, bold=(i == 2))
        _no_split(t)
        _para(doc, "", after=4)
    for rd in rounds:
        _para(doc, f"第 {rd.get('round', 0) + 1} 轮", size=10.5, bold=True, head=True, before=6, after=3, keep_next=True)
        grouped = {}
        for c in rd.get("checks") or []:
            k = (c.get("checker"), c.get("status"))
            if k in grouped:
                grouped[k]["_n"] += 1
            else:
                grouped[k] = dict(c, _n=1)
        checks = list(grouped.values())
        for c in checks:
            if c["_n"] > 1:
                c["issue"] = f"{c.get('issue', '')}（共 {c['_n']} 处）"
        order = {"FAIL": 0, "WARNING": 1, "UNKNOWN": 2, "PASS": 3}
        checks.sort(key=lambda c: order.get(c.get("status"), 9))
        if checks:
            t = doc.add_table(rows=len(checks), cols=3)
            _col_widths(t, [2.0, 3.4, 12.0]); _table_borders(t, T["rule"], 4)
            for r, c in enumerate(checks):
                st = c.get("status", "UNKNOWN")
                vals = [STATUS_CN.get(st, st), CHECKER_CN.get(c.get("checker"), c.get("checker", "")), c.get("issue", "")]
                for i, v in enumerate(vals):
                    cell = t.cell(r, i); _cell_margins(cell, 40, 40, 80, 80)
                    cell.paragraphs[0].paragraph_format.space_after = Pt(0)
                    _run(cell.paragraphs[0], v, size=9, bold=(i == 0),
                         color=STATUS_COLOR.get(st) if i == 0 else T["ink"])
            _no_split(t)
        for a in rd.get("actions") or []:
            ap = _para(doc, "", before=3, after=0); _left_rule(ap, T["accent2"], 12)
            _run(ap, "修复  ", size=8.5, bold=True, color=T["accent2"]); _run(ap, a, size=9)


def _plan_b(doc, plan):
    has_food = any(p.get("category") == "food" for p in plan.get("places", {}).values())
    if has_food:
        _para(doc, "", after=14)
    _section_title(doc, "Plan B", "如果计划有变", page_break=not has_food)
    req = plan.get("request", {})
    tips = [("晚出门了", "打开 Tripilot 出行模式，点“晚出发 30/60 分钟”。系统保留已完成和锁定的节点，只重排剩下的站点，并重新核验返程时间。"),
            ("某一站不想去了", "在该站点上点“跳过”，前后两站会重新连接，并用高德路线重算交通时间。"),
            ("想多待一会儿", "点“多玩 15 分钟”，后续行程自动顺延；如果会压到返程，系统会提示删去效用最低的非必去点。"),
            ("需要立刻回家", f"点“现在回家”，按当前位置计算回到{req.get('home', {}).get('name', '终点')}的路线，最晚到家时间 {_hm(req.get('latest_home'))}。")]
    for k, v in tips:
        p = _para(doc, "", after=6, line=1.45, keep_next=False)
        _left_rule(p, T["accent"], 18)
        _run(p, k + "\n", size=10.5, bold=True, head=True)
        _run(p, v, size=9.5)
    alts = [(pl.get("name"), [plan["places"][a]["name"] for a in pl.get("alternatives", []) if a in plan.get("places", {})])
            for pl in plan.get("places", {}).values() if pl.get("alternatives")]
    used = {it.get("place_id") for _, _, it in _iter_items(plan) if it.get("status") != "skipped"}
    alts = [(a, bs) for (a, bs), pl in zip(alts, [p for p in plan.get("places", {}).values() if p.get("alternatives")])
            if pl.get("id") in used and bs][:4]
    if alts:
        _para(doc, "临时换点", size=11, bold=True, head=True, before=8, after=3, keep_next=True)
        for a, bs in alts:
            _para(doc, f"{a} → {'、'.join(bs)}", size=9.5, after=2)


def _appendix(doc, plan, assets):
    _section_title(doc, "Info", "信息汇总")
    req = plan.get("request", {})
    tickets = req.get("tickets") or []
    if tickets:
        _para(doc, "城际交通", size=11, bold=True, head=True, after=3, keep_next=True)
        t = doc.add_table(rows=len(tickets) + 1, cols=5)
        _col_widths(t, [2.4, 5.2, 3.4, 3.4, 3.0]); _table_borders(t, T["rule"], 4)
        for i, h in enumerate(["车次", "区间", "出发", "到达", "状态"]):
            c = t.cell(0, i); _set_cell_bg(c, T["band"]); c.paragraphs[0].paragraph_format.space_after = Pt(0)
            _run(c.paragraphs[0], h, size=8.5, bold=True)
        for r, tk in enumerate(tickets, 1):
            vals = [tk.get("code", ""), f"{tk.get('from', '')} → {tk.get('to', '')}", tk.get("depart", "")[5:].replace("T", " "),
                    tk.get("arrive", "")[5:].replace("T", " "), "已核实" if tk.get("verified") else "待 12306 核实"]
            for i, v in enumerate(vals):
                c = t.cell(r, i); c.paragraphs[0].paragraph_format.space_after = Pt(0)
                _run(c.paragraphs[0], v, size=9, color=STATUS_COLOR["WARNING"] if i == 4 and not tk.get("verified") else T["ink"])
        _no_split(t)
        _para(doc, "", after=6)
    _para(doc, "地点与导航", size=11, bold=True, head=True, after=3, keep_next=True)
    seen = set()
    for n, di, it, p in _stops(plan):
        if p.get("id") in seen:
            continue
        seen.add(p.get("id"))
        pp = _para(doc, "", after=2)
        _run(pp, f"{n:02d}  {p.get('name', '')}  ", size=9.5, bold=True)
        _run(pp, (p.get("address") or "") + "  ", size=8.5, color=T["muted"])
        _hyperlink(pp, nav_url(p), "高德导航", size=8.5)
    if plan.get("unverified"):
        _para(doc, "出发前请自行确认", size=11, bold=True, head=True, before=10, after=3, keep_next=True)
        for u in plan["unverified"]:
            up = _para(doc, "", after=2); _run(up, "□  ", size=10, color=T["accent"]); _run(up, u, size=9.5)
    _para(doc, "数据来源", size=11, bold=True, head=True, before=10, after=3, keep_next=True)
    src = ["地点、营业时间、评分、人均与图片：高德地图 POI 搜索服务", "交通时间与距离：高德地图路径规划服务（步行、公交、驾车）"]
    src += sorted(set(c for c in assets.credits if c.startswith("路线")))
    if any(((it.get("leg") or {}).get("source") == "estimate") for _, _, it in _iter_items(plan)):
        src.append("标注“估算”的交通段未取得高德路线，按距离估算")
    for s in src:
        _para(doc, "·  " + s, size=8.5, color=T["muted"], after=1)


# ---------------------------------------------------------------- entry
def export_docx(plan: dict, out_path: str, cache_dir: str | None = None) -> str:
    assets = Assets(cache_dir)
    doc = Document()
    _setup(doc, plan)
    _cover(doc, plan, assets)
    _overview(doc, plan, assets)
    _days(doc, plan, assets)
    _checklist(doc, plan)
    _food(doc, plan, assets)
    _plan_b(doc, plan)
    _checks(doc, plan)
    _appendix(doc, plan, assets)
    core = doc.core_properties
    core.title = plan.get("title", "Tripilot 旅行手册"); core.author = "Tripilot"; core.subject = "旅行手册"
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    doc.save(out_path)
    return out_path
