from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import text

from app.database import Database
from app.seed import ensure_demo_analytics_data
from app.services.analytics_service import build_daily_forecast


class DemoAnalyticsService:
    """Read-only dashboard aggregates over an isolated, synthetic dataset."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def dashboard(self) -> dict[str, Any]:
        # Keep the rolling 180-day sample current after midnight without reseeding existing dates.
        ensure_demo_analytics_data(self.db)
        today = date.today()
        start, recent_start, forecast_start = today - timedelta(days=179), today - timedelta(days=27), today - timedelta(days=28)
        with self.db.read_connection() as conn:
            rows = conn.execute(text("""
                SELECT day,pincode,issue_type,request_count,completed,cancelled,active,
                       average_response_seconds,average_completion_seconds
                FROM analytics_demo_daily WHERE day BETWEEN :start AND :today ORDER BY day,pincode,issue_type
            """), {"start": start, "today": today}).mappings().all()
            partner_days = conn.execute(text("""
                SELECT day,partner_id,utilisation_percent FROM analytics_demo_partner_daily
                WHERE day BETWEEN :start AND :today ORDER BY day,partner_id
            """), {"start": recent_start, "today": today}).mappings().all()
            partners_db = conn.execute(text("""
                SELECT sp.partner_id,sp.name,sp.status,sp.capacity,
                       COUNT(r.request_id) FILTER (WHERE r.status IN ('ASSIGNED','EN_ROUTE','ARRIVED')) AS active,
                       COUNT(r.request_id) AS attributed,
                       COALESCE((SELECT ARRAY_AGG(p.pincode ORDER BY p.pincode) FROM partner_pincodes p WHERE p.partner_id=sp.partner_id),ARRAY[]::varchar[]) AS pincodes,
                       COALESCE((SELECT ARRAY_AGG(s.service_type ORDER BY s.service_type) FROM partner_services s WHERE s.partner_id=sp.partner_id),ARRAY[]::text[]) AS services
                FROM service_partners sp LEFT JOIN assistance_requests r ON r.assigned_partner_id=sp.partner_id
                GROUP BY sp.partner_id,sp.name,sp.status,sp.capacity ORDER BY sp.partner_id
            """)).mappings().all()
            eligible_rows = conn.execute(text("""
                SELECT pp.pincode,ps.service_type,
                       COUNT(*) FILTER (WHERE sp.status='ACTIVE' AND sp.capacity>COALESCE(load.active,0)) AS eligible,
                       COUNT(*) FILTER (WHERE sp.status='ACTIVE') AS covering
                FROM service_partners sp JOIN partner_pincodes pp ON pp.partner_id=sp.partner_id
                JOIN partner_services ps ON ps.partner_id=sp.partner_id
                LEFT JOIN (SELECT assigned_partner_id,COUNT(*) AS active FROM assistance_requests
                           WHERE status IN ('ASSIGNED','EN_ROUTE','ARRIVED') GROUP BY assigned_partner_id) load
                  ON load.assigned_partner_id=sp.partner_id
                GROUP BY pp.pincode,ps.service_type
            """)).mappings().all()

        recent = [r for r in rows if recent_start <= r["day"] <= today]
        current = [r for r in rows if r["day"] == today]
        week_start = today - timedelta(days=today.weekday())
        week = [r for r in rows if week_start <= r["day"] <= today]
        totals: dict[date, dict[str, int]] = {}
        issues: dict[str, dict[str, float]] = {}
        pins: dict[str, dict[str, Any]] = {}
        combos: dict[tuple[str,str], int] = {}
        series: dict[tuple[str,str], dict[date,int]] = {}
        for r in rows:
            daily = totals.setdefault(r["day"], {"request_count":0,"completed":0,"cancelled":0,"active":0})
            for k in daily: daily[k] += int(r[k])
        for r in recent:
            issue = issues.setdefault(r["issue_type"], {"request_count":0,"completed":0,"cancelled":0,"completion_sum":0.0})
            issue["request_count"] += int(r["request_count"]); issue["completed"] += int(r["completed"]); issue["cancelled"] += int(r["cancelled"])
            issue["completion_sum"] += float(r["average_completion_seconds"]) * int(r["completed"])
            pin = pins.setdefault(r["pincode"], {"request_count":0,"completed":0,"cancelled":0,"open":0,"response_sum":0.0,"breakdown":{"Battery":0,"Tyre":0,"Towing":0,"Lockout":0}})
            for k in ("request_count","completed","cancelled"): pin[k] += int(r[k])
            pin["open"] += int(r["active"]); pin["response_sum"] += float(r["average_response_seconds"]) * int(r["request_count"])
            pin["breakdown"][r["issue_type"]] += int(r["request_count"])
            key=(r["pincode"],r["issue_type"]); combos[key]=combos.get(key,0)+int(r["request_count"])
            if forecast_start <= r["day"] < today: series.setdefault(key,{})[r["day"]]=int(r["request_count"])
        trend_items=[{"period":datetime.combine(d,time.min,tzinfo=timezone.utc).isoformat(),**v} for d,v in sorted(totals.items())]
        issue_items=[{"issue_type":k,"request_count":int(v["request_count"]),"completed":int(v["completed"]),"cancelled":int(v["cancelled"]),
                      "average_completion_seconds":round(v["completion_sum"]/v["completed"],2) if v["completed"] else None}
                     for k,v in sorted(issues.items(),key=lambda x:(-x[1]["request_count"],x[0]))]
        pin_items=[{"pincode":k,"request_count":v["request_count"],"completed":v["completed"],"cancelled":v["cancelled"],"open":v["open"],
                    "issue_breakdown":v["breakdown"],"average_response_seconds":round(v["response_sum"]/v["request_count"],2) if v["request_count"] else None}
                   for k,v in sorted(pins.items(),key=lambda x:(-x[1]["request_count"],x[0]))]
        history: dict[str,list[float]]={}
        for r in partner_days: history.setdefault(r["partner_id"],[]).append(float(r["utilisation_percent"]))
        partner_items=[]
        for p in partners_db:
            cap=int(p["capacity"]); active=int(p["active"] or 0); samples=history.get(p["partner_id"],[])
            partner_items.append({"partner_id":p["partner_id"],"name":p["name"],"status":p["status"],"capacity":cap,
                "active_assignments":active,"available_capacity":max(0,cap-active) if p["status"]=="ACTIVE" else 0,
                "current_utilisation_percent":round(min(100,active/cap*100),1) if cap else 0,
                "attributed_request_records":int(p["attributed"] or 0),"supported_pincodes":list(p["pincodes"] or []),
                "supported_services":list(p["services"] or []),
                "historical_utilisation_percent":round(sum(samples)/len(samples),1) if samples else None,
                "historical_utilisation_window_days":len(samples),
                "historical_utilisation_basis":"Synthetic daily average utilisation snapshots; demonstration only."})
        eligible={(r["pincode"],r["service_type"]):(int(r["eligible"]),int(r["covering"])) for r in eligible_rows}
        coverage=[]
        for (pin,issue),count in sorted(combos.items(),key=lambda x:(-x[1],x[0])):
            e,c=eligible.get((pin,issue),(0,0))
            coverage.append({"pincode":pin,"issue_type":issue,"requests_last_28_days":count,"eligible_partner_count":e,
                "active_covering_partners":c,"coverage_status":"uncovered" if e==0 else ("constrained" if e==1 else "multiple_eligible_partners"),
                "basis":"Synthetic 28-day demand compared with live partner coverage snapshot."})
        forecast=[]
        for (pin,issue),values in sorted(series.items()):
            counts=[{"request_count":values.get(forecast_start+timedelta(days=i),0)} for i in range(28)]
            forecast.append({"pincode":pin,"issue_type":issue,**build_daily_forecast(counts,horizon_days=7)})
        response_n=sum(int(r["request_count"]) for r in recent); completed_n=sum(int(r["completed"]) for r in recent)
        avg_response=sum(float(r["average_response_seconds"])*int(r["request_count"]) for r in recent)/response_n if response_n else None
        avg_completion=sum(float(r["average_completion_seconds"])*int(r["completed"]) for r in recent)/completed_n if completed_n else None
        peak=max(((k,v["request_count"]) for k,v in pins.items()),key=lambda x:(x[1],x[0]),default=None)
        now=datetime.now(timezone.utc).isoformat()
        return {"source":"synthetic_demo","data_label":"SYNTHETIC DEMONSTRATION DATA — not live customer or dispatch records",
            "window_days":180,"generated_at":now,
            "overview":{"source":"synthetic_demo","as_of":now,"requests_today":sum(int(r["request_count"]) for r in current),
                "requests_this_week":sum(int(r["request_count"]) for r in week),
                "completed_requests":sum(int(r["completed"]) for r in rows),"open_requests":sum(int(r["active"]) for r in current),
                "average_response_seconds":round(avg_response,2) if avg_response is not None else None,
                "average_completion_seconds":round(avg_completion,2) if avg_completion is not None else None,
                "peak_demand_pincode":{"pincode":peak[0],"request_count":peak[1]} if peak else None},
            "trends":{"source":"synthetic_demo","granularity":"daily","count":len(trend_items),"items":trend_items},
            "issues":{"source":"synthetic_demo","count":len(issue_items),"items":issue_items},
            "pincodes":{"source":"synthetic_demo","count":len(pin_items),"items":pin_items},
            "partners":{"source":"synthetic_demo","count":len(partner_items),"items":partner_items},
            "coverage":{"source":"synthetic_demo","window_days":28,"count":len(coverage),"items":coverage},
            "forecast":{"source":"synthetic_demo","window_days":28,"horizon_days":7,
                "method":"Per-pincode and issue-type 28-day moving-average baseline over synthetic daily observations",
                "reliable_series":sum(x["status"]=="forecast" for x in forecast),"items":forecast,"generated_at":now}}
