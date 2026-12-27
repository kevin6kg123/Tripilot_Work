"""Use AMap's public Streamable HTTP service for an explicit weather query."""
import json
import os
import re
import time
from functools import lru_cache
import httpx
from fastapi import APIRouter, HTTPException

router = APIRouter()

@lru_cache(maxsize=128)
def forecast(city, hour):
    key = os.environ["AMAP_WEB_KEY"]
    url = "https://mcp.amap.com/mcp"
    with httpx.Client(timeout=10, headers={"Accept":"application/json, text/event-stream"}) as client:
        def rpc(index, method, params):
            msg = {"jsonrpc":"2.0","method":method,"params":params}
            if index:
                msg["id"] = index
            response = client.post(url, params={"key":key}, json=msg)
            response.raise_for_status()
            if sid := response.headers.get("mcp-session-id"):
                client.headers["Mcp-Session-Id"] = sid
            if not index:
                return
            raw = response.text
            if "text/event-stream" in response.headers.get("content-type",""):
                raw = next(line[5:] for line in response.text.splitlines() if line.startswith("data:"))
            return json.loads(raw)["result"]

        rpc(1,"initialize",{"protocolVersion":"2025-03-26","capabilities":{},
                            "clientInfo":{"name":"Tripilot","version":"2.0"}})
        rpc(None,"notifications/initialized",{})
        result = rpc(2,"tools/call",{"name":"maps_weather","arguments":{"city":city}})
        data = json.loads(result["content"][0]["text"])
        fields = ["date","dayweather","nightweather","daytemp","nighttemp"]
        return {"city":data["city"],"forecasts":[{k:row[k] for k in fields} for row in data["forecasts"][:4]]}

@router.get("/api/weather")
def weather(city: str):
    if not re.fullmatch(r"[一-龥]{2,12}",city):
        raise HTTPException(400,"请输入中文城市名")
    try:
        return forecast(city,int(time.time()//3600))
    except Exception:
        raise HTTPException(503,"高德天气暂不可用，请稍后再试") from None
