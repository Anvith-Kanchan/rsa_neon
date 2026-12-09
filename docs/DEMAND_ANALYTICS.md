# Demand Analytics

The Demand Analytics workspace has two explicit datasets:

- **Live operations:** read-only aggregates over real PostgreSQL dispatch records. PostgreSQL is authoritative.
- **Synthetic demo:** 180 days of deterministic generated aggregates in dedicated `analytics_demo_*` tables. These rows never enter customer requests, dispatch queues, incident search, or live operational metrics. Every demo response is labelled synthetic.

Redis is an optional short-lived cache for aggregate API responses. Cache keys use a generation counter and are invalidated after request lifecycle writes. Cache misses, Redis errors, or Redis outages fall back to PostgreSQL; Redis is never authoritative.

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

## Historical partner utilisation

Live historical utilisation is unavailable until assignment intervals are recorded by the production dispatch workflow. The synthetic dashboard uses generated daily average utilisation snapshots and labels them as synthetic; these values must not be interpreted as evidence of real fleet performance. Current occupancy continues to come from live active request records.

## Synthetic dataset

The deterministic generator creates 180 days across four Bengaluru pincodes, four service categories, and three partner profiles (2,880 demand rows plus 540 partner-day snapshots). It includes weekday effects, slow seasonal variation, completion/cancellation splits, response/completion duration estimates, and utilisation variation. Seeding is idempotent and fills only missing days.

## Forecast methodology and limits

The initial baseline uses 28 complete daily buckets per pincode/service series. It reports the historical daily mean and a 95% normal-approximation interval using population standard deviation, scaled to the requested horizon. A series is withheld unless it has at least 14 daily observations and 10 requests. Negative lower bounds are clamped to zero.

This is a transparent baseline, not a causal model, machine-learning prediction, or guarantee. Sparse histories return an explicit insufficient-data status. Weather, seasonality, public holidays, partner shift schedules and external demand drivers are not modelled.

## Time handling

Database timestamps are timezone-aware. Daily/weekly grouping follows the PostgreSQL session timezone; the default Compose database uses UTC. Date filters are inclusive at the calendar-date level. Keep database and operational reporting time zones aligned before comparing dashboards across deployments.
