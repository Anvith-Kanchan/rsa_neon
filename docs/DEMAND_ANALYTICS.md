# Demand Analytics

The Demand Analytics workspace is a read-only operational view backed by PostgreSQL. PostgreSQL remains the durable source of truth; Redis counters are not used to produce historical figures.

## Endpoints

- `GET /api/v1/analytics/overview`
- `GET /api/v1/analytics/demand/trends?granularity=daily|weekly`
- `GET /api/v1/analytics/demand/pincodes?date_from=YYYY-MM-DD&date_to=YYYY-MM-DD`
- `GET /api/v1/analytics/demand/issues`
- `GET /api/v1/analytics/partners/workload`
- `GET /api/v1/analytics/coverage`
- `GET /api/v1/analytics/forecast?horizon_days=7&date_to=YYYY-MM-DD`

All endpoints require an admin or dispatcher Bearer token. Query filters are validated and date ranges are bounded to 367 calendar days.

## Metric definitions

- Requests today/week use the database's current date/week boundaries.
- Completed and open requests use persisted request status. Cancelled requests are never counted as completed.
- Average completion duration is measured from request creation to the first `COMPLETED` audit transition.
- Average response duration is measured from creation to the first `ASSIGNED` audit transition.
- Partner current utilisation is active assignments divided by configured capacity, capped at 100%. It is current occupancy, not historical utilisation.
- Attributed/completed partner records use the currently stored `assigned_partner_id`; reassignment history is not a complete historical assignment ledger.

## Coverage comparison

The 28-day demand/coverage comparison groups historical requests by pincode and service type. Current eligible partner count requires an active partner, matching pincode and service coverage, and free capacity based on authoritative active request records. It is a snapshot, not an assignment guarantee; the transactional assignment endpoint remains authoritative.

## Forecast methodology and limits

The initial baseline uses 28 complete daily buckets per pincode/service series. It reports the historical daily mean and a 95% normal-approximation interval using population standard deviation, scaled to the requested horizon. A series is withheld unless it has at least 14 daily observations and 10 requests. Negative lower bounds are clamped to zero.

This is a transparent baseline, not a causal model, machine-learning prediction, or guarantee. Sparse histories return an explicit insufficient-data status. Weather, seasonality, public holidays, partner shift schedules and external demand drivers are not modelled.

## Time handling

Database timestamps are timezone-aware. Daily/weekly grouping follows the PostgreSQL session timezone; the default Compose database uses UTC. Date filters are inclusive at the calendar-date level. Keep database and operational reporting time zones aligned before comparing dashboards across deployments.
