"""HTTP API (see docs/ARCHITECTURE.md). Web-service AMap keys are never returned to the browser."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from urllib.parse import quote

from starlette.background import BackgroundTask
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import weather, audit, llm, photos_api, pipeline, store
from .tools import amap as A

store.load_env()
FRONTEND = store.ROOT / "frontend"

app = FastAPI(title="Tripilot", version="1.0")
app.include_router(photos_api.router)
app.include_router(weather.router)


class PlanBody(BaseModel):
    text: str = Field(max_length=3000)
    overrides: dict | None = None


class ReplanBody(BaseModel):
    trip_id: str
    now: str
    event: dict


class AuditBody(BaseModel):
    text: str = Field(max_length=3000)


class TicketBody(BaseModel):
    leg: str
    code: str
    depart: str


def _trip_or_404(trip_id: str) -> dict:
    plan = store.get_trip(trip_id)
    if plan is None:
        raise HTTPException(404, f"trip {trip_id} not found")
    return plan


@app.get("/api/config")
def config():
    return {"amap_js_key": os.getenv("AMAP_JS_KEY", ""), "amap_proxy":bool(os.getenv("TRIPILOT_PUBLIC")), "amap_js_security": "" if os.getenv("TRIPILOT_PUBLIC") else os.getenv("AMAP_JS_SECURITY", ""),
            "llm_ready": llm.llm_ready(), "amap_ready": A.get_client().ready}


@app.get("/api/examples")
def examples():
    return store.list_examples()


@app.post("/api/plan")
def plan(body: PlanBody):
    if not body.text.strip():
        raise HTTPException(400, "text is empty")
    if os.getenv("TRIPILOT_PUBLIC") and body.overrides:
        allowed = {"travelers","budget_cny","preferences","pace","tickets_text"}
        if body.overrides.keys() - allowed:
            raise HTTPException(400, "请通过网页设置行程偏好")
    return {"job_id": pipeline.start_job(body.text.strip(), body.overrides)}


@app.get("/api/jobs/{job_id}")
def job(job_id: str):
    j = store.get_job(job_id)
    if j is None:
        raise HTTPException(404, "job not found")
    return store.job_view(j)


@app.get("/api/trips/{trip_id}")
def trip(trip_id: str):
    return _trip_or_404(trip_id)


@app.post("/api/replan")
def replan(body: ReplanBody):
    plan_ = _trip_or_404(body.trip_id)
    try:
        return pipeline.replan_trip(plan_, body.event, body.now)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(501, str(e))


@app.post("/api/trips/{trip_id}/ticket")
def switch_ticket(trip_id: str, body: TicketBody):
    plan_ = _trip_or_404(trip_id)
    try:
        return pipeline.switch_ticket(plan_, body.leg, body.code, body.depart)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(501, str(e))


@app.post("/api/audit")
def audit_route(body: AuditBody):
    if not body.text.strip():
        raise HTTPException(400, "text is empty")
    try:
        return audit.audit_text(body.text)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except A.AmapError as e:
        raise HTTPException(502, f"高德服务暂不可用：{e}")


@app.post("/api/compare/{trip_id}")
def compare(trip_id: str):
    plan_ = _trip_or_404(trip_id)
    try:
        return pipeline.compare_trip(plan_)
    except RuntimeError as e:
        raise HTTPException(501, str(e))


@app.get("/api/export/{name}")
def export(name: str):
    stem, _, ext = name.rpartition(".")
    if ext not in ("docx", "ics") or not stem:
        raise HTTPException(404, "use /api/export/{trip_id}.docx or .ics")
    plan_ = _trip_or_404(stem)
    from . import publisher
    out = Path(tempfile.mkdtemp(prefix="tripilot_export_")) / f"plan.{ext}"
    if ext == "docx":
        publisher.export_docx(plan_, str(out), cache_dir=str(store.CACHE_DIR / "book"))
        media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    else:
        publisher.export_ics(plan_, str(out))
        media = "text/calendar; charset=utf-8"
    def clean_export():
        out.unlink(missing_ok=True)
        out.parent.rmdir()
    return FileResponse(str(out), media_type=media, filename=f"{store._safe(stem)}.{ext}",
                        background=BackgroundTask(clean_export))


@app.get("/api/navurl")
def navurl(lng: float, lat: float, name: str = "", mode: str = Query("walk", pattern="^(walk|car|bus|ride)$"),
           redirect: int = 0):
    url = f"https://uri.amap.com/navigation?to={lng},{lat},{quote(name)}&mode={mode}&callnative=1"
    if redirect:
        return RedirectResponse(url)
    return JSONResponse({"url": url})


@app.get("/")
def index():
    f = FRONTEND / "index.html"
    if not f.exists():
        raise HTTPException(404, "frontend/index.html not found")
    return FileResponse(str(f))


if FRONTEND.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND), html=True), name="frontend")
