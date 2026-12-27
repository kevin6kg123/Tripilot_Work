"""Public read-only travel tools, isolated from visitor data and paid APIs."""
import json
from pathlib import Path
from typing import Literal
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field

BASE = "https://www.geolearn.help/Tripilot/"
CASES = Path(__file__).resolve().parents[2] / "examples"
Case = Literal["demo-guangzhou-1day","demo-gz-sz-2day","demo-audit"]
app = FastMCP("Tripilot", host="127.0.0.1", port=8766,
    stateless_http=True, json_response=True, max_request_body_size=32768,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:8766","geolearn.help","www.geolearn.help"],
        allowed_origins=["https://geolearn.help","https://www.geolearn.help"]))

@app.tool()
def trip_examples() -> list[dict]:
    """列出可交互的高德路网历史行程，返回网页入口。"""
    return [{"id":f.stem,"title":json.loads(f.read_text(encoding="utf-8"))["title"],
             "url":BASE+"app/#/trip/"+f.stem} for f in sorted(CASES.glob("demo-*.json"))]

@app.tool()
def trip_itinerary(case: Case) -> dict:
    """读取历史行程的时间表、真实规划指标与交互入口，不代表今天的班次。"""
    p=json.loads((CASES/(case+".json")).read_text(encoding="utf-8"))
    return {"title":p["title"],"metrics":p["metrics"],"days":[[
        {"name":p["places"].get(str(i.get("place_id")),{}).get("name") or i.get("name") or i["kind"],
         "start":i["start"],"end":i["end"]} for i in day["items"]] for day in p["days"]],
         "url":BASE+"app/#/trip/"+case}

@app.tool()
def check_return(arrival: str, deadline: str, extra_minutes: int=Field(default=0,ge=0,le=1440)) -> dict:
    """同一天预计到达、最晚到达，均为 HH:MM。试算延长停留的影响，未重查交通。"""
    from datetime import datetime
    def minutes(t):
        v=datetime.strptime(t,"%H:%M")
        return v.hour*60+v.minute
    left=minutes(deadline)-minutes(arrival)-extra_minutes
    return {"slack_minutes":left,"status":"超时" if left<0 else "余量紧张" if left<20 else "有余量",
            "estimate_only":True,"planner":BASE+"app/"}

if __name__=="__main__":
    app.run(transport="streamable-http")
