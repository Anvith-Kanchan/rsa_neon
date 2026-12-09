from __future__ import annotations

from datetime import date, datetime, timezone
from statistics import mean, pstdev
from typing import Any

from sqlalchemy import text

from app.database import Database


def build_daily_forecast(rows: list[dict[str, Any]], *, horizon_days: int = 7) -> dict[str, Any]:
    """Build a transparent moving-average baseline from complete daily observations."""
    values = [max(0, int(row.get("request_count", 0))) for row in rows]
    if len(values) < 14 or sum(values) < 10:
        return {
            "status": "insufficient_data",
            "message": "Insufficient historical data for a reliable forecast.",
            "observations": len(values),
            "total_requests": sum(values),
            "horizon_days": horizon_days,
        }
    daily_mean = mean(values)
    daily_stddev = pstdev(values)
    lower = max(0.0, daily_mean - 1.96 * daily_stddev)
    upper = daily_mean + 1.96 * daily_stddev
    return {
        "status": "forecast",
        "method": "28-day historical daily mean with a 95% normal-approximation interval",
        "observations": len(values),
        "total_requests": sum(values),
        "daily_expected": round(daily_mean, 2),
        "daily_interval_95": [round(lower, 2), round(upper, 2)],
        "horizon_days": horizon_days,
        "horizon_expected": round(daily_mean * horizon_days, 2),
        "horizon_interval_95": [
            round(lower * horizon_days, 2),
            round(upper * horizon_days, 2),
        ],
        "caveat": "A statistical baseline, not a causal model or a guarantee of demand.",
    }


