---
source_type: GUIDELINE
source_id: GUIDE-DISPATCH-01
issue_type: ALL
title: Dispatcher Escalation, Partner Capacity & Cancellation Guidelines
---
# Dispatcher Escalation, Partner Capacity & Cancellation Guidelines

## Authoritative Eligibility & Capacity Rules
- Only policies with status ACTIVE and RSA coverage enabled qualify for roadside dispatch. Expired or basic policies must be informed politely without creating a dispatch ticket.
- Partner assignment strictly requires active partner status, matching 6-digit service pincode, matching issue capability, and available capacity (active ASSIGNED + EN_ROUTE + ARRIVED jobs strictly below partner capacity).
- Never bypass state transitions: requests flow OPEN -> ASSIGNED -> EN_ROUTE -> ARRIVED -> COMPLETED.

## Cancellation & SLA Rules
- Requests may only be cancelled while in OPEN or ASSIGNED status. Once a technician marks EN_ROUTE, ARRIVED, or COMPLETED, cancellation is blocked so field teams are protected after mobilization.
- When a high-demand pincode reaches 100% partner capacity (for example HSR Layout 560102 during monsoon evenings), keep the ticket in OPEN, monitor incoming completion events that free partner slots, and prioritize safety-critical highway breakdowns.
