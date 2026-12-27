"""Unified LLM adapter. Always returns parsed JSON or None (callers then fall back to rules / templates).

LLM_PROVIDER=openai   -> OpenAI-compatible /chat/completions (LLM_BASE_URL, LLM_API_KEY, LLM_MODEL)
LLM_PROVIDER=cli      -> local agent CLI named by LLM_CLI_BIN, called as `<bin> run --format json -m <LLM_MODEL> "<prompt>"`
LLM_PROVIDER empty    -> disabled
Nothing secret lives in this file: everything comes from environment variables.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from . import store

store.load_env()

CACHE_DIR = store.CACHE_DIR / "llm"
_sem = threading.Semaphore(2)
_state = {"fails": 0, "disabled_until": 0.0, "last_error": ""}


def provider() -> str:
    return (os.getenv("LLM_PROVIDER") or "").strip().lower()


def llm_ready() -> bool:
    p = provider()
    if p == "socket":
        return Path("/run/tripilot-parse/parse.sock").exists()
    if p == "openai":
        return bool(os.getenv("LLM_BASE_URL") and os.getenv("LLM_API_KEY") and os.getenv("LLM_MODEL"))
    if p == "cli":
        return bool(os.getenv("LLM_MODEL")) and _cli_path() is not None
    return False


def last_error() -> str:
    return _state["last_error"]


def _cli_path() -> str | None:
    return (lambda b: (shutil.which(b) or shutil.which(b + ".cmd") or shutil.which(b + ".exe")) if b else None)(os.getenv("LLM_CLI_BIN", "").strip())


def extract_json(text: str) -> Any | None:
    """Pull the first JSON object/array out of a model reply (handles ``` fences and chatter)."""
    if not text:
        return None
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S | re.I)
    if m:
        t = m.group(1).strip()
    try:
        return json.loads(t)
    except Exception:
        pass
    dec = json.JSONDecoder()
    for i, ch in enumerate(t):
        if ch in "{[":
            try:
                obj, _ = dec.raw_decode(t[i:])
                return obj
            except Exception:
                continue
    return None


def _run_cli(prompt: str, timeout: int) -> str:
    exe = _cli_path()
    if not exe:
        raise RuntimeError("LLM_CLI_BIN not found on PATH")
    model = os.environ["LLM_MODEL"]
    cmd = [exe, "run", "--format", "json", "-m", model, prompt]
    use_shell = exe.lower().endswith((".cmd", ".bat"))
    if use_shell:                                                    # .cmd shims cannot take raw newlines/quotes safely
        cmd = f'"{exe}" run --format json -m "{model}" "{prompt.replace(chr(34), chr(39)).replace(chr(10), " ")}"'
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, cwd=tempfile.gettempdir(), shell=use_shell, stdin=subprocess.DEVNULL)
    last = ""
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("type") == "text":
            txt = ((ev.get("part") or {}).get("text")) or ev.get("text") or ""
            if txt.strip():
                last = txt
    if not last:
        raise RuntimeError(f"local CLI returned no text (exit {proc.returncode})")
    return last


def _run_openai(prompt: str, system: str, timeout: int) -> str:
    base = os.environ["LLM_BASE_URL"].rstrip("/")
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    body = {"model": os.environ["LLM_MODEL"], "messages": msgs, "temperature": 0.3}
    if os.getenv("LLM_JSON_MODE") == "1":
        body["response_format"] = {"type": "json_object"}
    r = httpx.post(base + "/chat/completions", json=body, timeout=timeout,
                   headers={"Authorization": "Bearer " + os.environ["LLM_API_KEY"]})
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


def chat_json(prompt: str, system: str = "", timeout: int = 150, tag: str = "llm.chat", use_cache: bool = True) -> Any | None:
    """Ask the model for JSON. None when disabled, failing, or the reply is not parseable JSON."""
    if provider() == "socket" and tag not in {"llm.parse_request", "llm.audit_parse"}:
        return None
    if not llm_ready():
        return None
    now = time.time()
    if now < _state["disabled_until"]:
        return None
    full = (system + "\n\n" if system else "") + prompt + "\n\n只输出一个可被解析的 JSON，不要任何解释，不要使用任何工具，不要读写文件。"
    h = hashlib.sha1((provider() + os.getenv("LLM_MODEL", "") + full).encode("utf-8")).hexdigest()
    cache_file = CACHE_DIR / f"{h}.json"
    t0 = time.time()
    if use_cache and cache_file.exists():
        try:
            obj = json.loads(cache_file.read_text(encoding="utf-8"))
            store.log_call(tag, f"model={os.getenv('LLM_MODEL')} prompt={len(prompt)}字", True, (time.time() - t0) * 1000, True)
            return obj
        except Exception:
            pass
    err = ""
    obj = None
    with _sem:
        for attempt in range(1 if provider() == "socket" else 2):
            try:
                if provider() == "socket":
                    import socket
                    with socket.socket(socket.AF_UNIX) as sock:
                        sock.settimeout(65)
                        sock.connect("/run/tripilot-parse/parse.sock")
                        sock.sendall(json.dumps({"tag":tag,"prompt":full},ensure_ascii=False).encode()+b"\n")
                        raw = json.loads(sock.makefile("rb").readline(64000))
                else:
                    raw = _run_cli(full, timeout) if provider() == "cli" else _run_openai(full if not system else prompt + "\n\n只输出一个可被解析的 JSON，不要任何解释。", system, timeout)
                obj = extract_json(raw)
                if obj is not None:
                    break
                err = "reply is not valid JSON"
            except Exception as e:
                err = f"{type(e).__name__}: {e}"[:200]
                if isinstance(e, subprocess.TimeoutExpired):
                    break
    ok = obj is not None
    store.log_call(tag, f"model={os.getenv('LLM_MODEL')} prompt={len(prompt)}字", ok, (time.time() - t0) * 1000, False,
                   **({} if ok else {"error": err}))
    if ok:
        _state["fails"] = 0
        if use_cache:
            try:
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
        return obj
    _state["fails"] += 1
    _state["last_error"] = err
    if _state["fails"] >= 2:
        _state["disabled_until"] = time.time() + 90
    return None