class AnalyticsService:
    """Read-only operational analytics sourced from PostgreSQL; Redis is never authoritative."""

    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _filter_params(
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        pincode: str | None = None,
        issue_type: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        # The SQL predicate is constant. Optional filters are values, never SQL fragments.
        return {
            "date_from": date_from or None,
            "date_to": date_to or None,
            "pincode": pincode or None,
            "issue_type": issue_type or None,
            "status": status or None,
        }

    def overview(self) -> dict[str, Any]:
        query = text(
            """
            SELECT
              COUNT(*) FILTER (WHERE r.created_at >= date_trunc('day', CURRENT_TIMESTAMP)) AS requests_today,
              COUNT(*) FILTER (WHERE r.created_at >= date_trunc('week', CURRENT_TIMESTAMP)) AS requests_this_week,
              COUNT(*) FILTER (WHERE r.status = 'COMPLETED') AS completed_requests,
              COUNT(*) FILTER (WHERE r.status IN ('OPEN', 'ASSIGNED', 'EN_ROUTE', 'ARRIVED')) AS open_requests,
              AVG(EXTRACT(EPOCH FROM (completed.completed_at - r.created_at)))
                FILTER (WHERE completed.completed_at IS NOT NULL) AS avg_completion_seconds
            FROM assistance_requests r
            LEFT JOIN LATERAL (
              SELECT MIN(h.changed_at) AS completed_at
              FROM request_status_history h
              WHERE h.request_id = r.request_id AND h.new_status = 'COMPLETED'
            ) completed ON TRUE
            """
        )
        with self.db.read_connection() as conn:
            row = dict(conn.execute(query).mappings().one())
            peak = conn.execute(
                text(
                    """
                    SELECT pincode, COUNT(*) AS request_count
                    FROM assistance_requests
                    WHERE created_at >= date_trunc('week', CURRENT_TIMESTAMP)
                    GROUP BY pincode ORDER BY request_count DESC, pincode ASC LIMIT 1
                    """
                )
            ).mappings().first()
        avg_seconds = row["avg_completion_seconds"]
        return {
            "source": "postgresql",
            "as_of": datetime.now(timezone.utc).isoformat(),
            "requests_today": int(row["requests_today"] or 0),
            "requests_this_week": int(row["requests_this_week"] or 0),
            "completed_requests": int(row["completed_requests"] or 0),
            "open_requests": int(row["open_requests"] or 0),
            "average_completion_seconds": round(float(avg_seconds), 2) if avg_seconds is not None else None,
            "peak_demand_pincode": (
                {"pincode": peak["pincode"], "request_count": int(peak["request_count"])}
                if peak else None
            ),
        }

    def demand_trends(
        self, *, granularity: str = "daily", date_from: str | None = None,
        date_to: str | None = None, pincode: str | None = None,
        issue_type: str | None = None, status: str | None = None,
    ) -> dict[str, Any]:
        if granularity not in {"daily", "weekly"}:
            raise ValueError("granularity must be daily or weekly")
        params = self._filter_params(
            date_from=date_from, date_to=date_to, pincode=pincode,
            issue_type=issue_type, status=status,
        )
        params["bucket"] = "day" if granularity == "daily" else "week"
        query = text(
            """
            SELECT date_trunc(:bucket, r.created_at) AS period,
                   COUNT(*) AS request_count,
                   COUNT(*) FILTER (WHERE r.status = 'COMPLETED') AS completed,
                   COUNT(*) FILTER (WHERE r.status = 'CANCELLED') AS cancelled,
                   COUNT(*) FILTER (WHERE r.status IN ('OPEN','ASSIGNED','EN_ROUTE','ARRIVED')) AS active
            FROM assistance_requests r
            WHERE (CAST(:date_from AS date) IS NULL OR r.created_at >= CAST(:date_from AS date))
              AND (CAST(:date_to AS date) IS NULL OR r.created_at < CAST(:date_to AS date) + INTERVAL '1 day')
              AND (CAST(:pincode AS varchar(6)) IS NULL OR r.pincode = :pincode)
              AND (CAST(:issue_type AS text) IS NULL OR r.issue_type = :issue_type)
              AND (CAST(:status AS text) IS NULL OR r.status = :status)
            GROUP BY period ORDER BY period ASC
            """
        )
        with self.db.read_connection() as conn:
            rows = conn.execute(query, params).mappings().all()
        return {
            "source": "postgresql",
            "granularity": granularity,
            "count": len(rows),
            "items": [
                {
                    "period": row["period"].astimezone(timezone.utc).isoformat(),
                    "request_count": int(row["request_count"]),
                    "completed": int(row["completed"]),
                    "cancelled": int(row["cancelled"]),
                    "active": int(row["active"]),
                }
                for row in rows
            ],
        }

    def demand_pincodes(
        self, *, limit: int = 20, date_from: str | None = None,
        date_to: str | None = None, pincode: str | None = None,
        issue_type: str | None = None, status: str | None = None,
    ) -> dict[str, Any]:
        params = self._filter_params(
            date_from=date_from, date_to=date_to, pincode=pincode,
            issue_type=issue_type, status=status,
        )
        params["limit"] = min(100, max(1, limit))
        query = text(
            """
            SELECT r.pincode, COUNT(*) AS request_count,
              COUNT(*) FILTER (WHERE r.status = 'COMPLETED') AS completed,
              COUNT(*) FILTER (WHERE r.status = 'CANCELLED') AS cancelled,
              COUNT(*) FILTER (WHERE r.status IN ('OPEN','ASSIGNED','EN_ROUTE','ARRIVED')) AS open,
              COUNT(*) FILTER (WHERE r.issue_type = 'Battery') AS battery,
              COUNT(*) FILTER (WHERE r.issue_type = 'Tyre') AS tyre,
              COUNT(*) FILTER (WHERE r.issue_type = 'Towing') AS towing,
              COUNT(*) FILTER (WHERE r.issue_type = 'Lockout') AS lockout,
              AVG(EXTRACT(EPOCH FROM (assigned.first_assigned_at - r.created_at)))
                FILTER (WHERE assigned.first_assigned_at IS NOT NULL) AS avg_response_seconds
            FROM assistance_requests r
            LEFT JOIN LATERAL (
              SELECT MIN(h.changed_at) AS first_assigned_at
              FROM request_status_history h
              WHERE h.request_id = r.request_id AND h.new_status = 'ASSIGNED'
            ) assigned ON TRUE
            WHERE (CAST(:date_from AS date) IS NULL OR r.created_at >= CAST(:date_from AS date))
              AND (CAST(:date_to AS date) IS NULL OR r.created_at < CAST(:date_to AS date) + INTERVAL '1 day')
              AND (CAST(:pincode AS varchar(6)) IS NULL OR r.pincode = :pincode)
              AND (CAST(:issue_type AS text) IS NULL OR r.issue_type = :issue_type)
              AND (CAST(:status AS text) IS NULL OR r.status = :status)
            GROUP BY r.pincode ORDER BY request_count DESC, r.pincode ASC LIMIT :limit
            """
        )
        with self.db.read_connection() as conn:
            rows = conn.execute(query, params).mappings().all()
        return {
            "source": "postgresql",
            "count": len(rows),
            "items": [
                {
                    "pincode": row["pincode"],
                    "request_count": int(row["request_count"]),
                    "completed": int(row["completed"]),
                    "cancelled": int(row["cancelled"]),
                    "open": int(row["open"]),
                    "issue_breakdown": {
                        "Battery": int(row["battery"]), "Tyre": int(row["tyre"]),
                        "Towing": int(row["towing"]), "Lockout": int(row["lockout"]),
                    },
                    "average_response_seconds": (
                        round(float(row["avg_response_seconds"]), 2)
                        if row["avg_response_seconds"] is not None else None
                    ),
                }
                for row in rows
            ],
        }

    def demand_issues(
        self, *, date_from: str | None = None, date_to: str | None = None,
        pincode: str | None = None, issue_type: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        params = self._filter_params(
            date_from=date_from, date_to=date_to, pincode=pincode,
            issue_type=issue_type, status=status,
        )
        query = text(
            """
            SELECT r.issue_type, COUNT(*) AS request_count,
              COUNT(*) FILTER (WHERE r.status = 'COMPLETED') AS completed,
              COUNT(*) FILTER (WHERE r.status = 'CANCELLED') AS cancelled,
              AVG(EXTRACT(EPOCH FROM (completed.completed_at - r.created_at)))
                FILTER (WHERE completed.completed_at IS NOT NULL) AS avg_completion_seconds
            FROM assistance_requests r
            LEFT JOIN LATERAL (
              SELECT MIN(h.changed_at) AS completed_at FROM request_status_history h
              WHERE h.request_id = r.request_id AND h.new_status = 'COMPLETED'
            ) completed ON TRUE
            WHERE (CAST(:date_from AS date) IS NULL OR r.created_at >= CAST(:date_from AS date))
              AND (CAST(:date_to AS date) IS NULL OR r.created_at < CAST(:date_to AS date) + INTERVAL '1 day')
              AND (CAST(:pincode AS varchar(6)) IS NULL OR r.pincode = :pincode)
              AND (CAST(:issue_type AS text) IS NULL OR r.issue_type = :issue_type)
              AND (CAST(:status AS text) IS NULL OR r.status = :status)
            GROUP BY r.issue_type ORDER BY request_count DESC, r.issue_type ASC
            """
        )
        with self.db.read_connection() as conn:
            rows = conn.execute(query, params).mappings().all()
        return {
            "source": "postgresql",
            "count": len(rows),
            "items": [
                {
                    "issue_type": row["issue_type"],
                    "request_count": int(row["request_count"]),
                    "completed": int(row["completed"]),
                    "cancelled": int(row["cancelled"]),
                    "average_completion_seconds": (
                        round(float(row["avg_completion_seconds"]), 2)
                        if row["avg_completion_seconds"] is not None else None
                    ),
                }
                for row in rows
            ],
        }

    def partner_workload(self) -> dict[str, Any]:
        query = text(
            """
            SELECT sp.partner_id, sp.name, sp.status, sp.capacity,
              COUNT(r.request_id) AS attributed_requests,
              COUNT(r.request_id) FILTER (WHERE r.status = 'COMPLETED') AS completed_requests,
              COUNT(r.request_id) FILTER (WHERE r.status IN ('ASSIGNED','EN_ROUTE','ARRIVED')) AS active_assignments,
              COALESCE((SELECT ARRAY_AGG(pp.pincode ORDER BY pp.pincode)
                        FROM partner_pincodes pp WHERE pp.partner_id = sp.partner_id), ARRAY[]::varchar[]) AS pincodes,
              COALESCE((SELECT ARRAY_AGG(ps.service_type ORDER BY ps.service_type)
                        FROM partner_services ps WHERE ps.partner_id = sp.partner_id), ARRAY[]::text[]) AS services
            FROM service_partners sp
            LEFT JOIN assistance_requests r ON r.assigned_partner_id = sp.partner_id
            GROUP BY sp.partner_id, sp.name, sp.status, sp.capacity
            ORDER BY sp.partner_id
            """
        )
        with self.db.read_connection() as conn:
            rows = conn.execute(query).mappings().all()
        items = []
        for row in rows:
            capacity = int(row["capacity"])
            active = int(row["active_assignments"])
            items.append({
                "partner_id": row["partner_id"],
                "name": row["name"],
                "status": row["status"],
                "capacity": capacity,
                "active_assignments": active,
                "available_capacity": max(0, capacity - active) if row["status"] == "ACTIVE" else 0,
                "current_utilisation_percent": round(min(100, active / capacity * 100), 1) if capacity else 0,
                "attributed_request_records": int(row["attributed_requests"]),
                "completed_request_records": int(row["completed_requests"]),
                "supported_pincodes": list(row["pincodes"] or []),
                "supported_services": list(row["services"] or []),
                "historical_utilisation": None,
                "historical_utilisation_note": "Not derivable from the current assignment schema; this is current occupancy, not historical utilisation.",
            })
        return {"source": "postgresql", "count": len(items), "items": items}

    def coverage_mismatch(self) -> dict[str, Any]:
        """Compare 28-day pincode/service demand with currently eligible partner capacity."""
        query = text(
            """
            WITH demand AS (
              SELECT pincode, issue_type, COUNT(*) AS requests_28d
              FROM assistance_requests
              WHERE created_at >= CURRENT_TIMESTAMP - INTERVAL '28 days'
              GROUP BY pincode, issue_type
            ), partner_load AS (
              SELECT assigned_partner_id AS partner_id, COUNT(*) AS active_assignments
              FROM assistance_requests
              WHERE status IN ('ASSIGNED', 'EN_ROUTE', 'ARRIVED')
                AND assigned_partner_id IS NOT NULL
              GROUP BY assigned_partner_id
            ), coverage AS (
              SELECT pp.pincode, ps.service_type AS issue_type,
                COUNT(*) FILTER (
                  WHERE sp.status = 'ACTIVE'
                    AND sp.capacity > COALESCE(pl.active_assignments, 0)
                ) AS eligible_partner_count,
                COUNT(*) FILTER (WHERE sp.status = 'ACTIVE') AS active_covering_partners
              FROM service_partners sp
              JOIN partner_pincodes pp ON pp.partner_id = sp.partner_id
              JOIN partner_services ps ON ps.partner_id = sp.partner_id
              LEFT JOIN partner_load pl ON pl.partner_id = sp.partner_id
              GROUP BY pp.pincode, ps.service_type
            )
            SELECT d.pincode, d.issue_type, d.requests_28d,
              COALESCE(c.eligible_partner_count, 0) AS eligible_partner_count,
              COALESCE(c.active_covering_partners, 0) AS active_covering_partners
            FROM demand d
            LEFT JOIN coverage c ON c.pincode = d.pincode AND c.issue_type = d.issue_type
            ORDER BY d.requests_28d DESC, d.pincode, d.issue_type
            """
        )
        with self.db.read_connection() as conn:
            rows = conn.execute(query).mappings().all()
        items = []
        for row in rows:
            eligible = int(row["eligible_partner_count"])
            items.append({
                "pincode": row["pincode"],
                "issue_type": row["issue_type"],
                "requests_last_28_days": int(row["requests_28d"]),
                "eligible_partner_count": eligible,
                "active_covering_partners": int(row["active_covering_partners"]),
                "coverage_status": "uncovered" if eligible == 0 else ("constrained" if eligible == 1 else "multiple_eligible_partners"),
                "basis": "Current partner status, service/pincode coverage and authoritative active-assignment capacity compared with PostgreSQL request history.",
            })
        return {"source": "postgresql", "window_days": 28, "count": len(items), "items": items}

    def forecast(
        self, *, date_to: str | None = None, horizon_days: int = 7,
    ) -> dict[str, Any]:
        if not 1 <= horizon_days <= 28:
            raise ValueError("horizon_days must be between 1 and 28")
        params: dict[str, Any] = {"date_to": date_to}
        query = text(
            """
            WITH params AS (
              SELECT COALESCE(CAST(:date_to AS date), CURRENT_DATE)::date AS end_day
            ), days AS (
              SELECT generate_series((p.end_day - INTERVAL '28 days')::date,
                                     (p.end_day - INTERVAL '1 day')::date,
                                     INTERVAL '1 day')::date AS day
              FROM params p
            ), dimensions AS (
              SELECT DISTINCT r.pincode, r.issue_type
              FROM assistance_requests r CROSS JOIN params p
              WHERE r.created_at >= (p.end_day - INTERVAL '28 days')
                AND r.created_at < p.end_day + INTERVAL '1 day'
            ), actuals AS (
              SELECT r.created_at::date AS day, r.pincode, r.issue_type, COUNT(*) AS request_count
              FROM assistance_requests r CROSS JOIN params p
              WHERE r.created_at >= (p.end_day - INTERVAL '28 days')
                AND r.created_at < p.end_day + INTERVAL '1 day'
              GROUP BY r.created_at::date, r.pincode, r.issue_type
            ), grid AS (
              SELECT days.day, dimensions.pincode, dimensions.issue_type,
                     COALESCE(actuals.request_count, 0) AS request_count
              FROM days CROSS JOIN dimensions
              LEFT JOIN actuals ON actuals.day = days.day
                AND actuals.pincode = dimensions.pincode
                AND actuals.issue_type = dimensions.issue_type
            )
            SELECT pincode, issue_type,
                   ARRAY_AGG(request_count ORDER BY day) AS daily_counts,
                   SUM(request_count) AS total_requests
            FROM grid GROUP BY pincode, issue_type
            ORDER BY total_requests DESC, pincode, issue_type
            """
        )
        with self.db.read_connection() as conn:
            rows = conn.execute(query, params).mappings().all()
        items = []
        for row in rows:
            counts = [int(value) for value in row["daily_counts"]]
            baseline = build_daily_forecast(
                [{"request_count": value} for value in counts], horizon_days=horizon_days
            )
            items.append({
                "pincode": row["pincode"],
                "issue_type": row["issue_type"],
                **baseline,
            })
        reliable = sum(1 for item in items if item["status"] == "forecast")
        return {
            "source": "postgresql",
            "window_days": 28,
            "horizon_days": horizon_days,
            "method": "Per-pincode and issue-type 28-day moving-average baseline",
            "reliable_series": reliable,
            "items": items,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
