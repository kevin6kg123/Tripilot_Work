"""Entry point: python -m backend.app.main  ->  http://127.0.0.1:8765"""
from __future__ import annotations

import os
import sys

from . import store

store.load_env()


def main() -> None:
    import uvicorn
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    host = os.getenv("TRIPILOT_HOST", "127.0.0.1")
    port = int(os.getenv("TRIPILOT_PORT", "8765"))
    uvicorn.run("backend.app.api:app", host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
