# Relational Data Model

SQLite 3 schema with `PRAGMA foreign_keys = ON` and `PRAGMA journal_mode = WAL`.

## Entities & Constraints

1. **`policies`**
   - `policy_id TEXT PRIMARY KEY`
   - `holder_name TEXT NOT NULL`
   - `status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'EXPIRED', 'CANCELLED'))`
   - `has_rsa_coverage INTEGER NOT NULL CHECK (has_rsa_coverage IN (0, 1))`
   - `created_at TEXT NOT NULL`

2. **`service_partners`**
   - `partner_id TEXT PRIMARY KEY`
   - `name TEXT NOT NULL`
   - `contact_phone TEXT NOT NULL`
   - `capacity INTEGER NOT NULL CHECK (capacity >= 1)`
   - `created_at TEXT NOT NULL`

3. **`partner_pincodes`** (1:N normalized coverage)
   - `partner_id TEXT NOT NULL REFERENCES service_partners(partner_id) ON DELETE CASCADE`
   - `pincode TEXT NOT NULL`
   - `PRIMARY KEY (partner_id, pincode)`
   - Index: `idx_partner_pincodes_pincode(pincode, partner_id)`

4. **`partner_services`** (1:N normalized capabilities)
   - `partner_id TEXT NOT NULL REFERENCES service_partners(partner_id) ON DELETE CASCADE`
   - `service_type TEXT NOT NULL CHECK (service_type IN ('Battery', 'Tyre', 'Towing', 'Lockout'))`
   - `PRIMARY KEY (partner_id, service_type)`
   - Index: `idx_partner_services_type(service_type, partner_id)`

5. **`assistance_requests`**
   - `request_id TEXT PRIMARY KEY`
   - `policy_id TEXT NOT NULL REFERENCES policies(policy_id)`
   - `vehicle_registration TEXT NOT NULL`
   - `contact_name TEXT NOT NULL`
   - `contact_phone TEXT NOT NULL`
   - `issue_type TEXT NOT NULL CHECK (issue_type IN ('Battery', 'Tyre', 'Towing', 'Lockout'))`
   - `pincode TEXT NOT NULL`
   - `location_note TEXT NOT NULL DEFAULT ''`
   - `status TEXT NOT NULL CHECK (status IN ('OPEN', 'ASSIGNED', 'EN_ROUTE', 'ARRIVED', 'COMPLETED', 'CANCELLED'))`
   - `assigned_partner_id TEXT NULL REFERENCES service_partners(partner_id)`
   - `version INTEGER NOT NULL DEFAULT 1`
   - `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`
   - Indexes:
     - `idx_requests_policy_created(policy_id, created_at DESC)`
     - `idx_requests_status_created(status, created_at DESC)`
     - `idx_requests_partner_status(assigned_partner_id, status)`

6. **`request_status_history`** (append-only audit log)
   - `id INTEGER PRIMARY KEY AUTOINCREMENT`
   - `request_id TEXT NOT NULL REFERENCES assistance_requests(request_id) ON DELETE CASCADE`
   - `previous_status TEXT NULL`
   - `new_status TEXT NOT NULL`
   - `changed_by TEXT NOT NULL`
   - `note TEXT NOT NULL DEFAULT ''`
   - `changed_at TEXT NOT NULL`
   - Index: `idx_history_request_id(request_id, id ASC)`

7. **`idempotency_keys`**
   - `idempotency_key TEXT PRIMARY KEY`
   - `request_hash TEXT NOT NULL` (SHA-256 of canonicalized payload JSON)
   - `request_id TEXT NOT NULL REFERENCES assistance_requests(request_id) ON DELETE CASCADE`
   - `created_at TEXT NOT NULL`
