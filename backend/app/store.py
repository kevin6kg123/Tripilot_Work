"""In-memory + on-disk store for jobs and trips, plus the per-run tool log collector."""
from __future__ import annotations

import contextvars
import json
import os
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNS_DIR = ROOT / "runs" / "trips"
EXAMPLES_DIR = ROOT / "examples"
CACHE_DIR = ROOT / "cache"

_lock = threading.RLock()
_jobs: dict[str, dict] = {}
_trips: dict[str, dict] = {}


def now_iso(seconds: bool = True) -> str:
    return datetime.now().isoformat(timespec="seconds" if seconds else "minutes")


def load_env() -> None:
    """Load ROOT/.env into os.environ (without overriding real environment variables)."""
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env", override=False)
    except Exception:
        p = ROOT / ".env"
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


# ---------------------------------------------------------------- tool log
_log_var: contextvars.ContextVar[list | None] = contextvars.ContextVar("tripilot_tool_log", default=None)


@contextmanager
def tool_log_scope(entries: list | None = None):
    """All amap / llm calls made inside this scope (and copied contexts) append to `entries`."""
    entries = [] if entries is None else entries
    token = _log_var.set(entries)
    try:
        yield entries
    finally:
        _log_var.reset(token)


def log_call(tool: str, args: str, ok: bool, ms: int, cached: bool, **extra) -> None:
    entry = {"t": now_iso(), "tool": tool, "args": args, "ok": bool(ok), "ms": int(ms), "cached": bool(cached)}
    entry.update(extra)
    sink = _log_var.get()
    if sink is not None:
        sink.append(entry)


def current_log() -> list | None:
    return _log_var.get()


# ---------------------------------------------------------------- jobs
def new_job(text: str, step_defs: list[tuple[str, str]]) -> dict:
    job_id = "job_" + uuid.uuid4().hex[:10]
    job = {
        "job_id": job_id, "status": "running", "created_at": now_iso(), "text": text,
        "steps": [{"name": label, "key": key, "status": "pending", "detail": "", "t": None, "t_end": None, "ms": None}
                  for key, label in step_defs],
        "trip_id": None, "error": None,
    }
    with _lock:
        _jobs[job_id] = job
    return job


def get_job(job_id: str) -> dict | None:
    with _lock:
        return _jobs.get(job_id)


def job_view(job: dict) -> dict:
    with _lock:
        out = {k: job[k] for k in ("job_id", "status", "steps", "trip_id", "error") if k in job}
        out["steps"] = [dict(s) for s in job["steps"]]
        return out


def step_begin(job: dict, key: str, detail: str = "") -> dict:
    with _lock:
        for s in job["steps"]:
            if s["key"] == key:
                s.update(status="running", detail=detail, t=now_iso(), t_end=None, ms=None)
                s["_t0"] = datetime.now().timestamp()
                return s
    raise KeyError(key)


def step_end(job: dict, key: str, status: str = "done", detail: str = "") -> None:
    with _lock:
        for s in job["steps"]:
            if s["key"] == key:
                t0 = s.pop("_t0", None)
                s.update(status=status, detail=detail, t_end=now_iso())
                s["ms"] = int((datetime.now().timestamp() - t0) * 1000) if t0 else None
                return


def step_update(job: dict, key: str, detail: str) -> None:
    with _lock:
        for s in job["steps"]:
            if s["key"] == key:
                s["detail"] = detail
                return


def finish_job(job: dict, trip_id: str | None = None, error: str | None = None) -> None:
    with _lock:
        job["trip_id"] = trip_id
        job["error"] = error
        job["status"] = "error" if error else "done"


# ---------------------------------------------------------------- trips
def save_trip(plan: dict) -> None:
    tid = plan["trip_id"]
    with _lock:
        _trips[tid] = plan
    try:
        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        tmp = RUNS_DIR / f"{tid}.json.tmp"
        tmp.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        tmp.replace(RUNS_DIR / f"{tid}.json")
    except Exception:
        pass


def _safe(tid: str) -> str:
    return "".join(c for c in tid if c.isalnum() or c in "-_.")


def get_trip(trip_id: str) -> dict | None:
    with _lock:
        if trip_id in _trips:
            return _trips[trip_id]
    tid = _safe(trip_id)
    for base in (RUNS_DIR, EXAMPLES_DIR):
        p = base / f"{tid}.json"
        if p.exists():
            try:
                plan = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            with _lock:
                _trips[trip_id] = plan
            return plan
    # example files may carry a different trip_id than file name
    if EXAMPLES_DIR.exists():
        for p in EXAMPLES_DIR.glob("*.json"):
            try:
                plan = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if plan.get("trip_id") == trip_id:
                with _lock:
                    _trips[trip_id] = plan
                return plan
    return None


def list_examples() -> list[dict]:
    out = []
    if EXAMPLES_DIR.exists():
        for p in sorted(EXAMPLES_DIR.glob("*.json")):
            try:
                plan = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(plan, dict) or "trip_id" not in plan:
                continue
            out.append({"trip_id": plan["trip_id"], "title": plan.get("title", ""),
                        "subtitle": plan.get("subtitle", ""), "mode": "demo"})
    return out
