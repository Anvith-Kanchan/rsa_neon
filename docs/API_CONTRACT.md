# REST API Contract (`/api/v1`)

All API responses are JSON (`application/json`) and include `X-Request-ID`.

## Error Response Format
```json
{
  "error": {
    "code": "PARTNER_CAPACITY_EXCEEDED",
    "message": "Partner 'P-01' has no available capacity (1/1 active).",
    "details": {
      "partner_id": "P-01",
      "capacity": 1,
      "active_assignments": 1
    }
  },
  "request_id": "a1b2c3d4e5f6"
}
```

---

## Endpoints

### 1. Health Check
`GET /api/v1/health` → `200 OK`

### 2. List Policies
`GET /api/v1/policies` → `200 OK`

### 3. List Service Partners (with live capacity)
`GET /api/v1/partners` → `200 OK`

### 4. Submit Roadside Assistance Request
`POST /api/v1/requests`
- Optional Header: `Idempotency-Key: <unique-client-key>` (1–128 chars)
- Request Body:
```json
{
  "policy_id": "RSA-101",
  "vehicle_registration": "KA-01-AB-1234",
  "contact_name": "Aarav Sharma",
  "contact_phone": "+91-9876543210",
  "issue_type": "Battery",
  "pincode": "560102",
  "location_note": "Opposite HSR BDA Complex"
}
```
- Responses:
  - `201 Created`: New request accepted (`status: "OPEN"`).
  - `200 OK` + `X-Idempotent-Replay: true`: Exact replay for an existing `Idempotency-Key`.
  - `400 Bad Request`: Validation error (`VALIDATION_ERROR`).
  - `404 Not Found`: Policy does not exist (`POLICY_NOT_FOUND`).
  - `409 Conflict`: `Idempotency-Key` reused with a different payload (`IDEMPOTENCY_CONFLICT`).
  - `422 Unprocessable Entity`: Policy inactive (`POLICY_INACTIVE`) or lacks RSA coverage (`POLICY_NO_RSA_COVERAGE`).

### 5. List Requests
`GET /api/v1/requests?policy_id=RSA-101&status=OPEN&pincode=560102&issue_type=Battery` → `200 OK`

### 6. Get Request Details (includes status history)
`GET /api/v1/requests/{request_id}` → `200 OK` | `404 REQUEST_NOT_FOUND`

### 7. Find Eligible Partners for a Request
`GET /api/v1/requests/{request_id}/eligible-partners?include_ineligible=true` → `200 OK` | `404 REQUEST_NOT_FOUND`

### 8. Assign Service Partner (`OPEN → ASSIGNED`)
`POST /api/v1/requests/{request_id}/assign`
```json
{
  "partner_id": "P-01",
  "actor": "dispatcher:ops",
  "note": "Nearest available recovery van"
}
```
- Responses:
  - `200 OK`: Partner assigned, status updated to `ASSIGNED`, audit entry appended.
  - `404 Not Found`: Request or partner does not exist.
  - `409 Conflict`: Request not `OPEN` (`INVALID_STATE_TRANSITION`/`TERMINAL_STATE_IMMUTABLE`) or partner full (`PARTNER_CAPACITY_EXCEEDED`).
  - `422 Unprocessable Entity`: `PARTNER_PINCODE_MISMATCH` or `PARTNER_SERVICE_UNSUPPORTED`.

### 9. Update Service Status
`PATCH /api/v1/requests/{request_id}/status`
```json
{
  "status": "EN_ROUTE",
  "actor": "dispatcher:ops",
  "note": "Partner departed hub"
}
```
- Allowed transitions: `ASSIGNED → EN_ROUTE`, `EN_ROUTE → ARRIVED`, `ARRIVED → COMPLETED`, `OPEN/ASSIGNED → CANCELLED`.
- Responses: `200 OK` | `400` | `404` | `409` (`INVALID_STATE_TRANSITION`, `ASSIGNMENT_REQUIRED`, `TERMINAL_STATE_IMMUTABLE`).

### 10. Cancel Eligible Request
`POST /api/v1/requests/{request_id}/cancel`
```json
{
  "actor": "customer",
  "reason": "Vehicle started on its own"
}
```
- Allowed only when current status is `OPEN` or `ASSIGNED`. Releases partner capacity immediately if `ASSIGNED`.

### 11. View Complete Status History
`GET /api/v1/requests/{request_id}/history` → `200 OK` | `404 REQUEST_NOT_FOUND`

### 12. Reset Demo Seed Data
`POST /api/v1/admin/reset` → `200 OK` | `403 DEMO_RESET_DISABLED`

---

## Quick `curl` Walkthrough
```bash
# 1. Submit request with Idempotency-Key
curl -s -X POST http://127.0.0.1:8000/api/v1/requests   -H "Content-Type: application/json"   -H "Idempotency-Key: demo-req-1"   -d '{"policy_id":"RSA-101","vehicle_registration":"KA-01-AB-1234","contact_name":"Aarav","contact_phone":"+91-9876543210","issue_type":"Battery","pincode":"560102"}'

# 2. Replay same key + payload (returns 200 OK, no duplicate)
curl -i -X POST http://127.0.0.1:8000/api/v1/requests   -H "Content-Type: application/json"   -H "Idempotency-Key: demo-req-1"   -d '{"policy_id":"RSA-101","vehicle_registration":"KA-01-AB-1234","contact_name":"Aarav","contact_phone":"+91-9876543210","issue_type":"Battery","pincode":"560102"}'

# 3. Same key + different payload (returns 409 IDEMPOTENCY_CONFLICT)
curl -i -X POST http://127.0.0.1:8000/api/v1/requests   -H "Content-Type: application/json"   -H "Idempotency-Key: demo-req-1"   -d '{"policy_id":"RSA-101","vehicle_registration":"KA-01-AB-1234","contact_name":"Aarav","contact_phone":"+91-9876543210","issue_type":"Towing","pincode":"560102"}'
```
