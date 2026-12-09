# Authentication, Security Defaults, and Release Hardening

## API access tokens

When `AUTH_ENABLED=true` (the default), API routes require a Bearer token except the static frontend/assets, liveness probe, and legacy `GET /api/v1/health` probe. Configure a JSON token registry using `API_TOKENS_JSON`:

- `admin`: demo reset, knowledge ingestion, operational metrics, and all dispatcher operations.
- `dispatcher`: request/partner operations, event stream, and intelligence search/ask.
- `customer`: request creation, history, and cancellation, restricted to the token's `policy_id`.

Generate random credentials with `python scripts/generate_api_tokens.py`. It prints JSON; place it in a secret environment variable or an untracked local `.env` file. Never commit token values. Rotate tokens by replacing the registry and restarting the application. Use a dedicated identity provider and durable credential/rotation process for a real multi-user deployment.

Customer policy scoping is enforced server-side for request creation, request lists, request detail, history, and cancellation. A customer-supplied policy filter cannot override the policy bound to the token.

## Destructive operations

`ALLOW_DEMO_RESET` defaults to `false`. The reset route also requires an admin token. Compose binds database, Redis, and API host ports to localhost by default. Do not expose the demo reset route to public networks.

## HTTP hardening

All responses include request IDs, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, and a restrictive Content Security Policy. JSON bodies are capped at 64 KiB. Authentication failures return 401 with a Bearer challenge; authenticated role failures return 403.

## Operational caveats

The API token registry is a lightweight application-level mechanism for a demo/reference system, not a replacement for an enterprise identity provider, MFA, user lifecycle management, audit-grade credential rotation, or authorization policy reviews. Deploy behind TLS and a trusted reverse proxy. Ensure proxy configuration does not trust arbitrary client-supplied forwarding headers.


All audit actor identity fields are derived server-side from the authenticated token principal; request-body `actor` values are not trusted.
