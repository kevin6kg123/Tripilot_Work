"""ICS export of a TripPlan."""
from datetime import datetime


def _ics_time(s: str) -> str:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M").strftime("%Y%m%dT%H%M00")


def export_ics(plan: dict, out_path: str) -> str:
    places = plan.get("places", {})
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Tripilot//CN", "CALSCALE:GREGORIAN",
             "X-WR-TIMEZONE:Asia/Shanghai"]
    for day in plan.get("days", []):
        for it in day.get("items", []):
            if it.get("status") == "skipped" or not it.get("start") or not it.get("end"):
                continue
            p = places.get(it.get("place_id") or "", {})
            name = p.get("name") or it.get("kind", "")
            lines += ["BEGIN:VEVENT", f"UID:{plan.get('trip_id')}-{it.get('id')}@tripilot",
                      f"DTSTART;TZID=Asia/Shanghai:{_ics_time(it['start'])}",
                      f"DTEND;TZID=Asia/Shanghai:{_ics_time(it['end'])}",
                      f"SUMMARY:{name}", f"LOCATION:{p.get('address','')}",
                      "BEGIN:VALARM", "TRIGGER:-PT15M", "ACTION:DISPLAY", f"DESCRIPTION:{name}", "END:VALARM",
                      "END:VEVENT"]
    lines.append("END:VCALENDAR")
    with open(out_path, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("\n".join(lines) + "\n")
    return out_path
